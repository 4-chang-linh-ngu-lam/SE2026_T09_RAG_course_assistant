"""Small S3-compatible gateway with checksums and idempotent immutable writes."""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import PurePosixPath


class StorageError(RuntimeError):
    pass


class StorageConflictError(StorageError):
    pass


@dataclass(frozen=True)
class ObjectHead:
    key: str
    size: int
    sha256: str | None


def _validate_key(key: str) -> str:
    if not isinstance(key, str) or not key or key.startswith(("/", "\\")):
        raise ValueError("object key must be nonempty and relative")
    path = PurePosixPath(key)
    if "\\" in key or any(part in ("", ".", "..") for part in path.parts):
        raise ValueError("unsafe object key")
    return str(path)


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", {})
    return (
        str(response.get("Error", {}).get("Code", ""))
        if isinstance(response, dict)
        else ""
    )


def _missing(error: Exception) -> bool:
    return _error_code(error) in {"404", "NoSuchKey", "NotFound", "NoSuchBucket"}


class S3Storage:
    def __init__(
        self,
        bucket: str,
        *,
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        region_name: str = "us-east-1",
        client=None,
        key_prefix: str = "",
        read_only: bool = False,
        capabilities: set[str] | None = None,
        server_side_encryption: str | None = None,
        sse_kms_key_id: str | None = None,
    ):
        if not isinstance(bucket, str) or not bucket.strip():
            raise ValueError("nonempty S3 bucket required")
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=access_key_id,
                aws_secret_access_key=secret_access_key,
                region_name=region_name,
                config=Config(
                    signature_version="s3v4",
                    retries={"max_attempts": 4, "mode": "standard"},
                    connect_timeout=int(
                        os.environ.get("RAG_S3_CONNECT_TIMEOUT_SECONDS", "5")
                    ),
                    read_timeout=int(
                        os.environ.get("RAG_S3_READ_TIMEOUT_SECONDS", "60")
                    ),
                ),
            )
        self.bucket = bucket
        self.client = client
        self.key_prefix = key_prefix.strip("/")
        if ".." in self.key_prefix.split("/"):
            raise ValueError("unsafe storage key prefix")
        self.read_only = read_only
        self.capabilities = (
            {"read", "write", "delete", "list", "bucket"}
            if capabilities is None
            else set(capabilities)
        )
        if not self.capabilities <= {"read", "write", "delete", "list", "bucket"}:
            raise ValueError("unsupported storage capability")
        sse = (
            server_side_encryption
            if server_side_encryption is not None
            else os.environ.get("RAG_S3_SSE", "").strip() or None
        )
        if sse is not None and sse not in {"AES256", "aws:kms"}:
            raise ValueError("server_side_encryption must be 'AES256' or 'aws:kms'")
        self.server_side_encryption = sse
        self.sse_kms_key_id = (
            sse_kms_key_id
            if sse_kms_key_id is not None
            else os.environ.get("RAG_S3_SSE_KMS_KEY_ID", "").strip() or None
        )

    def _sse_params(self) -> dict[str, str]:
        if not self.server_side_encryption:
            return {}
        params = {"ServerSideEncryption": self.server_side_encryption}
        if self.server_side_encryption == "aws:kms" and self.sse_kms_key_id:
            params["SSEKMSKeyId"] = self.sse_kms_key_id
        return params

    def _allow(self, action: str) -> None:
        if action not in self.capabilities:
            raise PermissionError(f"storage credential lacks {action} capability")

    def _allowed_key(self, key: str, *, list_prefix: bool = False) -> str:
        if list_prefix and not key:
            if self.key_prefix:
                raise PermissionError(
                    "storage operation is outside its assigned prefix"
                )
            return key
        key = _validate_key(key)
        if self.key_prefix:
            prefix = self.key_prefix + "/"
            if key != self.key_prefix and not key.startswith(prefix):
                raise PermissionError(
                    "storage operation is outside its assigned prefix"
                )
        return key

    def _writable(self) -> None:
        if self.read_only:
            raise PermissionError("storage client is read-only")

    def create_bucket(self) -> None:
        self._allow("bucket")
        self._writable()
        try:
            self.client.head_bucket(Bucket=self.bucket)
            return
        except Exception as error:
            if not _missing(error):
                raise
        self.client.create_bucket(Bucket=self.bucket)

    def head(self, key: str) -> ObjectHead | None:
        self._allow("read")
        key = self._allowed_key(key)
        try:
            value = self.client.head_object(Bucket=self.bucket, Key=key)
        except Exception as error:
            if _missing(error):
                return None
            raise
        checksum = value.get("Metadata", {}).get("sha256")
        encoded = value.get("ChecksumSHA256")
        if not checksum and encoded:
            checksum = base64.b64decode(encoded).hex()
        return ObjectHead(key=key, size=value["ContentLength"], sha256=checksum)

    def put_bytes(
        self, key: str, data: bytes, *, content_type: str | None = None
    ) -> ObjectHead:
        self._allow("write")
        self._writable()
        key = self._allowed_key(key)
        if not isinstance(data, bytes):
            raise TypeError("S3 payload must be bytes")
        digest = hashlib.sha256(data).hexdigest()
        existing = self.head(key)
        if existing is not None:
            if existing.size == len(data) and existing.sha256 == digest:
                return existing
            raise StorageConflictError(f"immutable object already differs: {key}")
        request = {
            "Bucket": self.bucket,
            "Key": key,
            "Body": data,
            "Metadata": {"sha256": digest},
            "ChecksumSHA256": base64.b64encode(hashlib.sha256(data).digest()).decode(
                "ascii"
            ),
            "IfNoneMatch": "*",
        }
        if content_type:
            request["ContentType"] = content_type
        request.update(self._sse_params())
        try:
            self.client.put_object(**request)
        except Exception as error:
            if _error_code(error) not in {"412", "PreconditionFailed"}:
                raise
        stored = self.head(key)
        if stored is None or stored.size != len(data) or stored.sha256 != digest:
            raise StorageConflictError(f"could not verify immutable object: {key}")
        return stored

    def put_stream(
        self,
        key: str,
        stream,
        *,
        content_type: str | None = None,
        part_size: int = 5 * 1024 * 1024,
        max_bytes: int = 512 * 1024 * 1024,
    ) -> ObjectHead:
        self._allow("write")
        self._writable()
        key = self._allowed_key(key)
        if part_size < 5 * 1024 * 1024 or max_bytes < 1:
            raise ValueError("multipart part size must be at least 5 MiB")
        existing = self.head(key)
        digest = hashlib.sha256()
        total = 0
        upload_id = None
        parts = []
        try:
            with tempfile.SpooledTemporaryFile(max_size=part_size) as spool:
                while True:
                    payload = stream.read(part_size)
                    if not payload:
                        break
                    total += len(payload)
                    if total > max_bytes:
                        raise ValueError("stream exceeds configured upload limit")
                    digest.update(payload)
                    spool.write(payload)
                if total == 0:
                    raise ValueError("empty upload")
                expected = digest.hexdigest()
                if existing is not None:
                    if existing.size == total and existing.sha256 == expected:
                        return existing
                    raise StorageConflictError(
                        f"immutable object already differs: {key}"
                    )
                if total <= part_size:
                    spool.seek(0)
                    data = spool.read()
                    put_request = {
                        "Bucket": self.bucket,
                        "Key": key,
                        "Body": data,
                        "Metadata": {"sha256": expected},
                        "ChecksumSHA256": base64.b64encode(digest.digest()).decode(
                            "ascii"
                        ),
                        "IfNoneMatch": "*",
                    }
                    if content_type:
                        put_request["ContentType"] = content_type
                    put_request.update(self._sse_params())
                    try:
                        self.client.put_object(**put_request)
                    except Exception as error:
                        if _error_code(error) not in {"412", "PreconditionFailed"}:
                            raise
                else:
                    request = {
                        "Bucket": self.bucket,
                        "Key": key,
                        "Metadata": {"sha256": expected},
                    }
                    if content_type:
                        request["ContentType"] = content_type
                    request.update(self._sse_params())
                    upload_id = self.client.create_multipart_upload(**request)["UploadId"]
                    spool.seek(0)
                    while True:
                        payload = spool.read(part_size)
                        if not payload:
                            break
                        result = self.client.upload_part(
                            Bucket=self.bucket,
                            Key=key,
                            UploadId=upload_id,
                            PartNumber=len(parts) + 1,
                            Body=payload,
                        )
                        parts.append({"ETag": result["ETag"], "PartNumber": len(parts) + 1})
                    self.client.complete_multipart_upload(
                        Bucket=self.bucket,
                        Key=key,
                        UploadId=upload_id,
                        MultipartUpload={"Parts": parts},
                    )
        except Exception:
            if upload_id is not None:
                self.client.abort_multipart_upload(
                    Bucket=self.bucket, Key=key, UploadId=upload_id
                )
            raise
        stored = self.head(key)
        if (
            stored is None
            or stored.size != total
            or stored.sha256 != digest.hexdigest()
        ):
            raise StorageConflictError(f"could not verify multipart object: {key}")
        return stored

    def open(self, key: str):
        self._allow("read")
        key = self._allowed_key(key)
        return self.client.get_object(Bucket=self.bucket, Key=key)["Body"]

    def read_bytes(self, key: str, *, expected_sha256: str | None = None) -> bytes:
        self._allow("read")
        key = self._allowed_key(key)
        body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        try:
            data = body.read()
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
        if (
            expected_sha256 is not None
            and hashlib.sha256(data).hexdigest() != expected_sha256
        ):
            raise StorageError(f"object checksum mismatch: {key}")
        return data

    def delete(self, key: str) -> None:
        self._allow("delete")
        self._writable()
        key = self._allowed_key(key)
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def list(self, prefix: str = "") -> list[dict]:
        self._allow("list")
        prefix = (
            self._allowed_key(prefix, list_prefix=True)
            if prefix
            else (self.key_prefix + "/" if self.key_prefix else "")
        )
        token = None
        result = []
        while True:
            request = {"Bucket": self.bucket, "Prefix": prefix}
            if token:
                request["ContinuationToken"] = token
            page = self.client.list_objects_v2(**request)
            result.extend(page.get("Contents", []))
            if not page.get("IsTruncated"):
                return result
            token = page.get("NextContinuationToken")
            if not token:
                raise StorageError("S3 pagination ended without a continuation token")
