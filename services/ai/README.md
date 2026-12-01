# Lumi AI · Giai đoạn 1

Service FastAPI cho Tutor, bản nháp câu hỏi AI, index dẫn xuất và tổng hợp chủ đề. OpenAPI dùng cổng container `8001`; standalone `services/ai/compose.yaml` bind cổng host vào `127.0.0.1:8001`. Root integrated Compose giữ AI trên internal network và Web BFF gọi qua `AI_API_URL`; Gateway không route thẳng tới AI. Xem [API_CONTRACT.md](API_CONTRACT.md), [Architecture Design](../../docs/architect/microservices-v1/ai/DESIGN.md), [Architecture API Contract](../../docs/architect/microservices-v1/ai/API_CONTRACT.md), [Folder Structure](../../docs/architect/microservices-v1/ai/FOLDER_STRUCTURE.md). Core, Document và Learning được kết nối qua HTTP adapter.

## Chạy trong workspace

`services/rag` cung cấp scheduler, pipeline, các task và trình đọc corpus. Giữ engine này cạnh `services/ai` trong cùng checkout hoặc build context. Docker chỉ lấy mã Python cần thiết của engine, không lấy môi trường ảo, dữ liệu mẫu hay model.

Cấu hình `AI_DATABASE_URL` trỏ tới PostgreSQL dùng tài khoản riêng của AI. Tài khoản chạy migration cần sở hữu schema `ai` đã được cấp trước hoặc có quyền tạo schema. Tài khoản runtime cần quyền sử dụng schema và các bảng AI, bao gồm quyền đọc `ai.alembic_version`. Có thể cấp riêng URL cho hai tiến trình khi vận hành.

```powershell
cd services/ai
python -m pip install -e "../../packages/service-auth"
python -m pip install -e ".[dev,rag]"
$env:PYTHONPATH = ((Resolve-Path ..).Path + ";" + (Resolve-Path ..\rag).Path)
python -m alembic upgrade head
python -m app
```

`python -m app` chạy một Uvicorn worker, tắt access log và lọc log theo danh sách sự kiện cố định. Khi khởi động với PostgreSQL, dịch vụ phục hồi các tin nhắn `STREAMING`, Document ingestion jobs và Learning AI jobs bị lease quá hạn. Worker nền `python -m app.background_worker` (hoặc `--once`) nhận ingestion jobs đã lưu, lấy tệp bằng Service JWT/job ID, kiểm checksum, chạy IDP/chunk v10 và chỉ trả `SUCCEEDED` sau khi corpus tương thích được publish nguyên tử cùng job. Worker cũng xử lý durable Learning question-generation/grading jobs; quiz drafts và grade suggestions vẫn thuộc Learning review, AI không export/công bố chúng. API và worker cần dùng cùng volume tại `AI_INDEX_ROOT`. Mỗi tiến trình có một scheduler và pipeline.

Schema hiện tại dùng migration `0006_index_recovery_jobs`. Chạy `alembic upgrade head` trước khi khởi động API và worker. Worker phục hồi Document ingestion, Learning AI jobs và durable corpus recovery; corpus recovery yêu cầu Document reindex exact active version qua job-scoped file worker hiện có, không gọi canonical endpoint. Recovery API/scopes là integration proposal cần owner và PostgreSQL acceptance. Quiz generation dùng cùng engine nội bộ do Learning job worker gọi; public AI Quiz/export routes cũ không được đăng ký để không bypass Learning approval và grade ownership.

## Chạy container

Từ thư mục gốc, sao chép `services/ai/.env.example` thành `services/ai/.env` rồi điền URL DB mà container truy cập được. Ví dụ trên Docker Desktop, DB chạy trên máy host có thể dùng tên host `host.docker.internal`. Khởi động bằng lệnh sau.

```powershell
docker compose -f services/ai/compose.yaml up --build
```

Compose chạy migration trước tiến trình HTTP (`ai`) và worker nền (`ai-worker`). Các container chạy với UID `10002`, root filesystem chỉ đọc và tmpfs tại `/tmp`. Với `LLAMA_MODE=local`, llama.cpp phải chạy trong cùng network namespace với AI. Gắn model và executable ở chế độ chỉ đọc cho bước xác minh artifact. Job xây index cần một volume riêng, có quyền ghi và nằm ngoài root filesystem.

## Cấu hình

| Nhóm | Biến môi trường |
|---|---|
| PostgreSQL | `AI_DATABASE_URL` dạng `postgresql+psycopg://...`, `AI_DATABASE_POOL_SIZE`, `AI_DATABASE_MAX_OVERFLOW`, `AI_DATABASE_POOL_TIMEOUT_SECONDS`, `AI_DATABASE_CONNECT_TIMEOUT_SECONDS` |
| HTTP | `AI_CORS_ORIGINS` là mảng JSON các origin cụ thể. `AI_DEPENDENCY_TIMEOUT_SECONDS` đặt timeout client. |
| Service JWT | Dùng chung `packages/service-auth`: RS256. `SERVICE_JWT_IDENTITY=ai`, `SERVICE_JWT_ISSUER`, `SERVICE_JWT_KEY_ID`, `SERVICE_JWT_PRIVATE_KEY_FILE`, `SERVICE_JWT_TRUSTED_KEYS_JSON`, `SERVICE_JWT_EXPECTED_AUDIENCE=ai`, `SERVICE_JWT_ISSUED_AUDIENCES`, `SERVICE_JWT_ISSUED_SCOPES`, TTL và clock skew. Cần trust keys của Core, Document và Learning; khi thiếu hoặc sai, route fail closed. AI không cần Core HS256 secret hoặc `X-Service-Key`. |
| Core | `CORE_API_URL`. AI chuyển user access token cho CORE-10 `POST /internal/v1/auth/introspect`, và dùng CORE-04 `POST /internal/v1/authorization/check` với `aud=core`, scope `core:check_access`, action `AI_QUERY`. |
| Document | `DOCUMENT_MODE` nhận `disabled`, `http`, `local_dev`; HTTP mode dùng `DOCUMENT_API_URL`. AI đọc `/internal/v1/classrooms/{id}/rag-scope`, xác thực `/internal/v1/rag-scope/validate`, và tải ingestion source qua job-scoped file route. `local_dev` chỉ chạy với `AI_ENVIRONMENT=local_dev`. |
| Learning | `LEARNING_MODE` nhận `disabled` hoặc `http`; HTTP mode dùng `LEARNING_API_URL`. D6 gọi POST `/internal/v1/assessment-policy/check` bằng Service JWT `aud=learning`, scope `learning:assessment-policy:check`. Learning job API submit/status dùng caller `learning` cùng scopes `ai:question-generation:*` và `ai:grading:*`. |
| Ingestion jobs | `AI_INGESTION_MAX_FILE_BYTES`, `AI_INGESTION_TIMEOUT_SECONDS`, `AI_INGESTION_BACKOFF_MIN_SECONDS`, `AI_INGESTION_BACKOFF_MAX_SECONDS`. File tải xuống phải khớp checksum Document; quá kích thước, sai checksum hoặc IDP publish gate fail sẽ không tạo index READY. |
| llama.cpp & LLM | `LLAMA_MODE` nhận `disabled`, `local` hoặc `openai_compatible`. Mode `local` dùng `LLAMA_URL` loopback có cổng cùng `LLAMA_MODEL_PATH`, `LLAMA_SERVER_PATH`, `LLAMA_MODEL_REPO`, `LLAMA_MODEL_REVISION`, `LLAMA_MODEL_VARIANT`, `LLAMA_MODEL_SHA256`, `LLAMA_CONTEXT_TOKENS`, `LLAMA_OUTPUT_CEILING`, `LLAMA_TIMEOUT_SECONDS`. Mode `openai_compatible` dùng `LLM_API_BASE`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_CONTEXT_TOKENS`. `AI_LLM_SLOTS` giới hạn slot LLM (mặc định `1` cho `local`, tự mở rộng tới `min(AI_RAG_WORKERS, 8)` cho `openai_compatible`). `AI_QA_JUDGE_ENABLED` bật/tắt entailment judge cho `QUICK_QA`; `AI_QUIZ_EXTERNAL_VERIFY` (`basic`/`solver`/`full`) cấu hình xác minh quiz trên external API. |
| Corpus, embedding & reranker | `AI_INDEX_ROOT` trỏ đến thư mục có các generation hoàn chỉnh. `AI_EMBEDDING_MODEL_PATH`, `AI_EMBEDDING_TOKENIZER_PATH`, `AI_EMBEDDING_REPO`, `AI_EMBEDDING_REVISION`, `AI_EMBEDDING_VARIANT`, `AI_EMBEDDING_THREADS`, `AI_EMBEDDING_MAX_TOKENS` phải khớp profile encoder của corpus. Reranker dùng `AI_RERANKER_MODEL_PATH`, `AI_RERANKER_TOKENIZER_PATH`, `AI_RERANKER_REPO`, `AI_RERANKER_REVISION`, `AI_RERANKER_VARIANT`, `AI_RERANKER_THREADS`, `AI_RERANKER_MAX_TOKENS`. |
| Tác vụ nền & luồng | `AI_RAG_WORKERS` giới hạn luồng interactive P0/P1; `AI_BACKGROUND_WORKERS` giới hạn luồng nền riêng cho quiz job & index build; `AI_INLINE_QUIZ_EXECUTION` bật/tắt chạy quiz ngay trong API `BackgroundTasks` (đặt `false` khi đã chạy `ai-worker` riêng); `AI_RAG_ADMISSION_SECONDS` là thời gian đợi thread; `AI_WORKER_POLL_SECONDS` đặt chu kỳ nghỉ worker; `AI_STALE_OPERATION_SECONDS` đặt ngưỡng phục hồi `STREAMING`/`RUNNING`. |

Với OpenRouter, đặt `LLM_OPENROUTER_PROVIDER` thành slug của nhà cung cấp để chỉ gửi yêu cầu đến nhà cung cấp đó. Ví dụ `deepinfra`.

## Kiểm thử và CI

Chạy `python -m pytest` từ `services/ai` (baseline hiện tại `39 passed, 8 skipped` khi chưa đặt PostgreSQL URL, Ruff clean trên 58 tệp). Đặt thêm `AI_TEST_DATABASE_URL` để chạy kiểm thử PostgreSQL. URL đó phải trỏ vào **DB test riêng, chưa có schema `ai`**. Kiểm thử tạo và dọn schema của fixture, chạy Alembic upgrade/check/downgrade và kiểm tra schema lân cận. Workflow CI nằm tại [ai-ci.yml](../../.github/workflows/ai-ci.yml) (gồm cả job `cross-service-wire-tests` cho Core ↔ Learning ↔ AI).
