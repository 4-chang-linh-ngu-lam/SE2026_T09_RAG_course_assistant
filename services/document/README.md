# Document Service Foundation

Document là service độc lập, sở hữu database/schema và volume file riêng. Foundation hiện có health checks, model/migration, storage adapter, shared Service JWT dependency/client, DTO và planned OpenAPI artifact. Runtime vẫn chưa có public/internal business routes, upload/CRUD, grants, AI worker hoặc version activation.

## Ranh giới dữ liệu

- PostgreSQL instance có thể dùng chung, nhưng Document dùng database `lumi_document`, login role và `DOCUMENT_DATABASE_URL` riêng. Schema migration là `document`; không đọc Core DB và không có FK tới Core user/classroom IDs.
- Compose profile `document` khởi tạo database và role local trên PostgreSQL hiện có. Bootstrap từ chối host ngoài `db`, `localhost` hoặc loopback và không xóa database. Đây chỉ là tiện ích phát triển; môi trường triển khai phải được provision riêng, không dùng credential local trong `.env.example`.
- File volume `document-files` được mount tại `DOCUMENT_STORAGE_ROOT`, độc lập với Core `pgdata` và RAG index. Compose không map cổng Document ra host và không thêm gateway route.

## Chạy local

Từ repository root, sao chép `.env.example` thành `.env` nếu cần thay giá trị local, sau đó chạy:

```sh
docker compose --profile document up -d --build document
docker compose --profile document ps
```

Compose chạy lần lượt local DB bootstrap, migration và service. Health routes nội bộ: `/health/live` và `/health/ready`. Dừng service mà không xóa dữ liệu:

```sh
docker compose --profile document stop document
```

Không dùng `docker compose down -v` nếu cần giữ local database hoặc file volume.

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
- `DOCUMENT_SERVICE_JWT_IDENTITY` và inbound audience là `document`; caller `ai` chỉ nhận operation scopes `document:file:read`, `document:rag_scope:read` và `document:rag_scope:validate` theo D08. Shared RS256 trust map vẫn phải được vận hành provision; X-Service-Key và User JWT không thay Service JWT. Internal business routes chưa được gắn dependency.
- Core client chỉ gửi `POST /internal/v1/authorization/check`, audience `core`, scope `core:check_access`, với `DOCUMENT_READ`, `DOCUMENT_SHARE` hoặc `DOCUMENT_MANAGE`. `allowed=false` là business deny; non-200, timeout hoặc response sai schema đều là dependency/protocol error và fail closed. Không retry, cache quyết định hoặc gọi trong transaction. `DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS` phải được cấu hình trước khi gọi Core; không có timeout mặc định.
- Core client hiện mở/đóng một `AsyncClient` mỗi lần gọi, tránh global client thiếu lifecycle; connection pooling được deferred tới trước DOC-12/SYS-06.
- `X-Correlation-ID` và `error.correlation_id` là canonical theo D01; `X-Request-ID` chỉ là alias. Header canonical hợp lệ thắng khi hai ID mâu thuẫn; alias chỉ dùng khi canonical vắng; canonical hiện diện nhưng sai định dạng tạo UUID mới. Error handler chỉ chuyển tiếp `WWW-Authenticate`, `Allow` và `Retry-After` delta-seconds hợp lệ; header arbitrary không được forward. 405 giữ `Allow`; error fallback dùng Core-compatible `HTTP_ERROR` cho client errors và `INTERNAL_ERROR` cho server errors khi không có code registry cụ thể.
- Upload contract chốt PDF/PPTX/DOCX/TXT/Markdown và default 50 MB decimal = `50_000_000` bytes/file. Cấu hình `DOCUMENT_MAX_UPLOAD_SIZE_BYTES`; `validate_actual_upload_size` đếm bytes thực tế theo bounded reads rồi rewind stream, không dựa Content-Length và fail closed nếu stream không rewind được. Filename validator giữ Unicode, từ chối path/control/empty/unsupported extension và không rewrite tên; storage key luôn do backend sinh. Đây chỉ là validation helper: content signature/MIME, OOXML archive limits, malware/quarantine chưa làm và không có upload route.
- List DTO dùng cursor opaque, `limit` default 20/max 100. `Retry-After` dùng delta-seconds chỉ khi server biết delay; R1 không đặt retry schedule.
- `contracts/openapi.json` là planned contract artifact cho 16 public operations và ba nhóm internal operations, được kiểm tra bởi `openapi-spec-validator` trong test/dev. Runtime application hiện chỉ đăng ký health routes; OpenAPI artifact không được mount vào live app. Core cần triển khai/review CORE-10 live User-token/account/session validation trước khi public Document routes được expose. AI-facing scope DTO vẫn PROPOSED/PENDING CONFIRMATION.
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
