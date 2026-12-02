"""Build the contract-only OpenAPI artifact; never mounted on the runtime app."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from document_service.contracts.dto import (
    ClassroomRagScopeResponse,
    CoreErrorEnvelope,
    DocumentCreateRequest,
    DocumentErrorEnvelope,
    DocumentPage,
    DocumentPageQuery,
    DocumentPatchRequest,
    DocumentRead,
    DocumentVersionPage,
    DocumentVersionRead,
    GrantCreateRequest,
    GrantPage,
    GrantRead,
    IndexRebuildReceipt,
    IndexRebuildRequest,
    IngestionJobPage,
    IngestionJobRead,
    RagScopeValidationRequest,
    RagScopeValidationResponse,
    internal_contract_models,
    public_contract_models,
)
from document_service.upload_policy import DEFAULT_UPLOAD_MAX_SIZE_BYTES, UPLOAD_EXTENSION_FORMAT


@dataclass(frozen=True)
class Operation:
    method: str
    path: str
    operation_id: str
    summary: str
    authentication: str
    success_status: int
    status_state: str
    response_model: type[BaseModel] | None = None
    request_model: type[BaseModel] | None = None
    body_kind: str | None = None
    binary_response: bool = False
    media_type: str = "application/octet-stream"
    pending_fields: tuple[str, ...] = ()
    service_scope: str | None = None


PUBLIC_OPERATIONS = (
    Operation(
        "post",
        "/api/v1/documents",
        "createDocument",
        "Tải tài liệu đầu tiên",
        "UserJWT",
        201,
        "accepted",
        DocumentRead,
        DocumentCreateRequest,
        "upload",
    ),
    Operation(
        "get",
        "/api/v1/documents",
        "listDocuments",
        "Danh sách thư viện tài liệu",
        "UserJWT",
        200,
        "accepted",
        DocumentPage,
    ),
    Operation(
        "get",
        "/api/v1/documents/{id}",
        "getDocument",
        "Chi tiết tài liệu",
        "UserJWT",
        200,
        "accepted",
        DocumentRead,
    ),
    Operation(
        "patch",
        "/api/v1/documents/{id}",
        "updateDocument",
        "Cập nhật thông tin tài liệu",
        "UserJWT",
        200,
        "proposed",
        DocumentRead,
        DocumentPatchRequest,
    ),
    Operation(
        "delete",
        "/api/v1/documents/{id}",
        "requestDocumentDeletion",
        "Yêu cầu xóa tài liệu",
        "UserJWT",
        202,
        "accepted",
        pending_fields=("deletion-job response",),
    ),
    Operation(
        "post",
        "/api/v1/documents/{id}/versions",
        "uploadDocumentVersion",
        "Tải phiên bản tài liệu",
        "UserJWT",
        201,
        "accepted",
        DocumentVersionRead,
        body_kind="upload",
        pending_fields=(
            "content signature validation, OOXML archive checks and quarantine policy",
        ),
    ),
    Operation(
        "get",
        "/api/v1/documents/{id}/versions",
        "listDocumentVersions",
        "Lịch sử phiên bản",
        "UserJWT",
        200,
        "accepted",
        DocumentVersionPage,
    ),
    Operation(
        "get",
        "/api/v1/documents/{id}/versions/{vid}",
        "getDocumentVersion",
        "Chi tiết phiên bản",
        "UserJWT",
        200,
        "accepted",
        DocumentVersionRead,
    ),
    Operation(
        "get",
        "/api/v1/documents/{id}/versions/{vid}/download",
        "downloadDocumentVersion",
        "Tải tệp nguồn",
        "UserJWT",
        200,
        "accepted",
        binary_response=True,
    ),
    Operation(
        "get",
        "/api/v1/classrooms/{cid}/documents/{id}/versions/{vid}/preview",
        "previewClassroomDocumentVersion",
        "Xem trước PDF của phiên bản đang được cấp quyền trong lớp",
        "UserJWT",
        200,
        "accepted",
        binary_response=True,
        media_type="application/pdf",
    ),
    Operation(
        "post",
        "/api/v1/documents/{id}/grants",
        "createDocumentGrant",
        "Chia sẻ tài liệu vào lớp",
        "UserJWT",
        201,
        "accepted-body-proposed-status",
        GrantRead,
        GrantCreateRequest,
        pending_fields=("grant creation success status",),
    ),
    Operation(
        "get",
        "/api/v1/documents/{id}/grants",
        "listDocumentGrants",
        "Danh sách quyền chia sẻ",
        "UserJWT",
        200,
        "accepted",
        GrantPage,
    ),
    Operation(
        "delete",
        "/api/v1/documents/{id}/grants/{gid}",
        "revokeDocumentGrant",
        "Thu hồi quyền chia sẻ",
        "UserJWT",
        204,
        "accepted",
    ),
    Operation(
        "get",
        "/api/v1/classrooms/{cid}/documents",
        "listClassroomDocuments",
        "Tài liệu trong lớp",
        "UserJWT",
        200,
        "accepted",
        DocumentPage,
    ),
    Operation(
        "get",
        "/api/v1/documents/{id}/versions/{vid}/jobs",
        "listVersionJobs",
        "Danh sách lượt xử lý",
        "UserJWT",
        200,
        "accepted",
        IngestionJobPage,
    ),
    Operation(
        "post",
        "/api/v1/documents/{id}/versions/{vid}/jobs",
        "retryVersionIngestion",
        "Yêu cầu thử xử lý lại",
        "UserJWT",
        202,
        "accepted",
        IngestionJobRead,
        pending_fields=("retry request/idempotency payload",),
    ),
    Operation(
        "get",
        "/api/v1/documents/{id}/versions/{vid}/jobs/{jid}",
        "getIngestionJob",
        "Trạng thái lượt xử lý",
        "UserJWT",
        200,
        "accepted",
        IngestionJobRead,
    ),
)

INTERNAL_OPERATIONS = (
    Operation(
        "get",
        "/internal/v1/versions/{version_id}/file",
        "streamIngestionFile",
        "Tệp phiên bản theo job",
        "ServiceJWT",
        200,
        "accepted",
        binary_response=True,
        pending_fields=("AI HTTP caller compatibility and end-to-end file retrieval"),
        service_scope="document:file:read",
    ),
    Operation(
        "get",
        "/internal/v1/classrooms/{classroom_id}/rag-scope",
        "getClassroomRagScope",
        "Phạm vi RAG hiện hành của lớp",
        "ServiceJWT",
        200,
        "accepted-path-proposed-dto",
        ClassroomRagScopeResponse,
        pending_fields=("AI-facing DTO",),
        service_scope="document:rag_scope:read",
    ),
    Operation(
        "post",
        "/internal/v1/rag-scope/validate",
        "validateRagScope",
        "Kiểm tra phạm vi tài liệu đã dùng",
        "ServiceJWT",
        200,
        "accepted-path-proposed-dto",
        RagScopeValidationResponse,
        RagScopeValidationRequest,
        pending_fields=("AI-facing DTO",),
        service_scope="document:rag_scope:validate",
    ),
    Operation(
        "post",
        "/internal/v1/versions/{version_id}/index-rebuilds",
        "requestAiIndexRebuild",
        "Yêu cầu Document tạo lại index cho exact active version",
        "ServiceJWT",
        202,
        "proposed",
        IndexRebuildReceipt,
        IndexRebuildRequest,
        pending_fields=("cross-owner approval and PostgreSQL recovery acceptance",),
        service_scope="document:index:rebuild",
    ),
    Operation(
        "get",
        "/internal/v1/versions/{version_id}/index-rebuilds/{job_id}",
        "getAiIndexRebuildStatus",
        "Trạng thái recovery index do Document sở hữu",
        "ServiceJWT",
        200,
        "proposed",
        IndexRebuildReceipt,
        pending_fields=("cross-owner approval and PostgreSQL recovery acceptance",),
        service_scope="document:index:rebuild:status",
    ),
)

_IMPLEMENTED_GATED_OPERATIONS = {"createDocument", "uploadDocumentVersion"}
_IMPLEMENTED_LIMITED_OPERATIONS = {"requestDocumentDeletion"}
_IMPLEMENTED_PENDING_INTEGRATION_OPERATIONS = {
    "streamIngestionFile",
    "getClassroomRagScope",
    "validateRagScope",
}

_ERROR_RESPONSE_COMPONENTS = {
    "400": "BadRequest",
    "401": "Unauthorized",
    "405": "MethodNotAllowed",
    "403": "Forbidden",
    "404": "NotFound",
    "409": "Conflict",
    "413": "PayloadTooLarge",
    "415": "UnsupportedMediaType",
    "422": "ValidationError",
    "429": "RateLimited",
    "500": "InternalError",
    "503": "ServiceUnavailable",
}

_MODEL_SET = (
    *public_contract_models(),
    *internal_contract_models(),
)


def _component_schemas() -> dict[str, Any]:
    schemas: dict[str, Any] = {}
    for model in _MODEL_SET:
        schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
        definitions = schema.pop("$defs", {})
        schemas.update(definitions)
        schemas[model.__name__] = schema
    return schemas


def _path_parameters(path: str) -> list[dict[str, Any]]:
    return [
        {
            "name": name,
            "in": "path",
            "required": True,
            "schema": {"type": "string", "format": "uuid"},
        }
        for name in _parameter_names(path)
    ]


def _parameter_names(path: str) -> list[str]:
    names: list[str] = []
    start = 0
    while True:
        opening = path.find("{", start)
        if opening < 0:
            return names
        closing = path.find("}", opening + 1)
        if closing < 0:
            raise ValueError(f"Unclosed path parameter in {path}")
        names.append(path[opening + 1 : closing])
        start = closing + 1


def _reference(model: type[BaseModel]) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{model.__name__}"}


def _error_response(
    description: str,
    *,
    retry_after: bool = False,
    allow: bool = False,
    authenticate: bool = False,
) -> dict[str, Any]:
    headers: dict[str, Any] = {
        "X-Correlation-ID": {"schema": {"type": "string", "format": "uuid"}},
        "X-Request-ID": {
            "description": "Compatibility alias of the canonical X-Correlation-ID.",
            "schema": {"type": "string", "format": "uuid"},
        },
    }
    if retry_after:
        headers["Retry-After"] = {
            "description": "Delta-seconds, when a retry delay is known.",
            "schema": {"type": "string", "pattern": "^[0-9]+$"},
        }
    if allow:
        headers["Allow"] = {"schema": {"type": "string"}}
    if authenticate:
        headers["WWW-Authenticate"] = {"schema": {"type": "string"}}
    return {
        "description": description,
        "headers": headers,
        "content": {"application/json": {"schema": _reference(DocumentErrorEnvelope)}},
        "x-error-contract-status": "DOC04-D01-B-ACCEPTED",
        "x-current-core-error-reference": _reference(CoreErrorEnvelope),
    }


def _error_responses() -> dict[str, dict[str, Any]]:
    descriptions = {
        "400": "The request is invalid.",
        "401": "Authentication is missing or invalid.",
        "405": "The HTTP method is not allowed for this path.",
        "403": "The actor or caller is not authorized.",
        "404": "The resource is not available.",
        "409": "The request conflicts with the current resource state.",
        "413": "The uploaded file exceeds the accepted limit.",
        "415": "The uploaded file format is not accepted.",
        "422": "The request does not match the contract.",
        "429": "The request is rate limited; Retry-After policy is pending.",
        "500": "An unexpected server error occurred.",
        "503": "A required dependency cannot be verified.",
    }
    return {
        _ERROR_RESPONSE_COMPONENTS[status]: _error_response(
            description,
            retry_after=status == "429",
            allow=status == "405",
            authenticate=status == "401",
        )
        for status, description in descriptions.items()
    }


def _request_body(operation: Operation) -> dict[str, Any] | None:
    if operation.body_kind == "upload":
        accepted_formats = list(
            dict.fromkeys(upload_format.value for upload_format in UPLOAD_EXTENSION_FORMAT.values())
        )
        properties = {
            "file": {
                "type": "string",
                "format": "binary",
                "description": (
                    "Accepted formats: "
                    + ", ".join(accepted_formats)
                    + ". The server validates actual file content; filename and client MIME are insufficient."
                ),
            }
        }
        required = ["file"]
        if operation.request_model is DocumentCreateRequest:
            properties["title"] = {"type": "string"}
            required.append("title")
        return {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": properties,
                        "required": required,
                        "additionalProperties": False,
                    }
                }
            },
            "x-contract-status": "accepted-DOC04-D02; ClamAV scan before persistence",
            "x-max-file-size-bytes": DEFAULT_UPLOAD_MAX_SIZE_BYTES,
            "x-max-file-size-configurable": True,
            "x-size-limit-source": "actual streamed bytes; do not trust Content-Length",
            "x-accepted-upload-formats": accepted_formats,
            "x-accepted-upload-extensions": list(UPLOAD_EXTENSION_FORMAT),
            "x-content-signature-validation": "implemented: PDF signature/EOF, UTF-8 text, OOXML manifest and package bounds",
            "x-ooxml-archive-and-quarantine-gate": "metadata bounds implemented; no extraction; uploaded bytes are streamed to the configured ClamAV scanner before persistence",
            "x-malware-scan-and-quarantine": "ClamAV INSTREAM scan is required before document/version/job writes; scanner errors fail closed",
        }
    if operation.request_model is not None:
        return {
            "required": True,
            "content": {"application/json": {"schema": _reference(operation.request_model)}},
            "x-contract-status": operation.status_state,
        }
    return None


def _operation(operation: Operation) -> dict[str, Any]:
    success_descriptions = {
        "createDocument": "201 after the configured ClamAV scanner accepts the bytes and the file, version and ingestion job are durable.",
        "uploadDocumentVersion": "201 after the configured ClamAV scanner accepts the bytes and the file and version are durable.",
        "requestDocumentDeletion": "202 records DELETING and revokes grants; it does not mean physical deletion or retention cleanup is complete.",
        "retryVersionIngestion": "202 acknowledges a retry request; it does not mean ingestion succeeded.",
        "revokeDocumentGrant": "204 acknowledges grant revocation; it does not mean derived index cleanup is complete.",
        "previewClassroomDocumentVersion": "Streams the exact active RAG PDF version only after the current class permission and active grant have both been rechecked.",
    }
    response: dict[str, Any] = {
        "description": success_descriptions.get(
            operation.operation_id,
            f"Runtime state {operation.success_status}; see x-runtime-status.",
        )
    }
    if operation.binary_response:
        response["content"] = {
            operation.media_type: {"schema": {"type": "string", "format": "binary"}}
        }
    elif operation.response_model is not None:
        response["content"] = {"application/json": {"schema": _reference(operation.response_model)}}
    if operation.path.endswith("/file"):
        response["headers"] = {
            "Content-Length": {"schema": {"type": "integer", "minimum": 0}},
            "Content-Type": {"schema": {"type": "string"}},
            "X-Content-SHA256": {"schema": {"type": "string", "pattern": "^[0-9A-Fa-f]{64}$"}},
        }
    elif operation.operation_id == "previewClassroomDocumentVersion":
        response["headers"] = {
            "X-Document-ID": {"schema": {"type": "string", "format": "uuid"}},
            "X-Document-Version-ID": {"schema": {"type": "string", "format": "uuid"}},
            "X-Content-SHA256": {"schema": {"type": "string", "pattern": "^[0-9A-Fa-f]{64}$"}},
            "Cache-Control": {"schema": {"type": "string", "const": "no-store"}},
        }

    result: dict[str, Any] = {
        "operationId": operation.operation_id,
        "summary": operation.summary,
        "description": f"Contract state: {operation.status_state}.",
        "security": [{operation.authentication: []}],
        "parameters": _path_parameters(operation.path)
        + [
            {
                "name": "X-Correlation-ID",
                "in": "header",
                "required": False,
                "schema": {"type": "string", "format": "uuid"},
            },
            {
                "name": "X-Request-ID",
                "in": "header",
                "required": False,
                "description": "Compatibility alias used only when X-Correlation-ID is absent.",
                "schema": {"type": "string", "format": "uuid"},
            },
        ],
        "responses": {
            str(operation.success_status): response,
            **{
                status: {"$ref": f"#/components/responses/{component}"}
                for status, component in _ERROR_RESPONSE_COMPONENTS.items()
            },
        },
        "x-contract-status": operation.status_state,
        "x-runtime-status": _runtime_status(operation.operation_id),
        "x-runtime-implemented": _runtime_status(operation.operation_id) != "planned",
        "x-resource-authorization-owner": "Document (local resource) + Core (class gate)",
        "x-pending-contract-fields": list(operation.pending_fields),
    }
    if operation.path.endswith("/file"):
        result["parameters"].append(
            {
                "name": "X-Ingestion-Job-ID",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "format": "uuid"},
            }
        )
    if operation.operation_id == "retryVersionIngestion":
        result["parameters"].append(
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": False,
                "schema": {"type": "string", "minLength": 1, "maxLength": 128},
            }
        )
    if operation.operation_id == "requestAiIndexRebuild":
        result["parameters"].append(
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "format": "uuid"},
            }
        )
    if operation.operation_id == "getAiIndexRebuildStatus":
        result["parameters"].extend(
            [
                {
                    "name": "document_id",
                    "in": "query",
                    "required": True,
                    "schema": {"type": "string", "format": "uuid"},
                },
                {
                    "name": "recovery_key",
                    "in": "query",
                    "required": True,
                    "schema": {"type": "string", "format": "uuid"},
                },
                {
                    "name": "expected_index_ref",
                    "in": "query",
                    "required": True,
                    "schema": {"type": "string", "minLength": 1, "maxLength": 512},
                },
            ]
        )
    if operation.method == "get" and operation.response_model in {
        DocumentPage,
        DocumentVersionPage,
        GrantPage,
        IngestionJobPage,
    }:
        result["parameters"].extend(
            [
                {
                    "name": "cursor",
                    "in": "query",
                    "required": False,
                    "description": "Opaque continuation cursor.",
                    "schema": {"type": "string", "maxLength": 512},
                },
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "schema": DocumentPageQuery.model_json_schema()["properties"]["limit"],
                },
            ]
        )
    request_body = _request_body(operation)
    if request_body:
        result["requestBody"] = request_body
    if operation.authentication == "ServiceJWT":
        result["x-approved-caller"] = "ai"
        result["x-required-service-audience"] = "document"
        result["x-required-service-scope"] = operation.service_scope
    if operation.operation_id == "createDocumentGrant":
        result["responses"]["200"] = {
            "description": "The active grant already exists for this document and classroom.",
            "content": {"application/json": {"schema": _reference(GrantRead)}},
        }
    return result


def _runtime_status(operation_id: str) -> str:
    if operation_id in _IMPLEMENTED_GATED_OPERATIONS:
        return "implemented-gated"
    if operation_id in _IMPLEMENTED_LIMITED_OPERATIONS:
        return "implemented-limited"
    if operation_id in _IMPLEMENTED_PENDING_INTEGRATION_OPERATIONS:
        return "implemented-pending-integration"
    return "implemented"


def build_openapi_document_contract() -> dict[str, Any]:
    paths: dict[str, dict[str, Any]] = {}
    for operation in (*PUBLIC_OPERATIONS, *INTERNAL_OPERATIONS):
        paths.setdefault(operation.path, {})[operation.method] = _operation(operation)
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "Lumi Document API contract",
            "version": "0.1.0",
            "description": (
                "Per-operation runtime status distinguishes implemented handlers, security-gated uploads, "
                "limited soft deletion, and AI integrations pending compatibility confirmation."
            ),
        },
        "paths": paths,
        "components": {
            "responses": _error_responses(),
            "securitySchemes": {
                "UserJWT": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": "User access tokens are validated live by Core Identity introspection.",
                },
                "ServiceJWT": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                    "description": "Shared SYS-02 Service JWT; audience=document and operation-specific scopes are accepted by DOC04-D08.",
                },
            },
            "schemas": _component_schemas(),
        },
        "x-runtime-status": "partial",
        "x-contract-status": "mixed implementation states; unresolved fields are identified per operation",
        "x-error-correlation-decision": "DOC04-D01-B-ACCEPTED",
        "x-inbound-document-audience": "document",
        "x-inbound-document-scopes": {
            f"{operation.method.upper()} {operation.path}": operation.service_scope
            for operation in INTERNAL_OPERATIONS
        },
        "x-ai-dto-status": "PROPOSED-PENDING-CROSS-TEAM-CONFIRMATION",
    }
