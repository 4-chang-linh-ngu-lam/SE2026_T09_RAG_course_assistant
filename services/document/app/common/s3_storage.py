"""S3-compatible StorageBackend for Document Service (ADR-002 Phase 1).

Self-contained over ``boto3`` so ``services/document`` preserves its isolated Docker
packaging boundary (no runtime dependency on ``services/rag/storage``).
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from app.common.storage import CHUNK_SIZE, KEY_PART, WINDOWS_DEVICE, StorageIntegrityError

_PART_SIZE = 5 * 1024 * 1024


def _validate_s3_key(key: str) -> str:
    if not isinstance(key, str) or not key or key.startswith(("/", "\\")):
        raise ValueError("Invalid storage key")
    parts = key.split("/")
    if any(
        not KEY_PART.fullmatch(part)
        or part.endswith(".")
        or WINDOWS_DEVICE.fullmatch(part.split(".", 1)[0])
        for part in parts
    ):
        raise ValueError("Invalid storage key")
    return "/".join(parts)


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", {})
    return str(response.get("Error", {}).get("Code", "")) if isinstance(response, dict) else ""


def _missing(error: Exception) -> bool:
    return _error_code(error) in {"404", "NoSuchKey", "NotFound", "NoSuchBucket"}


def _secret_from_env_or_file(name: str, direct: str | None) -> str | None:
    if direct and direct.strip():
        return direct.strip()
    file_path = os.environ.get(f"{name}_FILE")
    if file_path:
        val = Path(file_path).read_text(encoding="utf-8").strip()
        if val:
            return val
    val = os.environ.get(name, "").strip()
    return val or None


class S3VolumeStorage:
    """Implements ``StorageBackend`` over an S3-compatible bucket (RustFS / AWS S3 / R2)."""

    def __init__(
        self,
        bucket: str,
        *,
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        region_name: str = "us-east-1",
        server_side_encryption: str | None = None,
        sse_kms_key_id: str | None = None,
        client=None,
    ):
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError("DOCUMENT_S3_BUCKET is required when DOCUMENT_STORAGE_MODE=s3")
        if server_side_encryption is not None and server_side_encryption not in {"AES256", "aws:kms"}:
            raise ValueError("DOCUMENT_S3_SSE must be 'AES256' or 'aws:kms'")
        self.bucket = bucket.strip()
        self.server_side_encryption = server_side_encryption
        self.sse_kms_key_id = sse_kms_key_id
        if client is None:
            import boto3
            from botocore.config import Config

            resolved_access = _secret_from_env_or_file("DOCUMENT_S3_ACCESS_KEY", access_key_id)
            resolved_secret = _secret_from_env_or_file("DOCUMENT_S3_SECRET_KEY", secret_access_key)
            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=resolved_access,
                aws_secret_access_key=resolved_secret,
                region_name=region_name,
                config=Config(
                    signature_version="s3v4",
                    retries={"max_attempts": 4, "mode": "standard"},
                    connect_timeout=5,
                    read_timeout=60,
                ),
            )
        self.client = client

    def _sse_params(self) -> dict[str, str]:
        if not self.server_side_encryption:
            return {}
        params = {"ServerSideEncryption": self.server_side_encryption}
        if self.server_side_encryption == "aws:kms" and self.sse_kms_key_id:
            params["SSEKMSKeyId"] = self.sse_kms_key_id
        return params

    def save_bytes(self, key: str, data: bytes, *, expected_sha256: str | None = None) -> str:
        return self.save_file(key, BytesIO(data), expected_sha256=expected_sha256)

    def save_file(
        self, key: str, source: BinaryIO, *, expected_sha256: str | None = None
    ) -> str:
        normalized = _validate_s3_key(key)
        digest = hashlib.sha256()
        total = 0
        upload_id: str | None = None
        parts: list[dict] = []
        try:
            with tempfile.SpooledTemporaryFile(max_size=_PART_SIZE) as spool:
                while chunk := source.read(CHUNK_SIZE):
                    digest.update(chunk)
                    spool.write(chunk)
                    total += len(chunk)
                checksum = digest.hexdigest()
                if expected_sha256 is not None and checksum != expected_sha256:
                    raise StorageIntegrityError("Blob checksum mismatch")
                spool.seek(0)
                if total <= _PART_SIZE:
                    req = {
                        "Bucket": self.bucket,
                        "Key": normalized,
                        "Body": spool.read(),
                        "Metadata": {"sha256": checksum},
                        **self._sse_params(),
                    }
                    self.client.put_object(**req)
                else:
                    req = {
                        "Bucket": self.bucket,
                        "Key": normalized,
                        "Metadata": {"sha256": checksum},
                        **self._sse_params(),
                    }
                    upload_id = self.client.create_multipart_upload(**req)["UploadId"]
                    while part_data := spool.read(_PART_SIZE):
                        part_num = len(parts) + 1
                        res = self.client.upload_part(
                            Bucket=self.bucket,
                            Key=normalized,
                            UploadId=upload_id,
                            PartNumber=part_num,
                            Body=part_data,
                        )
                        parts.append({"ETag": res["ETag"], "PartNumber": part_num})
                    self.client.complete_multipart_upload(
                        Bucket=self.bucket,
                        Key=normalized,
                        UploadId=upload_id,
                        MultipartUpload={"Parts": parts},
                    )
            return checksum
        except StorageIntegrityError:
            raise
        except Exception as exc:
            if upload_id is not None:
                with suppress(Exception):
                    self.client.abort_multipart_upload(
                        Bucket=self.bucket, Key=normalized, UploadId=upload_id
                    )
            raise OSError(f"S3 upload failed: {type(exc).__name__}") from exc

    def open_stream(self, key: str) -> BinaryIO:
        normalized = _validate_s3_key(key)
        try:
            return self.client.get_object(Bucket=self.bucket, Key=normalized)["Body"]
        except Exception as exc:
            if _missing(exc):
                raise FileNotFoundError(normalized) from exc
            raise OSError(f"S3 read failed: {type(exc).__name__}") from exc

    def read_bytes(self, key: str, *, expected_sha256: str | None = None) -> bytes:
        stream = self.open_stream(key)
        try:
            data = stream.read()
        finally:
            close = getattr(stream, "close", None)
            if callable(close):
                close()
        if expected_sha256 is not None and hashlib.sha256(data).hexdigest() != expected_sha256:
            raise StorageIntegrityError("Blob checksum mismatch")
        return data

    def exists(self, key: str) -> bool:
        normalized = _validate_s3_key(key)
        try:
            self.client.head_object(Bucket=self.bucket, Key=normalized)
            return True
        except Exception as exc:
            if _missing(exc):
                return False
            raise OSError(f"S3 head failed: {type(exc).__name__}") from exc

    def head_object(self, key: str) -> dict | None:
        normalized = _validate_s3_key(key)
        try:
            meta = self.client.head_object(Bucket=self.bucket, Key=normalized)
        except Exception as exc:
            if _missing(exc):
                return None
            raise OSError(f"S3 head failed: {type(exc).__name__}") from exc
        sha = (meta.get("Metadata") or {}).get("sha256")
        return {
            "Key": normalized,
            "Size": int(meta.get("ContentLength", 0)),
            "SHA256": sha,
            "LastModified": meta.get("LastModified"),
        }

    def list_objects(self, prefix: str = "") -> list[dict]:
        clean_prefix = _validate_s3_key(prefix.strip("/")) if prefix.strip("/") else ""
        token: str | None = None
        items: list[dict] = []
        while True:
            request: dict = {"Bucket": self.bucket, "Prefix": clean_prefix}
            if token:
                request["ContinuationToken"] = token
            try:
                page = self.client.list_objects_v2(**request)
            except Exception as exc:
                raise OSError(f"S3 list failed: {type(exc).__name__}") from exc
            for obj in page.get("Contents", []) or []:
                items.append(dict(obj))
            if not page.get("IsTruncated"):
                return items
            token = page.get("NextContinuationToken")
            if not token:
                raise OSError("S3 pagination ended without a continuation token")

    def delete(self, key: str) -> None:
        normalized = _validate_s3_key(key)
        try:
            self.client.delete_object(Bucket=self.bucket, Key=normalized)
        except Exception as exc:
            if not _missing(exc):
                raise OSError(f"S3 delete failed: {type(exc).__name__}") from exc

    def check_ready(self) -> bool:
        key = f"health/{uuid4()}"
        try:
            checksum = self.save_bytes(key, b"ready")
            try:
                return self.read_bytes(key, expected_sha256=checksum) == b"ready"
            finally:
                self.delete(key)
        except (OSError, ValueError):
            return False
