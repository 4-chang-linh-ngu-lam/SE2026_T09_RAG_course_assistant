from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.concurrency import run_in_threadpool

from app.common.auth import verify_internal_service_key
from app.common.errors import AppError

router = APIRouter(
    prefix="/internal/v1/idp-ocr",
    tags=["Internal IDP OCR"],
    dependencies=[Depends(verify_internal_service_key)],
)
_MIME_TYPES = {"image/png": ".png", "image/jpeg": ".jpg"}
_OUTPUT_TYPES = {"hocr": "text/html", "tsv": "text/tab-separated-values", "text": "text/plain"}


@router.post("/page")
async def ocr_page(
    request: Request,
    language: str = Query(min_length=2, max_length=16),
    psm: int = Query(default=3, ge=0, le=13),
    output_format: Literal["hocr", "tsv", "text"] = "hocr",
) -> Response:
    runtime = request.app.state.runtime
    settings = runtime.settings
    if settings.ai_ocr_backend != "external":
        raise AppError(503)
    suffix = _MIME_TYPES.get(request.headers.get("content-type", "").split(";", 1)[0].lower())
    if suffix is None:
        raise AppError(422)
    limit = settings.ai_ocr_external_max_image_bytes
    content_length = request.headers.get("content-length")
    if content_length is not None and content_length.isdecimal() and int(content_length) > limit:
        raise AppError(413)
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > limit:
            raise AppError(413)
    if not content:
        raise AppError(422)

    backend = runtime.external_ocr_backend()
    try:
        with TemporaryDirectory(prefix="lumi-ai-ocr-") as temp_dir:
            image = Path(temp_dir) / f"page{suffix}"
            image.write_bytes(content)
            output = await run_in_threadpool(
                backend.read_tesseract,
                image,
                language,
                psm,
                output_format=output_format,
                timeout=60.0,
            )
    except (OSError, RuntimeError, TypeError, ValueError):
        raise AppError(503) from None
    return Response(content=output, media_type=_OUTPUT_TYPES[output_format])
