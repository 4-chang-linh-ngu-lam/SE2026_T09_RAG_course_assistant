# Lumi AI · Giai đoạn 1

Service FastAPI độc lập cho Tutor, bản nháp câu hỏi AI, index dẫn xuất và tổng hợp chủ đề. Xem OpenAPI ở `/docs` trên cổng container `8001` (ánh xạ ra host cổng `8002` khi chạy chung `compose.yaml` + `compose.full.yaml` để không trùng cổng `8001` của Document) và bộ tài liệu: [API_CONTRACT.md](API_CONTRACT.md), [Architecture Design](../../docs/architect/microservices-v1/ai/DESIGN.md), [Architecture API Contract](../../docs/architect/microservices-v1/ai/API_CONTRACT.md), [Folder Structure](../../docs/architect/microservices-v1/ai/FOLDER_STRUCTURE.md). Core, Document và Learning được kết nối qua HTTP adapter.

## Chạy trong workspace

`services/rag` cung cấp scheduler, pipeline, các task và trình đọc corpus. Giữ engine này cạnh `services/ai` trong cùng checkout hoặc build context. Docker chỉ lấy mã Python cần thiết của engine, không lấy môi trường ảo, dữ liệu mẫu hay model.

Cấu hình `AI_DATABASE_URL` trỏ tới PostgreSQL dùng tài khoản riêng của AI. Tài khoản chạy migration cần sở hữu schema `ai` đã được cấp trước hoặc có quyền tạo schema. Tài khoản runtime cần quyền sử dụng schema và các bảng AI, bao gồm quyền đọc `ai.alembic_version`. Có thể cấp riêng URL cho hai tiến trình khi vận hành.

```powershell
cd services/ai
python -m pip install -e ".[dev,rag]"
$env:PYTHONPATH = (Resolve-Path ..).Path
python -m alembic upgrade head
python -m app
```

`python -m app` chạy một Uvicorn worker, tắt access log và lọc log theo danh sách sự kiện cố định. Khi khởi động với PostgreSQL, dịch vụ phục hồi các tin nhắn `STREAMING` và job `RUNNING` bị treo quá `AI_STALE_OPERATION_SECONDS`. Worker nền `python -m app.background_worker` (hoặc `--once`) thu hồi job treo, xử lý Document ingestion đã enqueue bền vững, chạy quiz `QUEUED`, thử xuất lại draft `EXPORT_PENDING` và xử lý index build. Ingestion tải file theo URL/job scope do Document cấp, kiểm tra SHA-256, chạy IDP với OCR external khi bật, rồi chỉ báo `SUCCEEDED` cùng index generation sau publication có fencing. API và worker cần dùng chung lưu trữ generation tại `AI_INDEX_ROOT`.

`AI_INGESTION_ALLOW_REVIEW_ASSISTED_PARTIAL_PUBLISH` mặc định `false`. Khi bật riêng cho Preview, worker chỉ cho index canonical nếu cấu trúc, quality, review-assisted và output validation đều pass; điều kiện `ingestion_auto_publish_pass` vẫn được giữ nguyên trong report. Canonical projection tiếp tục loại held block khỏi retrieval và biểu diễn phần thiếu bằng marker không thể trích dẫn. Không bật cờ này trong Production nếu chưa có quyết định owner riêng.

Core authentication/access, Learning D6, và Document grant/scope reads có thể bật một lần retry có giới hạn cho timeout/HTTP 503. Các mutation không bật tùy chọn này, tránh lặp ghi hoặc tạo job trùng.

Chạy `alembic upgrade head` trước khi khởi động API và worker. Migration `0010_ai_document_ingestion_jobs` bảo đảm bảng job ingestion và không xóa lịch sử job đã có. Worker nhận lại cùng job identity sau restart; lease/run ID ngăn worker cũ publish index.

Trên Cloud Run, đặt `AI_CLOUD_TASKS_ENABLED=true` cùng project, region, queue, worker job và invoker service account. API chỉ dispatch wake-up sau khi transaction lưu ingestion job đã commit; `python -m app.reconcile_tasks --limit 100` phát lại các job `ACCEPTED` hoặc lease `PROCESSING` đã hết hạn. Cloud Tasks chỉ đánh thức worker; PostgreSQL vẫn là nơi lưu trạng thái và fence execution.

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
| Core | `CORE_API_URL`, `CORE_JWT_SECRET` cùng khóa HS256 với Core, `CORE_SERVICE_KEY` tương ứng `INTERNAL_SERVICE_SECRET` tại Core. |
| AI nội bộ | `AI_INTERNAL_SERVICE_SECRET` còn dùng cho `PUT /index`, `POST /index/failure` và các route nội bộ legacy. Document submit/status ingestion và outbox `index/build`/`grant-invalidation` dùng Service JWT RS256 với caller `document`, audience `ai`, scope tương ứng; Cloud Run IAM là lớp transport riêng. Analytics dùng `AI_ANALYTICS_SERVICE_SECRET` riêng. |
| Document | `DOCUMENT_MODE` nhận `disabled`, `http`, `local_dev`. `DOCUMENT_API_URL`, `DOCUMENT_SERVICE_KEY`, `DOCUMENT_LOCATE_PATH`. Chỉ `AI_ENVIRONMENT=local_dev` mới nhận fixture Document có scope trường/lớp cụ thể. |
| Document ingestion | `AI_INGESTION_ALLOW_REVIEW_ASSISTED_PARTIAL_PUBLISH` mặc định `false`; Preview-only override cho canonical qua quality gates nhưng chưa đạt auto-publish policy. Held blocks vẫn không được truy hồi hoặc trích dẫn. |
| Learning | `LEARNING_MODE` nhận `disabled` hoặc `http`. `LEARNING_API_URL`, `LEARNING_SERVICE_KEY`, `LEARNING_ACTIVE_ASSESSMENT_PATH`, `LEARNING_QUIZ_EXPORT_PATH`. |
| llama.cpp & LLM | `LLAMA_MODE` nhận `disabled`, `local` hoặc `openai_compatible`. Mode `local` dùng `LLAMA_URL` loopback có cổng cùng `LLAMA_MODEL_PATH`, `LLAMA_SERVER_PATH`, `LLAMA_MODEL_REPO`, `LLAMA_MODEL_REVISION`, `LLAMA_MODEL_VARIANT`, `LLAMA_MODEL_SHA256`, `LLAMA_CONTEXT_TOKENS`, `LLAMA_OUTPUT_CEILING`, `LLAMA_TIMEOUT_SECONDS`. Mode `openai_compatible` dùng `LLM_API_BASE`, `LLM_MODEL`, `LLM_CONTEXT_TOKENS` và đúng một nguồn khóa: `LLM_API_KEY` hoặc `LLM_API_KEY_FILE` (secret file UTF-8, tự bỏ newline ở hai đầu). Với OpenRouter, ghim `LLM_OPENROUTER_PROVIDER`, `LLM_OPENROUTER_SERVICE_TIER` và giá trần prompt/completion. `AI_LLM_SLOTS` giới hạn slot LLM (mặc định `1` cho `local`, tự mở rộng tới `min(AI_RAG_WORKERS, 8)` cho `openai_compatible`). `AI_QA_JUDGE_ENABLED` bật/tắt entailment judge cho `QUICK_QA`; `AI_QUIZ_EXTERNAL_VERIFY` (`basic`/`solver`/`full`) cấu hình xác minh quiz trên external API. |
| External inference budget | LLM OpenRouter cần provider pin và `LLM_OPENROUTER_MAX_PROMPT_PRICE`/`LLM_OPENROUTER_MAX_COMPLETION_PRICE`. Embedding, reranker và LLM dùng chung `AI_OPENROUTER_BUDGET_USD` (tối đa 2.50 USD), PostgreSQL ledger, `AI_EXTERNAL_PROVIDER_APPROVED`, billing-safety confirmation và quota/rate-limit gates. Request có kết quả remote không chắc chắn sẽ giữ reservation ở `UNKNOWN`; không tự retry paid request. |
| API-only demo | `AI_REQUIRE_EXTERNAL_INFERENCE=true` yêu cầu LLM, embedding và reranker dùng external API, chỉ cho phép OCR external hoặc disabled, bắt buộc PostgreSQL budget ledger và từ chối local model artifacts. `compose.full.yaml` bật guard này; khi tắt OCR, tài liệu scan không được xử lý cho tới khi OCR API được bật. |
| OCR nội bộ | Khi `AI_OCR_BACKEND=external`, `POST /internal/v1/idp-ocr/page` nhận PNG/JPEG qua `X-Service-Key` cùng query `language`, `psm`, `output_format` (`hocr`, `tsv`, `text`) và trả kết quả có giới hạn kích thước. Route gọi model Mistral đã ghim qua OpenRouter/DeepInfra và dùng chung PostgreSQL budget ledger; khi backend hoặc budget tắt, request fail closed. |
| Corpus, embedding & reranker | `AI_INDEX_ROOT` trỏ đến generation hoàn chỉnh và phải dùng storage mount dùng chung giữa AI API và worker. Backend mặc định `local` dùng các ONNX path/revision hiện có. `AI_EMBEDDING_BACKEND=external` chọn `AI_EMBEDDING_EXTERNAL_ENDPOINT`, model/provider, dimensions, `cl100k_base` và khóa qua `AI_EMBEDDING_EXTERNAL_API_KEY_FILE` (hoặc env key cho dev). `AI_RERANKER_BACKEND=external` chọn endpoint/model/provider và `AI_RERANKER_EXTERNAL_API_KEY_FILE`. OpenRouter chỉ chấp nhận embedding `openai/text-embedding-3-small`/provider `openai` và reranker `cohere/rerank-5-fast`/provider `cohere`. Cả ba adapter dùng ledger chung PostgreSQL AI; provider approval, billing safety và quota/rate limit phải được bật rõ ràng trước khi khởi động. Khi đổi encoder, profile corpus cũ không tương thích và cần re-index từ source đã được Document cấp quyền. |
| Document ingestion worker | `AI_INGESTION_MAX_FILE_BYTES`, `AI_INGESTION_TIMEOUT_SECONDS` và `AI_INGESTION_BACKOFF_MIN_SECONDS`/`MAX_SECONDS` giới hạn file, thời gian xử lý và retry; mỗi local job có remote idempotency key bền vững. Mặc định đã được giới hạn tương ứng với upload policy của Document. |
| Tác vụ nền & luồng | `AI_RAG_WORKERS` giới hạn luồng interactive P0/P1; `AI_BACKGROUND_WORKERS` giới hạn luồng nền riêng cho quiz job, Document ingestion và index build; `AI_INLINE_QUIZ_EXECUTION` bật/tắt chạy quiz ngay trong API `BackgroundTasks` (đặt `false` khi đã chạy `ai-worker` riêng); `AI_RAG_ADMISSION_SECONDS` là thời gian đợi thread; `AI_WORKER_POLL_SECONDS` đặt chu kỳ nghỉ worker; `AI_STALE_OPERATION_SECONDS` đặt ngưỡng phục hồi job/lượt chạy treo. |
| Cloud Tasks | `AI_CLOUD_TASKS_ENABLED`, `AI_CLOUD_TASKS_PROJECT`, `AI_CLOUD_TASKS_REGION`, `AI_CLOUD_TASKS_QUEUE`, `AI_CLOUD_TASKS_WORKER_JOB` và `AI_CLOUD_TASKS_INVOKER_SERVICE_ACCOUNT` cấu hình wake-up hậu commit và reconciler. Cấp `roles/cloudtasks.enqueuer` cho runtime AI trên đúng queue, `roles/run.invoker` cho invoker trên worker job và quyền `iam.serviceAccounts.actAs` cần thiết; không dùng service account key file. |

Với OpenRouter, đặt `LLM_OPENROUTER_PROVIDER` thành slug của nhà cung cấp để chỉ gửi yêu cầu đến nhà cung cấp đó. Ví dụ `deepinfra`.

## Kiểm thử và CI

Chạy `python -m pytest` từ `services/ai` (baseline hiện tại `39 passed, 8 skipped` khi chưa đặt PostgreSQL URL, Ruff clean trên 58 tệp). Đặt thêm `AI_TEST_DATABASE_URL` để chạy kiểm thử PostgreSQL. URL đó phải trỏ vào **DB test riêng, chưa có schema `ai`**. Kiểm thử tạo và dọn schema của fixture, chạy Alembic upgrade/check/downgrade và kiểm tra schema lân cận. Workflow CI nằm tại [ai-ci.yml](../../.github/workflows/ai-ci.yml) (gồm cả job `cross-service-wire-tests` cho Core ↔ Learning ↔ AI).
