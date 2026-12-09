# Document Service — MVP Phase 1

Document là service độc lập, sở hữu database/schema và volume file riêng. Runtime có public API metadata/version/grant, Core User JWT introspection, internal file/RAG scope endpoints, local immutable storage và PostgreSQL ingestion worker. Mức hoàn thiện và security gates theo từng operation nằm trong [implementation report](../../docs/architect/document-design/16_DOCUMENT_MVP_IMPLEMENTATION_REPORT.md).

## Ranh giới dữ liệu

- PostgreSQL instance có thể dùng chung, nhưng Document dùng database `lumi_document`, login role và `DOCUMENT_DATABASE_URL` riêng. Schema migration là `document`; không đọc Core DB và không có FK tới Core user/classroom IDs.
- Compose profile `document` khởi tạo database và role local trên PostgreSQL hiện có. Bootstrap từ chối host ngoài `db`, `localhost` hoặc loopback và không xóa database. Đây chỉ là tiện ích phát triển; môi trường triển khai phải được provision riêng, không dùng credential local trong `.env.example`.
- File volume `document-files` được mount tại `DOCUMENT_STORAGE_ROOT`, độc lập với Core `pgdata` và RAG index. Compose không map cổng Document ra host và không thêm gateway route.

## Chạy local

Từ repository root, sao chép `.env.example` thành `.env` nếu cần thay giá trị local, sau đó chạy:

```sh
docker compose --profile document up -d --build document document-worker
docker compose --profile document ps
```

Compose chạy local DB bootstrap, migration, API và worker; API không publish port ra host. Health routes nội bộ: `/health/live` và `/health/ready`. Xem worker bằng `docker compose --profile document logs -f document-worker`. Dừng process mà không xóa database/file volume:

```sh
docker compose --profile document stop document document-worker
```

Không dùng `docker compose down -v` nếu cần giữ local database hoặc file volume.

Compose sample đặt `DOCUMENT_ENVIRONMENT=development` và `DOCUMENT_AI_MODE=mock`. Mock AI chỉ chạy trong Development/Testing; nó mô phỏng job acceptance/idempotency/status và không tự bật trong Production. Muốn dùng adapter HTTP cần đặt `DOCUMENT_AI_MODE=http`, `DOCUMENT_AI_API_URL`, `DOCUMENT_INTERNAL_URL` và provision shared Service JWT keys/trust map. API thật của AI chưa được xác nhận bởi team AI.

Chạy worker độc lập sau khi cài `packages/service-auth` và `services/document` trong môi trường Python 3.12:

```sh
python -m document_service.worker_main
```

Worker dùng cùng `DOCUMENT_DATABASE_URL`, `DOCUMENT_STORAGE_ROOT`, `DOCUMENT_AI_MODE` và Service JWT settings. Mock mode chỉ mô phỏng AI; restart/fault, PostgreSQL lease/locking và real AI compatibility cần môi trường Testing/AI tương ứng.

Public route inventory: `POST/GET /api/v1/documents`, `GET/PATCH/DELETE /api/v1/documents/{id}`, version upload/list/read/download, grants create/list/revoke, `GET /api/v1/classrooms/{cid}/documents` và ingestion-job list/retry/read. Các route cần User JWT gọi Core `POST /internal/v1/auth/introspect`; class operations gọi Core `POST /internal/v1/authorization/check`. Không có gateway/proxy route hoặc frontend live adapter trong Phase 1.

Uploads giới hạn kích thước toàn multipart body bằng cách đếm chunk thực (không tin `Content-Length`), sau đó kiểm byte file, signature/EOF PDF, UTF-8 text, Unicode filename và OOXML entry/path/expansion bounds; không extract archive. `ClamAVScanner` gửi bytes qua TCP `INSTREAM` theo chunk có giới hạn; adapter có connect/read timeout, giới hạn đúng theo `DOCUMENT_MAX_UPLOAD_SIZE_BYTES`, và fail-closed khi không kết nối, database chữ ký chưa nạp, timeout, response lỗi hoặc phát hiện EICAR/malware. Scan hoàn tất trước `begin_upload`, file persistence và ingestion job; rejected/unscannable upload không tạo active version/job. Endpoint readiness cũng yêu cầu ClamAV trả lời PING và VERSION có signature database. Root Compose có service `clamav` nội bộ, không publish port, volume chữ ký bền vững và 4 GiB memory cap. Runtime scanner chưa được chạy trong lượt offline này; `clamav/clamav` không được dùng làm bằng chứng cho upload acceptance cho tới khi Testing EICAR smoke chạy trên container thật.

Xóa chỉ ghi trạng thái `DELETING` và revoke grants đồng transaction; service không hard-delete file/index. Retention, physical cleanup, backup erasure và cross-service deletion completion còn chờ DOC-OD-09. Notes/bookmarks chưa có route/schema trong DOC-T03; không được giả lập.

## Storage contract

- `storage_key` là khóa POSIX tương đối do backend tạo; không phải tên file upload. Adapter từ chối absolute/drive/UNC paths, `.`/`..`, backslash, tên Windows dành riêng và symlink.
- `write(key, source)` đọc stream đầu vào theo chunk tới EOF, không đóng stream của caller, trả byte count và SHA-256 khi hoàn tất. Temporary file nằm cùng thư mục/filesystem với object, được tạo exclusive bằng `O_EXCL`; operation chỉ cleanup file sau khi đã tạo nó thành công, nên temp-name collision không xóa/sửa file có sẵn. File được flush + `fsync`, rồi hard-link nguyên tử không ghi đè object đã có. Duplicate final key trả `ObjectAlreadyExists`, kể cả khi nội dung trùng; caller có thể so metadata để reconcile retry.
- `open_read` trả stream do caller sở hữu và caller phải đóng. `metadata` stream lại object để tính size/checksum; `exists` trả false khi thiếu. `open_read`/`metadata` ném `ObjectNotFound` khi thiếu. `delete` trả true khi xóa và false nếu đã thiếu, nên gọi lặp an toàn.
- Lỗi path/key, xung đột immutable key, truy cập không an toàn và lỗi lưu trữ có các exception type riêng; message không chứa đường dẫn tuyệt đối. Adapter không xác thực MIME, malware, quyền nghiệp vụ hay upload policy.
- Khi write thành công, file data đã được `fsync` trước atomic finalization. Adapter không `fsync` directory và không cam kết object name sống qua power loss; điều đó phụ thuộc filesystem/runtime. Nếu final object đã được link nhưng cleanup temporary file lỗi, `write` vẫn trả `StorageMetadata` thành công, phát warning không kèm path và giữ final object; stale temp được liệt kê để reconciliation. Retry cùng key sẽ báo `ObjectAlreadyExists`.
- `list_stale_temporary_objects` chỉ nhận diện và trả khóa tương đối + thời điểm sửa. Nó không xóa object; reconciliation phải được phối hợp với database/application layer theo DOC-OD-09.
- Symlink checks chặn symlink escape đã tồn tại và final-file symlink bằng no-follow open khi OS hỗ trợ. Threat model dựa trên volume riêng chỉ ghi bởi Document UID; adapter chưa chống một tiến trình cùng UID chủ động thay parent directory giữa các syscall.

## Authentication và API contract foundation

- Document dùng `lumi_service_auth` từ `packages/service-auth`; không có JWT protocol, issuer, key store hay verifier riêng. Cài từ repository root theo thứ tự: `python -m pip install ./packages/service-auth`, sau đó `python -m pip install -e "./services/document[dev]"`. CI cài cùng local path trước package Document. Compose dùng repository root làm build context để wheelhouse có cả hai package; runtime image cài wheel offline.
- `DOCUMENT_SERVICE_JWT_IDENTITY` và inbound audience là `document`; caller `ai` nhận operation scopes `document:file:read`, `document:rag_scope:read`, `document:rag_scope:validate` và recovery scopes `document:index:rebuild`/`document:index:rebuild:status`. Recovery request chỉ cấp một ingestion job mới cho exact active version nếu active grant và expected `index_ref` còn khớp; file vẫn chỉ đọc qua current job-scoped route. Recovery scopes là integration proposal cần owner/runtime acceptance. Shared RS256 trust map vẫn phải được provision; X-Service-Key và User JWT không thay Service JWT.
- Public User JWT không được xác minh bằng Core secret tại Document; `CoreIdentityClient` gửi token qua body tới `POST /internal/v1/auth/introspect` bằng Service JWT `aud=core`, scope `core:auth:introspect`. Core trả current roles/account/session family; kết quả `active=false` là 401 ở Document, dependency/key lỗi là 503. Không retry/cache/log token. Token legacy thiếu `session_family_id` phải đăng nhập lại trước khi dùng Document.
- Core class client chỉ gửi `POST /internal/v1/authorization/check`, audience `core`, scope `core:check_access`, với `DOCUMENT_READ`, `DOCUMENT_SHARE` hoặc `DOCUMENT_MANAGE`. `allowed=false` là business deny; non-200, timeout hoặc response sai schema đều là dependency/protocol error và fail closed. Không retry/cache quyết định hoặc gọi trong transaction. `DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS` phải được cấu hình trước khi gọi Core; không có timeout mặc định.
- Core Identity và authorization clients dùng một `AsyncClient` được đóng trong FastAPI lifespan; timeout hữu hạn, redirect/env proxy tắt, không retry/cache. Mock transport tests xác minh fail-closed behavior.
- `X-Correlation-ID` và `error.correlation_id` là canonical theo D01; `X-Request-ID` chỉ là alias. Header canonical hợp lệ thắng khi hai ID mâu thuẫn; alias chỉ dùng khi canonical vắng; canonical hiện diện nhưng sai định dạng tạo UUID mới. Error handler chỉ chuyển tiếp `WWW-Authenticate`, `Allow` và `Retry-After` delta-seconds hợp lệ; header arbitrary không được forward. 405 giữ `Allow`; error fallback dùng Core-compatible `HTTP_ERROR` cho client errors và `INTERNAL_ERROR` cho server errors khi không có code registry cụ thể.
- Upload contract chốt PDF/PPTX/DOCX/TXT/Markdown và default 50 MB decimal = `50_000_000` bytes/file. Cấu hình `DOCUMENT_MAX_UPLOAD_SIZE_BYTES`; bounded preflight kiểm bytes thực, UTF-8/PDF signatures/EOF và OOXML package limits. Filename giữ Unicode, từ chối path/control/empty/unsupported extension; storage key backend sinh. ClamAV bắt buộc qua `DOCUMENT_MALWARE_SCANNER_HOST/PORT`, connect/read timeout cấu hình riêng; mismatch quota upload/`StreamMaxLength`, scanner thiếu hoặc signature chưa sẵn sàng đều fail closed. `python -m document_service.clamav_smoke` chạy clean PDF và standard EICAR bytes trên scanner đã cấu hình; chỉ chạy trong Testing Compose.
- OCR cho PDF chỉ chứa hình ảnh được tắt trong V1 cho tới khi canonical quality gate được nghiệm thu. PDF có thể chọn văn bản vẫn dùng native extraction; PDF scan phải bị từ chối hoặc báo không hỗ trợ, không được promote thành nguồn đã index.
- List DTO dùng cursor opaque, `limit` default 20/max 100. `Retry-After` dùng delta-seconds chỉ khi server biết delay; R1 không đặt retry schedule.
- `contracts/openapi.json` ghi 17 public operations và năm internal operation, có `x-runtime-status` theo từng operation; nó không được mount làm public `/openapi.json`. Structural OpenAPI 3.1 validation chạy như test/dev dependency. Preview PDF lớp học yêu cầu đúng Core `DOCUMENT_READ`, active grant và active RAG version; các format khác chưa có structured preview contract. AI-facing ingestion/reindex DTO còn pending cross-team confirmation.
- Key provisioning/rotation và consumer rollout chưa triển khai. Không đặt private key thật trong `.env.example`, Git hoặc image; chỉ cấu hình đường dẫn tới key đã được vận hành provision.

## Python checks

Tạo/cập nhật môi trường Python 3.12 đã được quản lý cho workspace. Cài từ repository root:

```sh
python -m pip install ./packages/service-auth
python -m pip install -e "./services/document[dev]"
```

Sau đó chạy từ `services/document`:

```sh
ruff check src tests migrations
ruff format --check src tests migrations
python -m pytest tests -q -W error -p no:cacheprovider
```

Đặt `DOCUMENT_DATABASE_URL` trước khi chạy Alembic. Sinh SQL offline không kết nối DB; nâng cấp trực tiếp chỉ dùng một PostgreSQL Document local/test riêng.

```powershell
$env:DOCUMENT_DATABASE_URL = "<PostgreSQL URL riêng của Document>"
python -m alembic upgrade head --sql
```

PostgreSQL integration tests chỉ chạy với một database riêng có tên bắt đầu `test_document_`, role `lumi_document_test_<suffix>` và database comment marker `lumi-document-test-disposable:v1`. Bootstrap và destructive-test URLs từ chối toàn bộ query parameters; runtime database URL contract vẫn giữ nguyên. Tests xác minh current database/user, owner, ACL, marker và role attributes trên chính connection trước khi tạo/xóa schema `document`; teardown lặp lại guard ngay trước DROP. URL có driver khác, query, sai prefix/role/host, user superuser/elevated, thiếu disposable marker hoặc thiếu opt-in đều fail closed trước DROP.

Khi có `DOCUMENT_TEST_DATABASE_URL`, bắt buộc đặt `DOCUMENT_ALLOW_DESTRUCTIVE_TESTS=true`, `DOCUMENT_TEST_DATABASE_DISPOSABLE=true` và `DOCUMENT_TEST_ALLOWED_HOSTS` là allowlist chính xác cho disposable PostgreSQL hosts. Cũng phải cung cấp `CORE_TEST_DATABASE_URL` tới một test DB riêng có marker `lumi-core-test-disposable:v1`, cùng `UNRELATED_TEST_DATABASE_URL` cho role thường không có quyền CONNECT vào Document DB. CI workflow tạo các identity/database synthetic theo từng run và chỉ allow `localhost`. Không dùng SQLite hoặc database vận hành.

Fixture xác minh identity/owner, comment marker `lumi-document-test-disposable:v1`, role non-superuser/no memberships, ACL không cấp cho PUBLIC, database name prefix và các URL riêng trước mỗi DROP; teardown lặp lại cùng guard. Nếu chưa set URL, module PostgreSQL được skip; nếu URL có nhưng thiếu opt-in hoặc một identity/marker thì test fail closed thay vì skip. `bootstrap_database` không thể kết nối remote host, yêu cầu local provisioning opt-in, không ALTER owner hay reset password; role/dB hiện hữu sai state bị từ chối. CI gọi bootstrap hai lần để kiểm idempotency.

Chỉ database mới được tạo trong đúng lần gọi bootstrap hiện tại mới nhận marker disposable. Database đã tồn tại phải mang marker chính xác; thiếu hoặc sai marker sẽ fail closed dù database rỗng. Nếu provisioning bị ngắt sau khi tạo database nhưng trước marker, cần administrator reconciliation; bootstrap không tự gắn marker khi chạy lại và không drop database để rollback.

```powershell
$env:DOCUMENT_DATABASE_URL = "<Document PostgreSQL test URL>"
$env:DOCUMENT_TEST_DATABASE_URL = $env:DOCUMENT_DATABASE_URL
$env:DOCUMENT_ALLOW_DESTRUCTIVE_TESTS = "true"
$env:DOCUMENT_TEST_DATABASE_DISPOSABLE = "true"
$env:DOCUMENT_TEST_ALLOWED_HOSTS = "<verified disposable PostgreSQL host>"
$env:CORE_TEST_DATABASE_URL = "<separate Core test PostgreSQL URL>"
$env:UNRELATED_TEST_DATABASE_URL = "<unrelated non-superuser URL to the Document test DB>"
python -m pytest tests/integration -q -W error -p no:cacheprovider
```

`DOC-OD-09` vẫn mở: foundation không có deletion job, orphan cleanup, retention policy hoặc hard-delete worker. Adapter chỉ dọn file tạm thuộc lần ghi đang chạy; stale temp chỉ được liệt kê để reconciliation sau này.
