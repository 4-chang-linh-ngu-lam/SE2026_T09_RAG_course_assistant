# DOC-04 — DTO, OpenAPI and Error Contract Report

**Trạng thái:** DOC-04 — IMPLEMENTED LOCALLY, PENDING TECHNICAL LEAD REVIEW.
**Baseline:** `85c504c1278f6f3b96514b3f21731d218c79104f` · branch `codex/rag-technical-discovery`.
**Design:** DOC-T02–T07, DOC-D06/D07, CORE-T03/T04, SYS-D02/D05 và FRS Document.
**Giới hạn:** Tạo DTO/OpenAPI/error foundation và compatibility mapping. Không có persistence/API business route, CRUD, grant, upload flow, gateway route, RAG behavior hoặc live Web adapter.

## Current implementation addendum — 2026-12-01

DOC-04 là báo cáo lịch sử về contract foundation. Sau giai đoạn đó, runtime đã triển khai public Document APIs và bổ sung operation thứ 17 theo integration acceptance:

| Method / path | Quyền hiện hành | Resource/version checks | Response |
|---|---|---|---|
| `GET /api/v1/classrooms/{cid}/documents/{id}/versions/{vid}/preview` | User JWT + Core `DOCUMENT_READ` cho đúng `cid` | Active grant đúng `document_id + classroom_id`; document còn ACTIVE; `vid` đúng active RAG version; grant được đọc lại sau Core authorization; chỉ PDF STORED | Binary PDF inline, `no-store`, document/version IDs và SHA-256 headers; không trả `storage_key` |

Không có owner bypass cho route lớp học. Lớp khác, grant bị thu hồi, document/version stale hoặc unauthorized đều trả 404; Core outage fail closed. Format không phải PDF trả 415, vì accepted structured extraction DTO cho TXT/Markdown/PPTX/DOCX chưa được chốt. Route được mở qua BFF `/api/v1`; viewer dùng exact active version và citation page, không tự tìm latest khác. Tests `test_class_preview_is_bound_to_active_class_grant_and_exact_pdf_version`, `test_class_preview_denies_wrong_class_and_revocation_before_opening_storage`, OpenAPI snapshot/validator và frontend route/client tests là bằng chứng local; PostgreSQL revocation race/runtime vẫn là gate.

Trước recovery addendum, contract inventory có **17 public + 3 internal** operations. Các bảng DOC-04 bên dưới mô tả inventory lúc baseline DOC-04 (16 public); các addendum này là trạng thái runtime/contract mới hơn.

AI-index recovery addendum: `POST /internal/v1/versions/{version_id}/index-rebuilds` và `GET /internal/v1/versions/{version_id}/index-rebuilds/{job_id}` dùng caller `ai` với các scope `document:index:rebuild` và `document:index:rebuild:status`. Request dùng `recovery_key` mới, `expected_index_ref` và exact Document/version; Document kiểm tra document ACTIVE, version là active RAG version, có active grant, file STORED và index ref chưa đổi. Nếu đổi trong lúc recovery, API trả trạng thái hiện hành thay vì kích hoạt index stale. Nếu phù hợp, Document tạo ingestion job mới; worker hiện có đọc file bằng job ID mới và cập nhật index ref sau AI publish. Đây là internal contract proposal mới, cần owner acceptance và PostgreSQL concurrency/restart evidence trước final acceptance.

Inventory hiện hành: **17 public + 5 internal** operations; ba internal operation cũ thuộc DOC-T04 và hai recovery operation là proposal local.

## 1. Discovery findings và accepted-design mapping

| Source | Accepted/current fact | DOC-04 implementation |
|---|---|---|
| DOC-T03 | Có đúng 16 public operations. Upload 201 chỉ sau durable storage + DB record; document deletion 202; retry 202; revoke 204. R1 chốt 50 MB decimal = 50,000,000 bytes/file, năm format theo B3, cursor page 20/100 và các request/error choices D01–D09. | 16 operation inventory và `accepted`/`proposed`/`accepted-path-proposed-dto` markers trong planned OpenAPI. Không tạo route. |
| DOC-T04 | Có ba Document→AI internal groups: version file, classroom RAG scope, scope validate. Service JWT dùng chung; D08 chốt caller `ai`, audience `document` và scope riêng mỗi operation. AI-facing DTO/job claim details vẫn pending. | Ba operation nhóm và exact scope registry được đưa vào planned OpenAPI. File metadata/job header được phản ánh; internal DTO vẫn PROPOSED/PENDING CONFIRMATION. |
| DOC-T02 / Document database | IDs là UUID; lifecycle/file/job status có enum hiện dùng; storage key, index ref, lease/token và remote job identity là service-internal. | Strict Pydantic read/request models; public models bỏ `storage_key`, `index_ref`, `lease_token`, `ai_job_id`, attempt/lease fields. Internal DTO riêng được tách khỏi public. |
| DOC-D06 / CORE-T03 | Core quyết định class-side membership/assignment. Document quyết định owner/grant/version. `allowed=true` không cấp quyền tài nguyên. | Matrix và HTTP client ở DOC-03 giữ resource authorization phía Document; DTO không nhận `owner_id` trên create request. Không query/import Core. |
| SYS-D02 / SYS-D05 | Core/Web dùng `X-Correlation-ID` và Core envelope `correlation_id`; D01 chọn thống nhất canonical field/header này, `X-Request-ID` là alias. User token chữ ký không tự chứng minh session còn active. | Document error DTO/OpenAPI dùng `correlation_id`; alias/precedence deterministic được kiểm thử. UserJWT chỉ là planned scheme; CORE-10 vẫn là gate cho live routes. |
| Web Document | UI view-model dùng camelCase, live operations trả 503; Core proxy allowlist chưa có Document endpoints; chưa có Document transport decoder. | Báo cáo mapping tương thích, không bật live adapter/proxy hoặc thay đổi UI. |

## 2. DTO foundation và security boundary

- DTO dùng UUID, timezone-aware datetime, enum lifecycle/file/job status, strict booleans/integers/strings và `extra=forbid`; request dùng model riêng. Pagination query dùng cursor opaque với `limit` 1–100, default 20. Model DTO không serialize SQLAlchemy entities.
- `DocumentRead` chứa identity/owner/title/lifecycle, latest/active version summary, ingestion status và `rag_ready`. `DocumentVersionRead`, `GrantRead`, `IngestionJobRead` chỉ chứa metadata dùng cho contract. Không có `storage_key`, filesystem path, `index_ref`, `ai_job_id`, idempotency key, attempt/lease time/token trong public DTO.
- `DocumentAuthorizationAction` chỉ liệt kê `DOCUMENT_READ`, `DOCUMENT_SHARE`, `DOCUMENT_MANAGE`. Core request DTO khớp `{user_id, resource_type:"class", resource_id, action}`; response chỉ có `{allowed:boolean}`.
- AI-facing `RagScopeDocumentRef`, classroom scope và validation DTO là PROPOSED; `index_ref` chỉ xuất hiện trong DTO nội bộ. Chưa được coi là cross-team contract.
- Upload request schema mô tả multipart `file` và `title`; không nhận `owner_id`. Stream preflight tính actual bytes theo bounded reads, rewind stream, giới hạn mặc định 50,000,000 bytes qua `DOCUMENT_MAX_UPLOAD_SIZE_BYTES`. Filename validation giữ Unicode, không rewrite và map accepted extensions; extension/client MIME không xác nhận nội dung. `description` từ Web chưa có trong DOC-T02/T03. Content signature, OOXML archive/quarantine và malware scan vẫn là DOC-05 gates.

## 3. Public API inventory — DOC-T03 (16 operations)

“Auth” dưới đây mô tả planned contract. Hiện không có public UserJWT business route trong runtime. Resource authorization được kiểm bởi Document; class gate gọi Core qua CORE-T03 khi behavior được triển khai sau.

| # | Method / path | Planned auth / identity | Request → response / success | Error / resource authorization owner | Status / implementation task |
|---:|---|---|---|---|---|
| 1 | `POST /api/v1/documents` | User JWT; owner lấy từ verified actor | multipart `file,title` → `DocumentRead`; 201 sau durable acceptance | 400/401/403/409/413/415/422/429/503; Document owner | 201 accepted; 50,000,000-byte configurable cap; content signature/quarantine vẫn DOC-05 |
| 2 | `GET /api/v1/documents` | User JWT; owner-scoped library | cursor page `DocumentPage`; `limit` default 20, max 100; 200 | 401/403/422/503; Document owner | Cursor shape/default/max accepted; stable query/order implementation thuộc DOC-05 |
| 3 | `GET /api/v1/documents/{id}` | User JWT | `DocumentRead`; 200 | 401/403/404/503; Document owner/reader policy | Planned; DOC-05 |
| 4 | `PATCH /api/v1/documents/{id}` | User JWT; owner | `DocumentPatchRequest(title)` → `DocumentRead`; 200 đề xuất | 401/403/404/422/503; Document owner | Success/body detail proposed; DOC-05 |
| 5 | `DELETE /api/v1/documents/{id}` | User JWT; owner | 202; no physical-delete completion implied | 401/403/404/503; Document owner | 202 accepted; retention/deletion remains DOC-OD-09; DOC-05/11 |
| 6 | `POST /api/v1/documents/{id}/versions` | User JWT; owner | multipart `file` → `DocumentVersionRead`; 201 after durable storage | 401/403/404/409/413/415/422/503; Document owner | 201, five formats and 50,000,000-byte cap accepted; content validation/quarantine pending; DOC-05 |
| 7 | `GET /api/v1/documents/{id}/versions` | User JWT; owner/authorized reader | `DocumentVersionPage`; cursor `limit` 20/100; 200 | 401/403/404/422/503; Document owner/grant | Cursor page accepted; stable DB ordering in DOC-05 |
| 8 | `GET /api/v1/documents/{id}/versions/{vid}` | User JWT; owner/authorized reader | `DocumentVersionRead`; 200 | 401/403/404/503; Document owner/grant | Planned; DOC-05 |
| 9 | `GET /api/v1/documents/{id}/versions/{vid}/download` | User JWT; class gate + local grant/version | binary stream; 200 | 401/403/404/503; Core class gate + Document grant/version | TTL/revoke stream semantics pending; DOC-05/06/07 |
| 10 | `POST /api/v1/documents/{id}/grants` | User JWT; assigned staff + owner/grant policy | accepted `{classroom_id}` → `GrantRead`; proposed 201 | 401/403/404/409/422/503; Core class gate + Document grant policy | One classroom per request accepted; Web may issue multiple independent requests; DOC-06 |
| 11 | `GET /api/v1/documents/{id}/grants` | User JWT; owner/authorized staff | `GrantPage`; cursor `limit` 20/100; 200 | 401/403/404/422/503; Document grant policy | Cursor page accepted; reader scope in DOC-06 |
| 12 | `DELETE /api/v1/documents/{id}/grants/{gid}` | User JWT; assigned staff + grant policy | 204; does not imply index cleanup | 401/403/404/503; Core class gate + Document grant policy | 204 accepted; DOC-06/07 |
| 13 | `GET /api/v1/classrooms/{cid}/documents` | User JWT; current class permission + grant | `DocumentPage`; cursor `limit` 20/100; 200 | 401/403/404/422/503; Core class gate + Document grant/version | Concealment accepted; class/grant authorization implementation DOC-05/06 |
| 14 | `GET /api/v1/documents/{id}/versions/{vid}/jobs` | User JWT; owner/authorized reader | `IngestionJobPage`; cursor `limit` 20/100; 200 | 401/403/404/422/503; Document owner/grant | Public job DTO avoids internal lease/AI identity; authorization DOC-05/08 |
| 15 | `POST /api/v1/documents/{id}/versions/{vid}/jobs` | User JWT; owner | proposed retry body → `IngestionJobRead`; 202 | 401/403/404/409/422/429/503; Document owner + job state | 202 accepted; does not mean ingestion succeeded; idempotency/Retry-After detail pending; DOC-05/08 |
| 16 | `GET /api/v1/documents/{id}/versions/{vid}/jobs/{jid}` | User JWT; owner/authorized reader | `IngestionJobRead`; 200 | 401/403/404/503; Document owner/grant | Planned; DOC-05/08 |

All 16 appear in `contracts/openapi.json` with explicit security, success status, common error responses and operation status. Proposed request/response details are marked; no fake response handler is mounted.

## 4. Internal DOC-T04 operation groups

| Method / path | Caller/auth | DTO/response | Scope/resource check | Status |
|---|---|---|---|---|
| `GET /internal/v1/versions/{version_id}/file` | `ai` caller; shared Service JWT `aud=document`, `document:file:read` | binary stream; required `X-Ingestion-Job-ID`; `Content-Length`, `Content-Type`, `X-Content-SHA256` | Must bind requested version to ingestion job and Document; no filesystem path/Base64. No stream endpoint implemented. | Path/auth accepted; AI job-claim details pending DOC-07 |
| `GET /internal/v1/classrooms/{classroom_id}/rag-scope` | `ai` caller; `aud=document`, `document:rag_scope:read` | Classroom + active document/version/index refs | Document grant/version source-of-truth; exact AI DTO/index reference semantics unconfirmed. | Auth mapping accepted; DTO pending AI confirmation |
| `POST /internal/v1/rag-scope/validate` | `ai` caller; `aud=document`, `document:rag_scope:validate` | Request has classroom + used scope; response `{valid, invalid_documents}` | Revalidate grants/version before retrieval result; exact AI DTO unconfirmed. | Auth mapping accepted; DTO pending AI confirmation |

These are contract-only entries. File streaming, job binding, active scope lookup, and validation logic are not implemented in DOC-04.

## 5. Planned OpenAPI and runtime separation

- Snapshot source: `services/document/src/document_service/contracts/openapi.py`; artifact: `services/document/contracts/openapi.json`. Snapshot test verifies 16 public + 3 internal method/path pairs, separate `UserJWT` and `ServiceJWT` security schemes and `x-runtime-implemented=false`; OpenAPI Spec Validator 0.9.0 additionally validates the full OpenAPI 3.1 structure and local refs.
- `services/document/src/document_service/main.py` still registers only `/health/live` and `/health/ready`; `openapi_url=None`. Contract-only operations cannot be invoked on the live service and no placeholder 200/201/202 handler exists.
- Error body uses canonical `correlation_id`; `X-Correlation-ID` is canonical and `X-Request-ID` remains an alias. Success/error middleware and outbound Core requests use one UUID; a valid canonical header wins conflicts, an alias is used only when canonical is absent, and an invalid canonical value generates a new UUID.
- Error handler preserves only `WWW-Authenticate`, `Allow`, and valid delta-seconds `Retry-After`; canonical correlation/content/security headers override exception headers. It does not return validation input, arbitrary exception detail, SQL error, token or filesystem path. 405 maps to `HTTP_ERROR`; unknown 4xx and 5xx fallbacks remain distinct. 413/415 use Core-compatible generic `HTTP_ERROR`; route behavior is not implemented.

## 6. Web compatibility review

| Web surface | Current evidence | Document mapping / gap |
|---|---|---|
| Domain | `apps/web/src/lib/domain.ts`: `DocumentItem`, `DocumentVersion`, `ClassDocumentGrant`, `DocumentReaderModel`, `DocumentCapabilityPolicy`; presentation fields use camelCase. | API DTO uses snake_case IDs and server states. `currentVersion` can derive from `latest_version.version_number`; UI `READY` may map from ingestion `SUCCEEDED`, but this mapping is proposed. |
| Upload/share inputs | `apps/web/src/lib/data/port.ts`: upload input includes optional `description`; share sends `classIds[]`. | `description` is absent from accepted DOC-T02/T03; DOC04-D09 accepts one `classroom_id` per request. Web will need a later adapter; no decoder/adapter was added. |
| Extra view data | Web types include owner/class names, page/slide/locator metadata, notes/bookmarks, and UI capability flags. | These fields are not all Document-owned or in the 16 DOC-T03 operations. FRS D05 notes/bookmarks are not in this API inventory; do not fake values. |
| Live adapter/proxy | `apps/web/src/lib/data/integrations.ts` says document pending-contract; `data/live.ts` returns 503; `api/operations.ts` allowlists Core only; `api/proxy.ts` forwards only allowlisted operations. | No live Document operation, proxy route or UI behavior changed. Web decoder evidence is not applicable until the backend response contract is approved. |

## 7. DOC04-D01–D09 accepted decisions

Technical Lead ACCEPTED all nine decisions in R1. The detailed authoritative record, rationale, contract impacts and deferred items is [15_DOC04_CONTRACT_DECISIONS.md](15_DOC04_CONTRACT_DECISIONS.md); it supersedes the tentative option table from the initial DOC-03/DOC-04 report.

| Decision | Applied in R1 | Still deferred / separate task |
|---|---|---|
| DOC04-D01 = B | Body uses `error.correlation_id`; `X-Correlation-ID` is canonical; `X-Request-ID` is compatibility alias. Core/Web conflicts are handled deterministically. | Event payload fields outside DOC04-D01 are unchanged. |
| DOC04-D02 = B | Five accepted formats; default 50,000,000 bytes/file; configurable; actual streamed bytes are counted. | Content signature/MIME sniffing, OOXML limits, malware scan/quarantine and exact filename length/normalization are DOC-05 security gates. |
| DOC04-D03 = A | Original Unicode filename remains display metadata; rejects path separators/NUL/control/empty names; backend storage key is independent. | Download Content-Disposition policy, maximum filename length and Unicode normalization details. |
| DOC04-D04 = A | Cursor page `{items,next_cursor}`, `limit` default 20/max 100; DTO validation and OpenAPI match. | Stable database ordering/tie-breaker and filter/query implementation belong to DOC-05. |
| DOC04-D05 = A | 401 unauthenticated; 404 absent/concealed; 403 visible but action denied; 503 unverified dependency. | Route-specific owner/grant/class authorization remains DOC-05/DOC-06. |
| DOC04-D06 = A | `Retry-After` delta-seconds is preserved only when a known delay is supplied; invalid/arbitrary exception headers are not forwarded. | No worker retry duration or backoff schedule is selected. |
| DOC04-D07 = A | Core Identity is authoritative for live User token/account/session/revocation validation; public Document business APIs remain unavailable until adopted. | CORE-10 design/implementation review is separate; endpoint/scope/transport/DTO are not frozen. |
| DOC04-D08 = B | `ai` → audience `document`; scopes `document:file:read`, `document:rag_scope:read`, `document:rag_scope:validate` are operation-specific. | AI-facing DTO, job claims and real trust/key provisioning remain pending DOC-07/DOC-08 and runtime operations. |
| DOC04-D09 = A | Grant POST has one `classroom_id`; `owner_id`/`granted_by` are not client authorization inputs. | Web `classIds[]`, `description`, notes/bookmarks require later adapter/FRS scope review; not removed from Business Rules. |

## 8. DOC04-RV03–06 response

| Finding | Resolution | Evidence | Status / remaining blocker |
|---|---|---|---|
| DOC04-RV03 — HTTP protocol headers | Error handlers preserve only `WWW-Authenticate`, `Allow`, and syntactically valid delta-seconds `Retry-After`; arbitrary exception/upstream headers are discarded. Canonical correlation, JSON content type, `Cache-Control` and `X-Content-Type-Options` are applied after filtering and cannot be replaced by exception metadata. Handles FastAPI `HTTPException` and framework-generated Starlette 405. | `services/document/src/document_service/errors.py`; `tests/test_contracts.py::test_fastapi_exception_preserves_only_allowlisted_protocol_headers`, `test_starlette_method_error_preserves_allow_and_uses_client_error_mapping`, `test_retry_after_is_preserved_only_as_delta_seconds`. | RESOLVED locally; no runtime business routes. |
| DOC04-RV04 — HTTP 405/error fallback | 405 keeps HTTP status and `Allow`; reuses Core-compatible fallback code `HTTP_ERROR`. Unknown 4xx maps to `HTTP_ERROR`; 5xx maps to `INTERNAL_ERROR`; safe messages never expose exception detail. | `errors.py::_error_code/_error_message`; `tests/test_contracts.py::test_starlette_method_error_preserves_allow_and_uses_client_error_mapping`. | RESOLVED locally. |
| DOC04-RV05 — Correlation consistency | D01-B applied: canonical `correlation_id`/`X-Correlation-ID`; `X-Request-ID` alias. Valid canonical wins conflict; alias is used only if canonical is absent; invalid canonical causes a new UUID. Both response headers, error body and outbound Core request share that UUID. ID is not auth evidence. | `errors.py::correlation_id_middleware`; `core_authorization.py::check_class_action`; `test_canonical_header_wins_conflict_and_invalid_canonical_generates_new_id`, success/error/validation/auth/dependency tests and outbound Core mock. | RESOLVED locally; event payload fields remain outside D01. |
| DOC04-RV06 — OpenAPI structural validation | Snapshot comparison is supplemented with OpenAPI 3.1 validator, local `$ref` resolution, unique operation IDs, method/path uniqueness, required path parameters, request/response/security checks, multipart/binary schemas, runtime separation and contract-status markers. Validator is test/dev-only. | `services/document/pyproject.toml`; tests `test_openapi_31_structural_validation_resolves_refs_and_operation_ids`, `test_openapi_upload_binary_and_internal_file_contracts_are_distinct`, `test_runtime_application_does_not_mount_planned_business_routes`. | RESOLVED locally: OpenAPI Spec Validator 0.9.0 ran from a temporary target; it is not a runtime dependency. |

## 9. DOC04-AC01–11

| AC | Trạng thái | Evidence / limitation |
|---|---|---|
| DOC04-AC01 — Inventory 16 public operations | LOCAL PASS | Exact method/path inventory in `PUBLIC_OPERATIONS` and report table. |
| DOC04-AC02 — Internal groups | LOCAL PASS (contract inventory) | Three DOC-T04 groups mapped; AI-facing shapes remain proposed. |
| DOC04-AC03 — DTO types/statuses | PARTIAL | Public request/status/page DTO validation matches accepted fields; AI-facing internal response DTO remains PROPOSED/PENDING confirmation. |
| DOC04-AC04 — No internal metadata leak in public DTO | LOCAL PASS | DTO/snapshot excludes storage key/path, index ref, lease, AI job and retry internals; regression tests reject unknown sensitive fields. |
| DOC04-AC05 — Public/internal auth separated | LOCAL PASS (contract level) | OpenAPI uses distinct schemes and Service JWT dependency exists; no public UserJWT runtime route. |
| DOC04-AC06 — Error/status/correlation | LOCAL PASS | Canonical correlation mapping, accepted concealment statuses and delta-seconds Retry-After; tests cover 401/405/429/422/dependency failures and secret-safe headers/body. |
| DOC04-AC07 — Planned OpenAPI + snapshot | LOCAL PASS | JSON snapshot matches builder; runtime routes are not generated/exposed from it. |
| DOC04-AC08 — No planned route exposed as implemented | LOCAL PASS | Runtime route test asserts health-only paths; no fake success handler. |
| DOC04-AC09 — Web compatibility evidence | PARTIAL | Domain/input/adapter/proxy mapping documented; no decoder or live adapter added because API details remain unresolved. |
| DOC04-AC10 — Open decisions recorded | LOCAL PASS | Accepted DOC04-D01–09 and separate deferred gates are recorded in the decision register; CORE-10 and AI DTOs are not frozen here. |
| DOC04-AC11 — Runtime API/gateway/consumer integration | BLOCKED / NOT IMPLEMENTED | Routes, gateway allowlist and Web consumer are intentionally absent; runtime/server evidence is unavailable. |

## 10. Verification and changed files

Các targeted test và local checks được ghi tại [DOC-03 report](13_DOC03_IMPLEMENTATION_REPORT.md). Lần chạy DOC-03/DOC-04-R1 cuối đạt 87 test, gồm structural validation OpenAPI 3.1. Kết quả rộng hơn trước đó (114 passed / 13 PostgreSQL tests skipped) có trước các sửa đổi R1 cuối, chỉ là bằng chứng lịch sử chứ không đại diện cho trạng thái R1 hiện tại. Không chạy Docker build, migration database, kiểm thử server/Production hoặc full repository suite. Không sửa Web, Core logic, AI/RAG, Business Rules, accepted architecture hoặc shared `lumi-service-auth`.

DOC-04 source/test/contract changes are limited to:

- `services/document/src/document_service/contracts/dto.py`, `contracts/openapi.py`, `contracts/openapi.json` — strict DTOs, contract operation inventory and snapshot artifact.
- `services/document/src/document_service/errors.py`, `main.py` — safe envelope and request-ID compatibility handling on existing health app only.
- `services/document/tests/test_contracts.py`, `tests/test_foundation.py` — snapshot, validation, route-isolation and error-envelope regressions.
- `services/document/README.md`, this report, and Master Implementation Plan — setup and acceptance status.

R1 changed/new paths and unified diff are compared against the initial 66-file review bundle and enumerated in `DOC-03-DOC-04-R1-review-delta.zip`. That delta contains only files that differ from the initial bundle, plus current R1 reports, test evidence, diff summary and SHA-256 manifest; it excludes `docs/problem/` and `stitch-rag-consistency.zip`.

## 11. Phase 5 PostgreSQL schema finding

Testing PostgreSQL metadata comparison found that Base-provided audit timestamps were missing from the initial schema: `DocumentGrant.created_at/updated_at` and `DocumentVersion.updated_at`. The applied revision `0001` was preserved; additive revision `0002` adds these non-null, timezone-aware columns with `now()` server defaults. The integration tests verify metadata parity and timestamp backfill for rows created under revision `0001`. A test bug that passed a SQLAlchemy `URL` through `str()` (masking its password as `***`) was corrected by rendering with `hide_password=False` only at the connection boundary while keeping `hide_parameters=True`; another test now uses the driver connection type expected by the bootstrap helper.

The Testing server full Document suite at `3c95aca` reported 177 passed / 5 failed and exposed the timestamp drift. After remediation, the full Document suite passed **183/183** on an isolated local PostgreSQL 18.3 cluster, including the PostgreSQL schema/constraint tests and existing-row timestamp backfill. The temporary cluster was stopped and removed. PostgreSQL 16 Testing-server acceptance remains **NOT VERIFIED** because SSH became unavailable before the latest migration could be pulled and run.
