"""Run the Document ASGI app over cleartext HTTP/2 for Cloud Run end-to-end HTTP/2."""

from __future__ import annotations

import asyncio
import os

from hypercorn.asyncio import serve
from hypercorn.config import Config

from document_service.main import app


def create_config(port: int | None = None) -> Config:
    selected_port = port if port is not None else int(os.environ.get("PORT", "8100"))
    if type(selected_port) is not int or not 1 <= selected_port <= 65535:
        raise ValueError("PORT must be an integer from 1 to 65535")
    config = Config()
    config.bind = [f"0.0.0.0:{selected_port}"]
    config.accesslog = "-"
    config.errorlog = "-"
    config.use_reloader = False
    config.graceful_timeout = 10
    config.keep_alive_timeout = 5
    config.h2_max_concurrent_streams = 100
    return config


async def run() -> None:
    await serve(app, create_config())


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
