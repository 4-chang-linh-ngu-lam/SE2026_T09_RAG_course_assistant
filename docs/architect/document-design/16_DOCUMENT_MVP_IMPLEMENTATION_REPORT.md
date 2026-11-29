# Document Service MVP — Phase 1 Implementation Report

**Ngày cập nhật:** 29/11/2026

**Branch:** `codex/rag-technical-discovery`

**Baseline Phase 1:** `3d7cf95a24d6b98774932620a163fb56f7c72bfc`
**Trạng thái:** local implementation và targeted tests hoàn tất; server, scanner, key provisioning và real AI integration chưa nghiệm thu.

## 1. Tổng quan

Phase 1 triển khai Core user-token introspection và các API Document theo DOC-T03/DOC04-D01–D09, dùng lại database/schema/storage và shared `lumi_service_auth`. Runtime không thêm Gateway hay frontend adapter. Các route có thể hoạt động khi database/Core được provision; thao tác upload vẫn bị khóa an toàn nếu chưa có malware scanner.

Giới hạn vận hành hiện tại:

- Upload endpoint chủ động trả `503` khi chưa có scanner. Không lưu file chưa được scanner cho phép.
- AI service hiện chưa có HTTP API tương thích trong repository. Document có adapter theo proposed contract và Mock AI chỉ dùng khi cấu hình rõ môi trường Development/Testing.
- Delete chỉ đặt `DELETING` và thu hồi grants trong một transaction; không hard-delete source/index.
- Không có migration mới; PostgreSQL constraints/locking vẫn cần kiểm thử trên Testing server.

## 2. CORE-10 contract — User token introspection

Core endpoint nội bộ:

`POST /internal/v1/auth/introspect`

| Thuộc tính | Contract |
|---|---|
| Service authentication | Shared Service JWT, `aud=core`, scope `core:auth:introspect` |
| Caller allowlist | `document`, `learning`, `ai`, `notification`; caller khác hoặc thiếu scope bị 403 |
| Request | `{"access_token":"<User access JWT>"}` trong JSON body; token được giữ dưới `SecretStr`, không log |
| Credential không hợp lệ | HTTP 200 `{"active":false}` với token sai/hết hạn, account không ACTIVE, session version cũ, thiếu session binding hoặc family đã revoke |
| Credential hợp lệ | `{"active":true,"sub":"<UUID>","roles":[...],"school_id":"<UUID|null>"}`; role và school đọc từ Identity DB hiện tại |
| Dependency | Service JWT thiếu/sai: 401; caller/scope không được phép: 403; Identity DB/config unavailable: 503 |
| Revocation | Token mới mang `session_family_id`; Identity xác nhận family còn refresh session chưa revoke và chưa hết hạn, cùng `session_version`. `logout` revoke family; `logout-all`/status/recovery dùng session version và revoke sessions. Token legacy thiếu family claim fail-closed ở consumer cho tới khi người dùng đăng nhập lại. |
| Boundary | Không phân phối Core User JWT signing secret; không truy cập Core DB từ Document; không thêm public Gateway route; không cache kết quả. |

Public Core authentication dùng verifier/Identity lookup hiện hành. `session_family_id` là claim bổ sung cho token mới; không thay đổi response shape/login flow của trình duyệt. Consumer yêu cầu live session phải từ chối access token cũ thiếu claim và người dùng cần đăng nhập lại sau khi Core được cập nhật.

## 3. API inventory và runtime state

### Public operations — DOC-T03

| Operation | Runtime status | Quyền chính |
|---|---|---|
| `POST /api/v1/documents` | IMPLEMENTED-GATED: cần scanner | Lecturer ACTIVE; owner lấy từ Core principal |
| `GET /api/v1/documents` | IMPLEMENTED | Thư viện owner-scoped |
| `GET /api/v1/documents/{id}` | IMPLEMENTED | Owner hoặc current Core class action + active Document grant |
| `PATCH /api/v1/documents/{id}` | IMPLEMENTED | Owner; chỉ cập nhật title |
| `DELETE /api/v1/documents/{id}` | IMPLEMENTED-LIMITED | Owner; `202`, chuyển `DELETING` và revoke grants; không xóa vật lý |
| `POST /api/v1/documents/{id}/versions` | IMPLEMENTED-GATED: cần scanner | Owner; version mới, không ghi đè |
| `GET /api/v1/documents/{id}/versions` | IMPLEMENTED | Owner hoặc reader được cấp quyền; reader chỉ thấy version active |
| `GET /api/v1/documents/{id}/versions/{vid}` | IMPLEMENTED | Owner hoặc reader được cấp quyền |
| `GET /api/v1/documents/{id}/versions/{vid}/download` | IMPLEMENTED | Owner hoặc current grant + Core `DOCUMENT_READ`; file stream, size/type/SHA-256, no-store, không lộ storage key |
| `POST /api/v1/documents/{id}/grants` | IMPLEMENTED | Source owner + Core `DOCUMENT_SHARE`; một `classroom_id`; replay active grant trả 200 |
| `GET /api/v1/documents/{id}/grants` | IMPLEMENTED | Owner xem grant history; Lecturer chỉ thấy grant của lớp mà Core hiện cho `DOCUMENT_SHARE` |
| `DELETE /api/v1/documents/{id}/grants/{gid}` | IMPLEMENTED | Lecturer hiện được Core `DOCUMENT_SHARE`; revoke idempotent, có hiệu lực ở lần kiểm tra quyền kế tiếp |
| `GET /api/v1/classrooms/{cid}/documents` | IMPLEMENTED | Core `DOCUMENT_READ` phải cho phép trước khi đọc grants Document |
| `GET /api/v1/documents/{id}/versions/{vid}/jobs` | IMPLEMENTED | Owner |
| `POST /api/v1/documents/{id}/versions/{vid}/jobs` | IMPLEMENTED | Owner; chỉ job `FAILED` cuối cùng; hỗ trợ `Idempotency-Key` |
| `GET /api/v1/documents/{id}/versions/{vid}/jobs/{jid}` | IMPLEMENTED | Owner |

Cursor pagination dùng ordering `(created_at DESC, id DESC)`, opaque base64url cursor gắn với owner/class/document/version scope, page mặc định 20/tối đa 100. Cursor không phải credential.

### Internal operations — DOC-T04

| Operation | Caller/scope | Runtime behavior |
|---|---|---|
| `GET /internal/v1/versions/{version_id}/file` | `ai`, `aud=document`, `document:file:read` | Chỉ stream version STORED của document ACTIVE khi `X-Ingestion-Job-ID` trỏ tới đúng job/version đang PROCESSING; trả length/type/SHA-256. |
| `GET /internal/v1/classrooms/{classroom_id}/rag-scope` | `ai`, `aud=document`, `document:rag_scope:read` | Chỉ trả document ACTIVE, grant chưa revoke, `active_rag_version_id` STORED và latest successful job có index ref. |
| `POST /internal/v1/rag-scope/validate` | `ai`, `aud=document`, `document:rag_scope:validate` | Kiểm tra lại grant, lifecycle, exact active version và index ref cho từng reference. |

AI vẫn chịu trách nhiệm xác minh user/class permission trước retrieval và trước trả lời. Ba route này không xác minh user identity thay cho AI.

## 4. Data integrity, upload và storage

- Reuse bốn bảng hiện có: `documents`, `document_versions`, `document_grants`, `ingestion_jobs`; không sửa schema/migration trong Phase 1.
- Version number cấp dưới document row lock. Version bắt đầu `UPLOADING`; backend tạo immutable key; `LocalFileStorage` atomically publish file, no-overwrite, tính SHA-256; DB transaction sau đó ghi STORED metadata và tạo job PENDING.
- File publish diễn ra trong transaction ngắn có row lock nhưng không có HTTP call trong transaction. Nếu DB commit outcome không rõ sau khi file đã publish, file/key được giữ để recovery; không tự xóa. Worker chỉ reconcile object tồn tại sau grace period và scanner pass; file vắng mặt chuyển FAILED dưới row lock; file nghi ngờ không bị purge.
- Upload chấp nhận PDF/PPTX/DOCX/TXT/Markdown; giới hạn file mặc định 50,000,000 byte. ASGI middleware đếm toàn multipart request theo chunk, cộng overhead cấu hình 1 MiB; không tin `Content-Length`.
- PDF kiểm signature và EOF marker; text phải là UTF-8, không NUL/control; OOXML kiểm số entry, path/duplicate/symlink/encryption, uncompressed total, entry size, compression ratio và main document manifest. Mặc định lần lượt: 2,000 entries, 250,000,000 byte tổng expanded, 64,000,000 byte/entry, ratio 200; các giới hạn cấu hình được.
- Malware scanner là interface bắt buộc nhưng chưa có provider/implementation cấu hình trong runtime. Vì vậy file upload trả 503 mặc định; fixture scanner chỉ dùng trong unit test, không phải malware scanning.
- Original Unicode filename giữ làm metadata, storage key độc lập; download dùng ASCII fallback và UTF-8 `filename*`.

## 5. AI adapter, worker và deletion

AI adapter là Document-owned REST client theo proposed contract (chưa được team AI xác nhận):

- `POST /internal/v1/ingestion-jobs` với Service JWT `aud=ai`, scope `ai:ingestion:submit`, Idempotency-Key, correlation ID, local job/document/version IDs và file URL/`X-Ingestion-Job-ID` để AI lấy đúng file.
- `GET /internal/v1/ingestion-jobs/{remote_job_id}?local_job_id=...` với scope `ai:ingestion:status`.
- Success chỉ được chấp nhận nếu remote identity khớp local job/document/version, `index_ready=true` và có index ref hợp lệ. Adapter không retry/cache; worker sở hữu retry.
- `MockAIClient` hỗ trợ replay cùng key, conflicting payload, lost submit response, processing/success/failure, malformed/wrong identity và timeout/429/503 qua deterministic behavior queue. Mock chỉ được chọn rõ ràng ở Development/Testing; Production từ chối `ai_mode=mock`.
- Worker claim PostgreSQL `FOR UPDATE SKIP LOCKED`, lease token/expiry, fencing khi ghi kết quả, stable idempotency key, AI HTTP ngoài transaction, restart resume, bounded concurrency, exponential equal jitter, adaptive poll, Retry-After delta-seconds và circuit breaker. Timeout/unknown submit outcome giữ job non-terminal và retry cùng key; chỉ AI terminal FAILED/confirmed request rejection mới thành FAILED.
- Activation yêu cầu exact identity/readiness, lease token còn hợp lệ, file STORED và document ACTIVE. Version active cũ giữ nguyên khi version mới đang xử lý/thất bại; stale/DELETING result không thể kích hoạt lại document.
- Delete `202` chỉ xác nhận trạng thái DELETING bền vững và grant revoke; AI index deletion, physical source purge, retention, backup erasure và completion semantics tiếp tục OPEN theo DOC-OD-09. Không trả `DELETED`/cleanup completed.

## 6. Security boundaries và decision log

- User JWT được Core verify; Document không tin `user_id`, `owner_id`, school hay roles từ browser. Roles hiện hành tới từ Core principal.
- Document sở hữu owner/grant/version; Core chỉ trả class-side boolean cho `DOCUMENT_READ/SHARE/MANAGE`. Core timeout/malformed response fail-closed; không positive-cache.
- Service JWT dùng chung `packages/service-auth`, không có issuer/key store riêng. Key file, trust map, rotation/reload procedure và cross-service rollout chưa được provision.
- Service errors không trả stack/database/filesystem/path/token. Download/error responses dùng no-store, correlation ID; redirects và environment proxies tắt trên HTTP clients.
- Business Rules, FRS và RAG algorithms không sửa. Không thêm Learning/Notification routes, Core business permissions, AI Python imports, Gateway endpoints, notes/bookmarks API hoặc hard deletion.
- Notes/bookmarks trong FRS-D05 chưa có DOC-T03 endpoints/Document-owned schema đã được chấp thuận; để ngoài API inventory cho đến khi có contract.

## 7. Acceptance status

| Task / AC mapping | Trạng thái | Giới hạn chính |
|---|---|---|
| CORE-10 | LOCAL PASS cho logic/unit; runtime BLOCKED | Unit valid/expired/malformed/revoked/suspended/wrong caller/scope/DB failure; keys, Testing Core DB và rollout chưa verified. |
| DOC-03 | AC01–10 local pass; AC11 BLOCKED | Shared Service JWT, user introspection/Core client, action adapter, mocked transport; no runtime keys/live Core. |
| DOC-04 | AC01/02/04/05/06/07/08/10 local; AC03/09 PARTIAL; AC11 BLOCKED | Planned OpenAPI + runtime statuses validated; AI-facing DTO/Web decoder integration còn pending. |
| DOC-05 (AC01–07,16–18) | PARTIAL local | Routes/data transaction logic implemented; upload gated, DB schema/transaction/concurrent version behavior chưa chạy trên PostgreSQL. |
| DOC-06 (AC23–27,29–33,47) | PARTIAL local | Core/action/grant routes fail-closed; revocation/concurrency/cross-school chưa chạy live DB/Core. |
| DOC-07 (AC28–34,43–47) | PARTIAL local | File/scope/validation handlers và unit tests; no real AI caller/stream integration. |
| DOC-08 (AC08–10,14–15,37–38) | PARTIAL local | HTTP adapter + deterministic mock; real AI endpoint/contract/idempotency retention pending. |
| DOC-09 (AC08–15,35–36,40–42) | PARTIAL local | Worker logic uses durable job table/lease/fencing; PostgreSQL SKIP LOCKED/restart/duplicate behavior NOT VERIFIED. |
| DOC-10 (AC09–15,29–30,35–42) | PARTIAL local | Backoff/jitter, adaptive polling, Retry-After, bounded workers/circuit unit checks; no live fault testing. |
| DOC-11 (AC16–22,48) | PARTIAL local | Version activation and safe DELETING/revoke; retention/index/source cleanup deliberately not implemented. |

Không đánh dấu toàn bộ 48 DOC-T06 Acceptance Criteria là PASS/VERIFIED.

## 8. Test evidence

Các lệnh chạy trong Python 3.12.14 của `services/core/.venv`; OpenAPI validator chỉ cài vào temporary target ngoài repository.

| Command | Exit | Kết quả |
|---|---:|---|
| Core `pytest tests/identity/test_internal_auth.py tests/security/test_service_jwt.py -q -W error -p no:cacheprovider` | 0 | 84 passed. |
| Core `pytest tests/identity tests/security/test_service_jwt.py -q -rs -W error -p no:cacheprovider` | 0 | 147 passed, 55 skipped; toàn bộ skip yêu cầu `TEST_DATABASE_URL` trỏ disposable PostgreSQL. |
| Document targeted unit/contract/storage/route/worker suite (13 files; lệnh chi tiết trong review-bundle evidence) | 0 | 157 passed trong 5.71s, gồm OpenAPI 3.1 structural validation. Không có PostgreSQL test trong selection này. |
| Ruff check + format check cho Core files thay đổi | 0 | All checks passed; files formatted. |
| Ruff check + format check cho `services/document/src/document_service` và `tests` | 0 | All checks passed; files formatted. |
| `docker compose --profile document config --quiet` | 0 | Compose API/worker config hợp lệ; không build/chạy container. |
| GitHub Actions YAML `yaml.BaseLoader` parse | 0 | YAML syntax hợp lệ, `on`/`jobs` tồn tại; workflow không chạy. |
| `pip install --dry-run --no-index --no-build-isolation -e .` trong `services/document` | 0 | Runtime dependencies resolve, gồm `python-multipart>=0.0.34,<1`. |
| Wheel build + METADATA + external consumer import | 0 | Shared auth và Document wheels build/import độc lập; multipart là runtime dependency; OpenAPI validator chỉ thuộc extra `dev`. |
| `git diff --check` | 0 | Không whitespace error; chỉ có Git line-ending normalization warnings. |

Không chạy Document PostgreSQL integration/migrations, Docker build, real AI/Core cross-service, Testing server restart/fault test hoặc Production.

## 9. Chạy và cấu hình

Local Compose sample:

```sh
docker compose --profile document up -d --build document document-worker
docker compose --profile document ps
docker compose --profile document logs -f document-worker
```

Compose local dùng `DOCUMENT_ENVIRONMENT=development`, `DOCUMENT_AI_MODE=mock`; worker entrypoint standalone là `python -m document_service.worker_main`. Scanner không được cấu hình trong Compose hiện tại, vì vậy upload tiếp tục 503. Health: `/health/live`, `/health/ready`. Cổng DB/Document không publish ra host.

Real AI cần `DOCUMENT_AI_MODE=http`, `DOCUMENT_AI_API_URL`, `DOCUMENT_INTERNAL_URL`, AI endpoint/scope contract được xác nhận và Service JWT signing/trust keys được provision ngoài `.env`/Git. Protected Document requests cần Core Service JWT trust entries; upload cần malware scanner đã duyệt. Không chạy được real integration chỉ bằng Mock AI.

## 10. Blockers và việc tiếp theo

1. SERVER-01: Testing server chưa có endpoint + SSH host fingerprint hiện hành được xác minh; không bypass host-key verification hoặc truy cập Production. Do đó PostgreSQL migration, lease concurrency, Docker/restart/fault tests BLOCKED.
2. Runtime Service JWT key/trust provisioning, rotation/reload và consumer rollout chưa xong.
3. AI Service chưa có HTTP endpoint xác nhận; AI submit/status/scope compatibility và real indexing readiness cần AI team xác nhận.
4. Malware scanning/quarantine provider/policy chưa có; giữ upload 503 gate trước khi nhận file từ người dùng.
5. DOC-OD-09: durable deletion completion/index cleanup/retention/backup erasure vẫn OPEN; `DELETING` không đồng nghĩa `DELETED`.
6. Frontend Document decoder/adapter, Gateway route và end-to-end nghiệp vụ không thuộc Phase 1.
7. Notes/bookmarks FRS-D05 chưa có accepted persistence/API design.

Phase 1 không triển khai Learning hoặc Notification Service, không mở PR, không merge `main`, không deploy Production.
