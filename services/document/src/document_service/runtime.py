from datetime import timedelta
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request

from document_service.clamav_ondemand import OnDemandClamAVScanner
from document_service.clamav_scanner import ClamAVScanner
from document_service.clamav_signature_cache import GcsClamAVSignatureCache
from document_service.config import settings
from document_service.core_authorization import CoreAuthorizationClient
from document_service.core_identity import CoreIdentityClient
from document_service.storage.gcs import GoogleCloudStorage
from document_service.storage.interface import StorageBackend, StorageError
from document_service.storage.local import LocalFileStorage
from document_service.upload_security import MalwareScanner


def create_storage_backend(configuration=settings) -> StorageBackend:
    if configuration.storage_backend == "gcs":
        if not configuration.gcs_bucket_name:
            raise StorageError("GCS bucket is not configured")
        return GoogleCloudStorage(
            configuration.gcs_bucket_name,
            prefix=configuration.gcs_prefix,
            max_object_bytes=configuration.max_upload_size_bytes,
        )
    return LocalFileStorage(configuration.storage_root)


def get_core_http_client(request: Request) -> httpx.AsyncClient:
    client = getattr(request.app.state, "core_http_client", None)
    if not isinstance(client, httpx.AsyncClient):
        raise HTTPException(status_code=503, detail="IDENTITY_UNAVAILABLE")
    return client


def get_core_authorization_client(
    client: Annotated[httpx.AsyncClient, Depends(get_core_http_client)],
) -> CoreAuthorizationClient:
    return CoreAuthorizationClient(settings, client=client)


def get_core_identity_client(
    client: Annotated[httpx.AsyncClient, Depends(get_core_http_client)],
) -> CoreIdentityClient:
    return CoreIdentityClient(settings, client=client)


def get_storage_backend(request: Request) -> StorageBackend:
    backend = getattr(request.app.state, "storage_backend", None)
    if backend is not None:
        return backend
    try:
        backend = create_storage_backend(settings)
    except StorageError:
        raise HTTPException(status_code=503, detail="STORAGE_UNAVAILABLE") from None
    request.app.state.storage_backend = backend
    return backend


def get_upload_scanner(request: Request) -> MalwareScanner:
    scanner = getattr(request.app.state, "upload_scanner", None)
    if scanner is None:
        raise HTTPException(status_code=503, detail="UPLOAD_SECURITY_UNAVAILABLE")
    return scanner


def create_upload_scanner() -> MalwareScanner | None:
    if settings.malware_scanner_mode == "on_demand":
        signatures = settings.malware_scanner_signatures
        signature_valid_until = None
        if settings.malware_signatures_bucket:
            cache = GcsClamAVSignatureCache(
                settings.malware_signatures_bucket,
                settings.malware_scanner_signatures,
                prefix=settings.malware_signatures_prefix,
                max_age=timedelta(seconds=settings.malware_signatures_max_age_seconds),
            )
            signatures = cache.install_latest()
            signature_valid_until = cache.source_build_at + cache.max_age
        return OnDemandClamAVScanner(
            settings.malware_scanner_executable,
            signatures,
            timeout=settings.malware_scanner_read_timeout_seconds,
            max_file_bytes=settings.max_upload_size_bytes,
            signature_valid_until=signature_valid_until,
        )
    if settings.malware_scanner_host is None:
        return None
    return ClamAVScanner(
        settings.malware_scanner_host,
        settings.malware_scanner_port,
        connect_timeout_seconds=settings.malware_scanner_connect_timeout_seconds,
        read_timeout_seconds=settings.malware_scanner_read_timeout_seconds,
        max_file_bytes=settings.max_upload_size_bytes,
    )
