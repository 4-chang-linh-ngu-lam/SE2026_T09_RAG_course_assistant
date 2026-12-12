# DOC-03 — Authentication Foundation Report

**Trạng thái:** DOC-03 — IMPLEMENTED LOCALLY, PENDING TECHNICAL LEAD REVIEW.
**Baseline:** `85c504c1278f6f3b96514b3f21731d218c79104f` · branch `codex/rag-technical-discovery`.
**Design:** SYS-D05/SYS-02, CORE-T03/T04 và DOC-D06/D07, DOC-T04.
**Scope boundary:** chỉ shared Service JWT adoption và Core authorization transport adapter. Không triển khai CRUD, grants, upload orchestration, ingestion worker, user JWT issuer/session store, Core business logic hoặc runtime business routes.

## 1. Accepted design mapping

| Accepted design | Existing implementation | DOC-03 change / boundary |
|---|---|---|
| SYS-02/CORE-T04: một shared RS256 Service JWT package; không duplicate protocol/key store | `packages/service-auth` cung cấp `ServiceAuthConfig`, signer/verifier, principal và typed exceptions; Core map Settings ở `services/core/app/common/service_jwt.py`. | Document import trực tiếp `lumi_service_auth`; không import Core và không tự tạo JWT logic. Package được khai báo `lumi-service-auth==0.1.0`. |
| SYS-02 claims/key policy + DOC04-D08 | Shared verifier ràng buộc `kid` → issuer/subject/public key/audience/scopes; `token_type=service`, `iat/exp`, TTL tối đa 300 giây, skew tối đa 30 giây. D08 chốt caller `ai`, audience `document` và scope mỗi operation. | Document dependency chuyển lỗi credential thành 401, scope/caller denial thành 403 và cấu hình trust thiếu/sai thành 503; constants/registry kiểm tra đúng scope theo route. |
| CORE-T03: `POST /internal/v1/authorization/check` | Core hiện nhận `{user_id, resource_type:"class", resource_id, action}`, trả `{allowed:boolean}`, `aud=core`, `scope=core:check_access`; caller `document` chỉ được dùng ba action Document. | `CoreAuthorizationClient` chỉ có `DOCUMENT_READ`, `DOCUMENT_SHARE`, `DOCUMENT_MANAGE`; không gọi legacy GET và không fallback X-Service-Key. |
| DOC-D06: Core class gate + Document resource authorization | Core xác minh membership/assignment/class; Document sở hữu owner/grant/version. | Client chỉ trả `bool` cho quyết định lớp; lỗi mạng, status không phải 200, response sai shape hoặc correlation mismatch ném dependency/protocol error. Resource authorization vẫn thuộc DOC-05/06. |
| SYS-D02 / DOC-T04: request correlation và nội bộ không public | DOC04-D01-B chốt `correlation_id`/`X-Correlation-ID` canonical; `X-Request-ID` là compatibility alias. Runtime Document chưa có gateway route. | Error body, success/error headers và Core client propagation dùng một ID canonical. Không thêm host port hoặc gateway route. |
| SYS-D05: user/session status vẫn do Identity/Core sở hữu | Document không có DB Core access và không có contract kiểm tra trạng thái/session revocation xuyên service. | Không tạo User JWT validator riêng và không expose public business routes. Planned UserJWT trong OpenAPI chưa được bật trong runtime. |

## 2. Implementation

- `services/document/src/document_service/auth.py` map config vào shared package và cung cấp FastAPI dependency factory. Wrapper `require_document_ai_scope` chỉ nhận ba scope DOC04-D08 với caller `ai`/audience `document`; internal routes chưa được mount. Thiếu trust/key config fail closed.
- Tests dùng key RSA tạm và test-only trust entries cho issuer/caller. Bao phủ valid token, token type User, HMAC User JWT, thiếu credential, legacy `X-Service-Key`, hết hạn, sai issuer/audience/scope, `kid` lạ, caller không allowlist, scope không thuộc registry và trust config chưa provision.
- `services/document/src/document_service/core_authorization.py` dùng shared signer cho `aud=core`, scope `core:check_access`; request được validate nghiêm ngặt với `resource_type=class`. Core action enum giới hạn đúng ba action. Response chỉ chấp nhận HTTP 200, JSON `{allowed: bool}` không field thừa và `X-Correlation-ID` khớp request. `false` là business deny; lỗi upstream là exception và không bao giờ thành allow.
- Client yêu cầu base URL origin hợp lệ và timeout hữu hạn, configurable, không có numeric default. Không retry, không positive cache, không log token, không import database/ORM và không gọi HTTP trong transaction. Mock transport tests kiểm tra payload, JWT claims, request ID, finite timeout, false, non-success, malformed response và không retry/cache.
- `services/document/src/document_service/errors.py` phát envelope an toàn với `error.correlation_id`, canonical `X-Correlation-ID` và alias `X-Request-ID` theo DOC04-D01-B. Exception chỉ giữ `WWW-Authenticate`, `Allow`, và delta-seconds `Retry-After`; canonical/content/security headers luôn do application đặt.
- `services/document/pyproject.toml`, Document CI, Dockerfile, root `.dockerignore` và Compose được cập nhật để cài shared package từ local monorepo path. Docker build context là repository root; runtime image cài wheelhouse offline. Compose không mở port Document. Key provisioning/rotation không được thêm.

### DOC-03-R1 review findings

| Finding | Resolution | Evidence | Status / remaining blocker |
|---|---|---|---|
| DOC03-RV03 — HTTP client lifecycle | Giữ client hiện tại với `AsyncClient` được mở/đóng trong mỗi call; không có module-global client bị rò lifecycle. Trước DOC-12 cross-service integration/SYS-06 load cần chuyển sang AsyncClient do application lifespan sở hữu và dùng connection pooling. | `services/document/src/document_service/core_authorization.py::CoreAuthorizationClient`; mock transport tests không phụ thuộc network. | DEFERRED đến DOC-12/SYS-06; pooling/load chưa kiểm chứng. |
| DOC03-RV04 — Shared configuration adapter | Bỏ mapping duplicate; `service_auth_config()` ở `services/document/src/document_service/service_auth.py` là adapter duy nhất. Inbound dependency và outbound Core signer import cùng function. | `auth.py::require_service_jwt`, `core_authorization.py::CoreAuthorizationClient`; `tests/test_core_authorization.py::test_inbound_and_outbound_share_one_document_service_auth_config_adapter`. | RESOLVED locally; shared `lumi_service_auth` protocol/Core không đổi. |

### DOC04-D08 accepted Service JWT registry mapping — runtime chưa provision

DOC-T04 + DOC04-D08 chốt AI caller registry:

| Caller | Audience | Scope | Operation |
|---|---|---|---|
| `ai` | `document` | `document:file:read` | `GET /internal/v1/versions/{version_id}/file` |
| `ai` | `document` | `document:rag_scope:read` | `GET /internal/v1/classrooms/{classroom_id}/rag-scope` |
| `ai` | `document` | `document:rag_scope:validate` | `POST /internal/v1/rag-scope/validate` |

Mapping trên đã accepted và được code/OpenAPI constants ràng buộc. Runtime key/trust-map provisioning và AI-facing DTO/job claim compatibility vẫn pending; không có key/trust map thực tế hay business route nào được provision.

## 3. Verification evidence

Các lệnh chạy trong Python 3.12.14 của môi trường quản lý workspace `services/core/.venv`; không cài package vào Python hệ thống.

| Command / check | Exit | Kết quả |
|---|---:|---|
| DOC-03/DOC-04-R1 targeted regressions: `python -m pytest tests/test_foundation.py tests/test_auth.py tests/test_core_authorization.py tests/test_contracts.py tests/test_upload_policy.py -q -W error -p no:cacheprovider` (Python 3.12.14; `PYTHONPATH=src` + OpenAPI validator temporary target) | 0 | 87 passed trong 3.19s. Bao gồm OpenAPI 3.1 structural validation bằng `openapi-spec-validator` 0.9.0. Bộ lệnh này không chạy PostgreSQL integration tests. |
| `ruff check --no-cache src tests` | 0 | All checks passed. |
| `ruff format --check --no-cache src tests` | 0 | 28 files already formatted. |
| `docker compose --profile document config --quiet` | 0 | Compose cấu hình hợp lệ; không build/chạy container. |
| `python -m pip install --dry-run --no-index --no-build-isolation -e .` tại `services/document` | 0 | Runtime dependency resolution thành công offline; `lumi-service-auth==0.1.0` được thỏa bởi local monorepo package. OpenAPI validator không nằm trong runtime dependencies. |
| Build wheel `packages/service-auth` + `services/document`, cài vào target tạm và import từ working directory ngoài repo | 0 | `lumi_document_service-0.1.0-py3-none-any.whl` và `lumi_service_auth-0.1.0-py3-none-any.whl`; import consumer độc lập đạt. METADATA có shared auth/httpx là runtime dependencies, `openapi-spec-validator` chỉ thuộc extra `dev`. Target/wheelhouse/build output tạm đã xóa. |
| CI workflow YAML syntax parse (`yaml.BaseLoader`) | 0 | YAML parse được và có `on`/`jobs`; đây không phải kiểm định semantic hoặc GitHub Actions run. |
| `git diff --check` | 0 | Không có whitespace errors. |

Không chạy full repo suite, PostgreSQL migration, Docker build, live Core/Document integration, server hoặc Production. SERVER-01 vẫn BLOCKED. Private key trong tests chỉ được tạo trong temporary directory.

## 4. DOC03-AC01–11

| AC | Trạng thái | Bằng chứng / giới hạn |
|---|---|---|
| DOC03-AC01 — Reuse shared service-auth | LOCAL PASS | Import shared package; dependency metadata và isolated wheel/import check. Không có JWT implementation riêng. |
| DOC03-AC02 — Valid inbound Service JWT | LOCAL PASS (synthetic test key/config) | Shared verifier xác minh signed token, issuer/sub/kid/audience/scope/type/time; DOC04-D08 audience/caller/scope map được kiểm tra. Runtime trust keys chưa provision. |
| DOC03-AC03 — Invalid token/claims/caller bị từ chối | LOCAL PASS | Auth tests cho expired, issuer/audience/scope, unknown kid, token type, caller allowlist và missing configuration. |
| DOC03-AC04 — Không dùng User JWT/X-Service-Key thay thế | LOCAL PASS | HMAC JWT, `token_type=user`, và chỉ `X-Service-Key` đều bị từ chối; không có fallback. |
| DOC03-AC05 — Outbound Document identity + Core contract | LOCAL PASS (mock transport) | Token `sub=document`, `aud=core`, `scope=core:check_access`; request khớp CORE-T03. Runtime key chưa provision. |
| DOC03-AC06 — Chỉ ba Document actions | LOCAL PASS | Enum/registry cục bộ chỉ có DOCUMENT_READ/SHARE/MANAGE. Không sửa Core registry. |
| DOC03-AC07 — Allow/deny/dependency khác nhau | LOCAL PASS | `allowed=false` trả false; HTTP/dependency/malformed response ném lỗi fail closed. |
| DOC03-AC08 — Correlation/timeout/error safety | LOCAL PASS | Request dùng canonical `X-Correlation-ID`; `X-Request-ID` alias mang cùng UUID; timeout bắt buộc hữu hạn; lỗi không phản chiếu token. |
| DOC03-AC09 — Boundaries/no route exposure | LOCAL PASS | Runtime app chỉ có health routes; Core transport không import Core/ORM/DB. Không có gateway map/host port. |
| DOC03-AC10 — Dependency/config local verification | LOCAL PASS | Offline resolver, wheel metadata và isolated import đã chạy. |
| DOC03-AC11 — Cross-service/key/runtime | BLOCKED — SERVER-01 | Chưa có key provisioning/rotation, consumer rollout, Testing runtime hay Docker build evidence. |

## 5. Remaining blockers

- D08 audience/scope mapping đã accepted; cần provision runtime trust keys/key material trước khi internal routes được gắn dependency.
- Public User JWT chưa có contract validation account-active/session-revocation từ Identity; CORE-10 cần design/implementation review riêng và public business endpoints vẫn chưa expose.
- Private key provisioning, rotation/reload runbook và consumer rollout vẫn pending; không có credential thật trong repo.
- Correlation naming được chốt theo DOC04-D01-B; event payload fields ngoài phạm vi decision không đổi.
- SERVER-01 chặn real cross-service/runtime verification. Không đánh dấu DOC03-AC11 PASS.

## 6. Changed files and diff summary

- DOC-03-specific new source/tests: `services/document/src/document_service/auth.py`, `service_auth.py`, `core_authorization.py`, `tests/test_auth.py`, `tests/test_core_authorization.py`.
- Shared DOC-03/DOC-04 configuration/dependency/build wiring also changes `config.py`, `pyproject.toml`, `.env.example`, `.dockerignore`, `compose.yaml`, `services/document/Dockerfile` and Document CI.
- R1 delta được đối chiếu trực tiếp với `DOC-03-DOC-04-review-bundle.zip`; manifest, unified diff, diff summary và SHA-256 nằm trong `DOC-03-DOC-04-R1-review-delta.zip`. Số liệu là lần chạy cuối của targeted suite, không phải kết quả full suite.
- Bằng chứng full Document suite cũ (114 passed / 13 PostgreSQL integration tests skipped) có trước các chỉnh sửa R1 cuối và chỉ còn là lịch sử; không chạy lại trong closeout này. PostgreSQL runtime/migration vẫn chưa được xác minh.
