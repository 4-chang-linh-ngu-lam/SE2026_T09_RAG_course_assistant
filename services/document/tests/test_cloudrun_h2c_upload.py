import asyncio
import socket
from typing import Annotated

import pytest
from fastapi import FastAPI, File, UploadFile
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import DataReceived, ResponseReceived, StreamEnded, WindowUpdated
from hypercorn.asyncio import serve
from hypercorn.config import Config

from document_service.cloudrun_server import create_config


async def _post_h2c(port: int, body: bytes, *, content_type: str) -> tuple[int, bytes]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    connection = H2Connection(config=H2Configuration(client_side=True, header_encoding="utf-8"))
    connection.initiate_connection()
    writer.write(connection.data_to_send())
    await writer.drain()

    stream_id = connection.get_next_available_stream_id()
    connection.send_headers(
        stream_id,
        [
            (":method", "POST"),
            (":scheme", "http"),
            (":authority", f"127.0.0.1:{port}"),
            (":path", "/upload"),
            ("content-type", content_type),
            ("content-length", str(len(body))),
        ],
    )
    offset = 0
    status = 0
    response = bytearray()
    ended = False
    while not ended:
        window = connection.local_flow_control_window(stream_id)
        if offset < len(body) and window:
            size = min(window, connection.max_outbound_frame_size, len(body) - offset)
            offset += size
            connection.send_data(stream_id, body[offset - size : offset], end_stream=offset == len(body))
            writer.write(connection.data_to_send())
            await writer.drain()
            continue
        data = await asyncio.wait_for(reader.read(65536), timeout=15)
        if not data:
            raise AssertionError("h2c server closed before completing the response")
        for event in connection.receive_data(data):
            if isinstance(event, WindowUpdated):
                continue
            if isinstance(event, ResponseReceived):
                status = int(dict(event.headers)[":status"])
            elif isinstance(event, DataReceived):
                response.extend(event.data)
                connection.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
            elif isinstance(event, StreamEnded):
                ended = True
        writer.write(connection.data_to_send())
        await writer.drain()
    writer.close()
    await writer.wait_closed()
    return status, bytes(response)


@pytest.mark.anyio
async def test_document_hypercorn_accepts_h2c_upload_over_50mb():
    app = FastAPI()

    @app.post("/upload")
    async def upload(file: Annotated[UploadFile, File()]):
        content = await file.read()
        return {"size": len(content), "filename": file.filename}

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = Config()
    config.bind = [f"127.0.0.1:{port}"]
    shutdown = asyncio.Event()
    server = asyncio.create_task(serve(app, config, shutdown_trigger=shutdown.wait))
    try:
        for _ in range(100):
            try:
                _reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                await writer.wait_closed()
                break
            except OSError:
                await asyncio.sleep(0.02)
        boundary = "lumi-50mb-test"
        prefix = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"lecture.pdf\"\r\n"
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        payload = prefix + b"x" * 50_000_000 + f"\r\n--{boundary}--\r\n".encode()
        status, result = await asyncio.wait_for(
            _post_h2c(port, payload, content_type=f"multipart/form-data; boundary={boundary}"),
            timeout=30,
        )
        assert status == 200
        assert b'"size":50000000' in result
        assert b'"filename":"lecture.pdf"' in result
    finally:
        shutdown.set()
        await asyncio.wait_for(server, timeout=10)


def test_cloudrun_document_binds_the_injected_port_for_h2c():
    config = create_config(8123)
    assert config.bind == ["0.0.0.0:8123"]
