import json
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from openapi_spec_validator import validate
from pydantic import BaseModel, ConfigDict, StrictStr
from starlette.exceptions import HTTPException as StarletteHTTPException

from document_service.auth import DOCUMENT_AI_OPERATION_SCOPES
from document_service.config import Settings
from document_service.contracts.dto import (
    CoreAuthorizationCheckRequest,
    DocumentCreateRequest,
    DocumentPageQuery,
    DocumentRead,
    DocumentVersionRead,
    GrantCreateRequest,
    IngestionJobRead,
)
from document_service.contracts.openapi import (
    INTERNAL_OPERATIONS,
    PUBLIC_OPERATIONS,
    build_openapi_document_contract,
)
from document_service.db import Database
from document_service.errors import DocumentErrorEnvelope, register_error_handlers
from document_service.main import create_app
from document_service.upload_policy import DEFAULT_UPLOAD_MAX_SIZE_BYTES, UPLOAD_EXTENSION_FORMAT


def test_openapi_snapshot_matches_builder_and_marks_runtime_state_per_operation():
    snapshot_path = Path(__file__).parents[1] / "contracts" / "openapi.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))

    assert snapshot == build_openapi_document_contract()
    assert snapshot["x-runtime-status"] == "partial"
    assert snapshot["x-contract-status"].startswith("mixed")
    assert len(PUBLIC_OPERATIONS) == 17
    assert len(INTERNAL_OPERATIONS) == 5
    assert (
        len(
            {
                (operation.method, operation.path)
                for operation in (*PUBLIC_OPERATIONS, *INTERNAL_OPERATIONS)
            }
        )
        == 22
    )
    operations = {
        item["operationId"]: item for path in snapshot["paths"].values() for item in path.values()
    }
    assert operations["createDocument"]["x-runtime-status"] == "implemented-gated"
    assert operations["requestDocumentDeletion"]["x-runtime-status"] == "implemented-limited"
    assert (
        operations["getClassroomRagScope"]["x-runtime-status"] == "implemented-pending-integration"
    )


def test_openapi_31_structural_validation_resolves_refs_and_operation_ids():
    spec = build_openapi_document_contract()
    validate(spec)

    operation_ids = []
    for path, path_item in spec["paths"].items():
        names = [
            part[1:-1] for part in path.split("/") if part.startswith("{") and part.endswith("}")
        ]
        for operation in path_item.values():
            operation_ids.append(operation["operationId"])
            parameters = operation.get("parameters", [])
            path_parameters = {
                parameter["name"]: parameter
                for parameter in parameters
                if parameter["in"] == "path"
            }
            assert set(names) <= set(path_parameters)
            assert all(path_parameters[name]["required"] for name in names)
            assert operation["responses"]
            assert operation["x-contract-status"] in {
                "accepted",
                "proposed",
                "accepted-body-proposed-status",
                "accepted-path-proposed-dto",
            }
    assert len(operation_ids) == len(set(operation_ids))


def test_openapi_upload_binary_and_internal_file_contracts_are_distinct():
    spec = build_openapi_document_contract()
    create = spec["paths"]["/api/v1/documents"]["post"]
    upload = spec["paths"]["/api/v1/documents/{id}/versions"]["post"]
    public_download = spec["paths"]["/api/v1/documents/{id}/versions/{vid}/download"]["get"]
    classroom_preview = spec["paths"]["/api/v1/classrooms/{cid}/documents/{id}/versions/{vid}/preview"]["get"]
    internal_file = spec["paths"]["/internal/v1/versions/{version_id}/file"]["get"]

    assert "multipart/form-data" in create["requestBody"]["content"]
    assert create["requestBody"]["x-max-file-size-bytes"] == 50_000_000
    assert "multipart/form-data" in upload["requestBody"]["content"]
    assert "application/octet-stream" in public_download["responses"]["200"]["content"]
    assert "application/pdf" in classroom_preview["responses"]["200"]["content"]
    assert classroom_preview["security"] == [{"UserJWT": []}]
    assert classroom_preview["x-resource-authorization-owner"] == "Document (local resource) + Core (class gate)"
    assert "application/octet-stream" in internal_file["responses"]["200"]["content"]
    assert "ServiceJWT" in internal_file["security"][0]
    assert "UserJWT" in public_download["security"][0]
    responses = spec["components"]["responses"]
    assert "WWW-Authenticate" in responses["Unauthorized"]["headers"]
    assert "Allow" in responses["MethodNotAllowed"]["headers"]
    assert "Retry-After" in responses["RateLimited"]["headers"]


def test_planned_public_and_internal_operations_use_separate_security_schemes():
    spec = build_openapi_document_contract()
    for operation in PUBLIC_OPERATIONS:
        item = spec["paths"][operation.path][operation.method]
        assert item["security"] == [{"UserJWT": []}]
    for operation in INTERNAL_OPERATIONS:
        item = spec["paths"][operation.path][operation.method]
        assert item["security"] == [{"ServiceJWT": []}]
        assert item["x-approved-caller"] == "ai"
        assert item["x-required-service-audience"] == "document"
        assert item["x-required-service-scope"] == operation.service_scope
    assert {
        f"{operation.method.upper()} {operation.path}": operation.service_scope
        for operation in INTERNAL_OPERATIONS
    } == {path: scope.value for path, scope in DOCUMENT_AI_OPERATION_SCOPES.items()}


def test_status_inventory_preserves_accepted_semantics_and_marks_proposals():
    operations = {operation.operation_id: operation for operation in PUBLIC_OPERATIONS}
    accepted_statuses = {
        "createDocument": 201,
        "requestDocumentDeletion": 202,
        "uploadDocumentVersion": 201,
        "revokeDocumentGrant": 204,
        "retryVersionIngestion": 202,
    }
    assert {
        operation_id: operations[operation_id].success_status for operation_id in accepted_statuses
    } == accepted_statuses
    assert operations["updateDocument"].status_state == "proposed"
    assert operations["createDocumentGrant"].status_state == "accepted-body-proposed-status"

    spec = build_openapi_document_contract()
    file_operation = spec["paths"]["/internal/v1/versions/{version_id}/file"]["get"]
    job_header = next(
        parameter
        for parameter in file_operation["parameters"]
        if parameter["name"] == "X-Ingestion-Job-ID"
    )
    assert job_header["required"] is True


def test_cursor_pagination_accepts_default_and_boundaries_only():
    assert DocumentPageQuery().limit == 20
    assert DocumentPageQuery(limit=1).limit == 1
    assert DocumentPageQuery(limit=100).limit == 100
    with pytest.raises(ValueError):
        DocumentPageQuery(limit=0)
    with pytest.raises(ValueError):
        DocumentPageQuery(limit=101)

    list_operation = build_openapi_document_contract()["paths"]["/api/v1/documents"]["get"]
    parameters = {parameter["name"]: parameter for parameter in list_operation["parameters"]}
    assert parameters["limit"]["schema"] == {
        "type": "integer",
        "minimum": 1,
        "maximum": 100,
        "default": 20,
        "title": "Limit",
    }
    assert parameters["cursor"]["description"] == "Opaque continuation cursor."


def test_upload_contract_uses_shared_byte_default_and_exact_accepted_formats():
    spec = build_openapi_document_contract()
    body = spec["paths"]["/api/v1/documents"]["post"]["requestBody"]
    request_schema = body["content"]["multipart/form-data"]["schema"]

    assert body["x-max-file-size-bytes"] == DEFAULT_UPLOAD_MAX_SIZE_BYTES == 50_000_000
    assert body["x-size-limit-source"] == "actual streamed bytes; do not trust Content-Length"
    assert body["x-accepted-upload-formats"] == ["PDF", "PPTX", "DOCX", "TXT", "Markdown"]
    assert set(body["x-accepted-upload-extensions"]) == set(UPLOAD_EXTENSION_FORMAT)
    assert request_schema["required"] == ["file", "title"]
    assert "client MIME are insufficient" in request_schema["properties"]["file"]["description"]

    version_upload = spec["paths"]["/api/v1/documents/{id}/versions"]["post"]
    assert version_upload["requestBody"]["x-max-file-size-bytes"] == 50_000_000


def test_runtime_routes_are_registered_and_require_their_authentication_scheme():
    app = create_app(Database(Settings(_env_file=None)))
    from document_service.internal_api import router as internal_router
    from document_service.public_api import router as public_router

    public_paths = {route.path for route in public_router.routes}
    internal_paths = {route.path for route in internal_router.routes}
    assert public_paths == {operation.path for operation in PUBLIC_OPERATIONS}
    assert internal_paths == {operation.path for operation in INTERNAL_OPERATIONS}
    assert app.openapi_url is None
    assert app.openapi() is not None
    with TestClient(app) as client:
        assert client.get("/api/v1/documents").status_code == 401
        assert client.get(f"/internal/v1/classrooms/{uuid4()}/rag-scope").status_code == 401


def test_public_dtos_reject_extra_fields_and_naive_timestamps():
    now = "2026-11-27T00:00:00+00:00"
    with pytest.raises(ValueError):
        DocumentRead.model_validate_json(
            json.dumps(
                {
                    "id": str(uuid4()),
                    "owner_id": str(uuid4()),
                    "title": "Course notes",
                    "status": "ACTIVE",
                    "latest_version": None,
                    "active_rag_version": None,
                    "ingestion_status": None,
                    "rag_ready": False,
                    "created_at": "2026-11-27T00:00:00",
                    "updated_at": now,
                }
            )
        )

    payload = {
        "id": str(uuid4()),
        "owner_id": str(uuid4()),
        "title": "Course notes",
        "status": "ACTIVE",
        "latest_version": None,
        "active_rag_version": None,
        "ingestion_status": None,
        "rag_ready": False,
        "created_at": now,
        "updated_at": now,
        "storage_key": "private/path",
    }
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        DocumentRead.model_validate_json(json.dumps(payload))


def test_public_version_dto_does_not_allow_storage_or_index_metadata():
    payload = {
        "id": str(uuid4()),
        "document_id": str(uuid4()),
        "version_number": 1,
        "original_filename": "notes.pdf",
        "mime_type": "application/pdf",
        "size_bytes": 128,
        "file_status": "STORED",
        "created_at": "2026-11-27T00:00:00+00:00",
        "stored_at": "2026-11-27T00:00:00+00:00",
        "index_ref": "internal-index",
    }
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        DocumentVersionRead.model_validate_json(json.dumps(payload))


def test_public_job_dto_rejects_worker_and_remote_index_metadata():
    timestamp = "2026-11-27T00:00:00+00:00"
    payload = {
        "id": str(uuid4()),
        "version_id": str(uuid4()),
        "status": "PROCESSING",
        "error_code": None,
        "created_at": timestamp,
        "updated_at": timestamp,
        "completed_at": None,
        "lease_token": str(uuid4()),
        "index_ref": "internal-index",
        "ai_job_id": "remote-job",
    }
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        IngestionJobRead.model_validate_json(json.dumps(payload))


def test_public_openapi_schemas_do_not_contain_private_persistence_fields():
    schemas = build_openapi_document_contract()["components"]["schemas"]
    for model_name in ("DocumentRead", "DocumentVersionRead", "GrantRead", "IngestionJobRead"):
        fields = schemas[model_name].get("properties", {})
        assert not {
            "storage_key",
            "index_ref",
            "lease_token",
            "ai_job_id",
            "idempotency_key",
        }.intersection(fields)


def test_core_authorization_request_rejects_unapproved_action_and_extra_fields():
    base = {
        "user_id": str(uuid4()),
        "resource_type": "class",
        "resource_id": str(uuid4()),
        "action": "DOCUMENT_READ",
    }
    accepted = CoreAuthorizationCheckRequest.model_validate_json(json.dumps(base))
    assert accepted.action == "DOCUMENT_READ"

    with pytest.raises(ValueError):
        CoreAuthorizationCheckRequest.model_validate_json(json.dumps(base | {"action": "AI_QUERY"}))
    with pytest.raises(ValueError):
        CoreAuthorizationCheckRequest.model_validate_json(
            json.dumps(base | {"owner_id": str(uuid4())})
        )


def test_create_request_does_not_accept_frontend_supplied_owner():
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        DocumentCreateRequest.model_validate_json(
            json.dumps({"title": "Course notes", "owner_id": str(uuid4())})
        )


def test_grant_request_is_one_class_and_has_no_client_authority_fields():
    accepted = GrantCreateRequest.model_validate_json(json.dumps({"classroom_id": str(uuid4())}))
    assert accepted.classroom_id
    for payload in (
        {"classroom_ids": [str(uuid4())]},
        {"classroom_id": str(uuid4()), "owner_id": str(uuid4())},
        {"classroom_id": str(uuid4()), "granted_by": str(uuid4())},
    ):
        with pytest.raises(ValueError):
            GrantCreateRequest.model_validate_json(json.dumps(payload))


def test_error_envelope_uses_canonical_correlation_id_and_web_header_alias():
    app = create_app(Database(Settings(_env_file=None)))
    correlation_id = uuid4()
    with TestClient(app) as client:
        response = client.get("/health/ready", headers={"X-Correlation-ID": str(correlation_id)})

    assert response.status_code == 503
    envelope = DocumentErrorEnvelope.model_validate_json(response.content)
    assert envelope.error.correlation_id == correlation_id
    assert response.headers["X-Correlation-ID"] == str(correlation_id)
    assert response.headers["X-Request-ID"] == str(correlation_id)
    assert "Document database unavailable" not in response.text


def test_success_and_error_responses_share_one_generated_correlation_id():
    app = create_app(Database(Settings(_env_file=None)))
    with TestClient(app) as client:
        success = client.get("/health/live")
        failure = client.get("/health/ready")

    success_id = success.headers["X-Correlation-ID"]
    failure_id = failure.json()["error"]["correlation_id"]
    assert success.status_code == 200
    assert success.headers["X-Request-ID"] == success_id
    assert failure.status_code == 503
    assert failure.headers["X-Correlation-ID"] == failure_id
    assert failure.headers["X-Request-ID"] == failure_id


def test_canonical_header_wins_conflict_and_invalid_canonical_generates_new_id():
    app = create_app(Database(Settings(_env_file=None)))
    canonical_id = uuid4()
    alias_id = uuid4()
    invalid_alias_id = uuid4()
    with TestClient(app) as client:
        conflict = client.get(
            "/health/live",
            headers={
                "X-Correlation-ID": str(canonical_id),
                "X-Request-ID": str(alias_id),
            },
        )
        invalid = client.get(
            "/health/live",
            headers={"X-Correlation-ID": "not-a-uuid", "X-Request-ID": str(invalid_alias_id)},
        )
        alias_only = client.get("/health/live", headers={"X-Request-ID": str(alias_id)})

    assert conflict.headers["X-Correlation-ID"] == str(canonical_id)
    assert conflict.headers["X-Request-ID"] == str(canonical_id)
    assert invalid.headers["X-Correlation-ID"] not in {"not-a-uuid", str(invalid_alias_id)}
    assert invalid.headers["X-Request-ID"] == invalid.headers["X-Correlation-ID"]
    assert alias_only.headers["X-Correlation-ID"] == str(alias_id)


def test_fastapi_exception_preserves_only_allowlisted_protocol_headers():
    app = FastAPI()
    register_error_handlers(app)
    canonical_id = uuid4()

    @app.get("/test-auth")
    def auth_failure():
        raise HTTPException(
            status_code=401,
            detail="credential-secret-must-not-leak",
            headers={
                "WWW-Authenticate": "Bearer",
                "X-Correlation-ID": str(uuid4()),
                "X-Request-ID": str(uuid4()),
                "Content-Type": "text/plain",
                "Cache-Control": "public",
                "X-Content-Type-Options": "unsafe",
                "Set-Cookie": "session=secret",
                "X-Arbitrary": "do-not-forward",
            },
        )

    with TestClient(app) as client:
        response = client.get("/test-auth", headers={"X-Correlation-ID": str(canonical_id)})

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.headers["X-Correlation-ID"] == str(canonical_id)
    assert response.headers["X-Request-ID"] == str(canonical_id)
    assert response.headers["Content-Type"].startswith("application/json")
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "Set-Cookie" not in response.headers
    assert "X-Arbitrary" not in response.headers
    assert "credential-secret" not in response.text


def test_starlette_method_error_preserves_allow_and_uses_client_error_mapping():
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/only-get")
    def only_get():
        return {"ready": True}

    @app.get("/unknown-client-error")
    def unknown_client_error():
        raise HTTPException(status_code=418, detail="private exception detail")

    @app.get("/upstream-error")
    def upstream_error():
        raise HTTPException(status_code=502, detail="private upstream detail")

    @app.get("/starlette-protocol-error")
    def starlette_protocol_error():
        raise StarletteHTTPException(
            status_code=451,
            headers={"Allow": "GET", "Retry-After": "7", "X-Private": "do-not-forward"},
        )

    with TestClient(app) as client:
        response = client.post("/only-get")
        unknown_client = client.get("/unknown-client-error")
        upstream = client.get("/upstream-error")
        starlette_error = client.get("/starlette-protocol-error")

    assert response.status_code == 405
    assert "GET" in response.headers["Allow"]
    assert response.json()["error"]["code"] == "HTTP_ERROR"
    assert response.json()["error"]["code"] != "INTERNAL_ERROR"
    assert unknown_client.status_code == 418
    assert unknown_client.json()["error"]["code"] == "HTTP_ERROR"
    assert "private exception detail" not in unknown_client.text
    assert upstream.status_code == 502
    assert upstream.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "private upstream detail" not in upstream.text
    assert starlette_error.status_code == 451
    assert starlette_error.headers["Allow"] == "GET"
    assert starlette_error.headers["Retry-After"] == "7"
    assert "X-Private" not in starlette_error.headers
    assert starlette_error.json()["error"]["code"] == "HTTP_ERROR"


def test_retry_after_is_preserved_only_as_delta_seconds():
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/retry")
    def retry():
        raise HTTPException(status_code=429, headers={"Retry-After": "30"})

    @app.get("/invalid-retry")
    def invalid_retry():
        raise HTTPException(status_code=429, headers={"Retry-After": "in 30 seconds"})

    with TestClient(app) as client:
        accepted = client.get("/retry")
        rejected = client.get("/invalid-retry")

    assert accepted.status_code == 429
    assert accepted.headers["Retry-After"] == "30"
    assert rejected.status_code == 429
    assert "Retry-After" not in rejected.headers


class _ValidationBody(BaseModel):
    model_config = ConfigDict(strict=True)
    value: StrictStr


def test_fastapi_validation_error_uses_canonical_correlation_envelope():
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/validated")
    def validate_body(body: _ValidationBody):
        return {"value": body.value}

    correlation_id = uuid4()
    with TestClient(app) as client:
        response = client.post(
            "/validated",
            headers={"X-Correlation-ID": str(correlation_id)},
            json={"value": 1},
        )

    assert response.status_code == 422
    assert response.json()["error"]["correlation_id"] == str(correlation_id)
    assert response.headers["X-Request-ID"] == str(correlation_id)
