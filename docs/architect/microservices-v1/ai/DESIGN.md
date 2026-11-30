# AI Service — Thiết kế chi tiết (DESIGN)

**Mã tài liệu:** `LUMI-LLD-AI-001` · **Trạng thái:** `IMPLEMENTED — CODE GROUNDED (QAS-06 GGUF eval pending)` · **Cập nhật:** `2026-11-22`  
**Owner chính:** Phụ trách Service AI (`TASK-018`)  
**Nguồn chuẩn:** [BUSINESS_RULES.md](../../BUSINESS_RULES.md) (`B2`, `B6`, `B7`, `C1–C6`, `D1`, `D5`, `D6`, `E5`, `F3`, `F5`, `F6`, `H2`, `H3`, `H5`), [ADR-001](../ADR-001.md), [ADR-002](../ADR-002-document-service.md), [ARCHITECTURE.md](../ARCHITECTURE.md), [QUALITY_ATTRIBUTES.md](../QUALITY_ATTRIBUTES.md) (`QAS-01`, `QAS-02`, `QAS-04`, `QAS-06`, `QAS-10`).

---

## 1. Phạm vi, công nghệ và ranh giới

- **Dịch vụ độc lập:** `services/ai/`, kết hợp engine truy hồi/sinh văn bản chia sẻ `services/rag/`. Stack: Python 3.12, FastAPI, Uvicorn (`python -m app`), worker nền (`python -m app.background_worker`), SQLAlchemy 2, Alembic (`migrations/`, schema riêng `ai`), PostgreSQL 16, `httpx`, `PyJWT`, `pydantic-settings`.
- **Không truy cập SQL dịch vụ khác:** Không đọc schema `core`, `document` hay `learning`; không tạo foreign key xuyên service.
- **Tài khoản & quyền kép (Fail Closed):**
  - Mọi request public mang Bearer JWT HS256 được xác thực qua Core (`GET /api/v1/users/me` để xác minh live `session_version` & `status == "ACTIVE"`), và kiểm tra quyền lớp/tài nguyên qua Core `GET /internal/v1/classes/{class_id}/access` (`X-Service-Key`).
  - Actions sử dụng: `use_ai_tutor`, `read_own_history`, `read_document_source`, `participate_current_class`.
- **Cô lập lỗi (`QAS-01`, `QAS-02`):** Khi AI hoặc `llama.cpp` ngừng hoạt động, Core/Document/Web tiếp tục bình thường; nhánh Learning `explain-mistake` rơi mềm về `approved_explanation` (`fallback: true`).

---

## 2. Dữ liệu thuộc schema `ai` (`0001_initialize_ai_schema` .. `0003_worker_recovery`)

| Bảng | Mục đích & bất biến nghiệp vụ |
|---|---|
| `ai.tutor_configs` | Một bản ghi cấu hình sư phạm theo lớp (`allow_general_knowledge`, `hint_reveal_after`, `allow_solution_reveal`, `guidance_level`, `max_answer_words`, `version`); kiểm tra `expected_version` chống ghi đè đồng thời (`409`). |
| `ai.conversations` | Hội thoại AI Tutor gắn `(user_id, class_id, school_id, title, default_mode: QUICK_QA \| STEP_BY_STEP)`. Quyền đọc riêng tư chỉ thuộc chủ sở hữu (`read_own_history`); Admin hoặc giáo viên không mặc định được đọc (`E5`, `F3`). |
| `ai.messages` | Tin nhắn `USER` / `ASSISTANT` theo thứ tự thời gian, trạng thái `STREAMING \| COMPLETED \| STOPPED \| FAILED`, `rendered_payload_json`, `pedagogical_hint` (`StepSession` lưu phía server), hỗ trợ `retry_of_message_id` trong cùng hội thoại. |
| `ai.indexed_document_versions` | Quản lý generation chỉ mục (`generation_id`, `source_id`, `source_sha256`, `status`), kiểm tra SHA-256 và bundle hoàn chỉnh `AI_INDEX_ROOT/<generation_id>` trước khi đổi con trỏ; build lỗi giữ nguyên bản READY trước đó (`QAS-10`). |
| `ai.quiz_jobs` | Hàng đợi sinh câu hỏi AI theo `scope`, `matrix`, trạng thái `QUEUED \| RUNNING \| COMPLETED \| FAILED`, tiến độ `completed_items / total_items`. |
| `ai.quiz_item_drafts` | Slot câu hỏi AI chờ giáo viên duyệt (`D1`) kèm `slot_id`, `level`, `seed`, `status` (`...`, `ACCEPTED`, `REJECTED`, `REGENERATE`, `EXPORT_PENDING`, `EXPORTED`), `reviewer_id`, `review_reason`, `learning_item_id`. |
| `ai.generation_provenance` | Ghi vết ẩn danh (`task`, `seed`, SHA-256 hash, số lần thử, trạng thái, latency/token metrics) đi qua bộ lọc mã cố định; không lưu nguyên văn prompt, nội dung chat hoặc quote nguồn. |

---

## 3. Tích hợp liên dịch vụ (`Core ↔ Document ↔ AI ↔ Learning`)

1. **Core (`integrations/core_client.py`):**
   - Bearer pass-through `GET /api/v1/users/me`, `GET /api/v1/classes/{id}`, và `GET /internal/v1/classes/{id}/access` (`CORE_SERVICE_KEY`).
2. **Document (`integrations/document_client.py`):**
   - Hỗ trợ 3 chế độ `DOCUMENT_MODE`: `disabled`, `local_dev` (chỉ khi `AI_ENVIRONMENT=local_dev`), `http`.
   - `HttpDocumentClient.active_grants(class_id, school_id, correlation_id)` gọi `GET /internal/v1/classes/{class_id}/documents/active-grants?school_id={school_id}` (`X-Service-Key`) và hỗ trợ song song định dạng `ActiveGrantsResponse` của `services/document` (`items` gồm `serving_version_id`, `serving_version_number`, `school_id`, `title`) lẫn `GrantSnapshot` legacy (`grants`). Mọi mismatch `class_id`, khác `school_id` trên từng phần tử hoặc trùng `source_id` đều **fail closed** (`503`).
   - Re-check grant được thực hiện **trước khi truy hồi và trước khi phát trích dẫn/đọc lịch sử** (`B6`, `B7`); trích dẫn từ nguồn bị thu hồi bị che (`masked: true`, ẩn `quote` và `location`).
   - Outbox relay của `services/document` đẩy `document.version.published` → `POST /internal/v1/document-versions/{id}/index/build` (tải `/canonical` → dựng corpus BGE-M3 vào `AI_INDEX_ROOT` nếu đã cấu hình model) và đẩy `document.grant.changed` (thu hồi) / `document.deleted` → `/grant-invalidation`; `POST /internal/v1/documents/locate` trả vị trí `page`/`slide`/`section` theo `source_spans`. `compose.full.yaml` bật `DOCUMENT_MODE=http` và `DOCUMENT_LOCATE_PATH=/internal/v1/documents/locate`.
3. **Learning (`integrations/learning_client.py` & `modules/tutor/learning_internal.py`):**
   - **D6 Assessment Lock:** Trước khi tạo hội thoại hoặc gửi lượt hỏi Tutor mới, `require_tutor_available` gọi `GET {LEARNING_API_URL}{LEARNING_ACTIVE_ASSESSMENT_PATH}?user_id=&school_id=`; `active_official_assessment == true` trả `403`, lỗi/timeout/mismatched scope trả `503`.
   - **Quiz Export (D1):** Draft đã duyệt/chỉnh sửa có thể xuất sang Learning qua `POST {LEARNING_QUIZ_EXPORT_PATH}` với `Idempotency-Key: <draft_id UUID>`; nếu Learning lỗi, giữ `EXPORT_PENDING` để API hoặc `ai-worker` thử lại an toàn.
   - **Phục vụ Learning (`X-Service-Key`):** `POST /internal/v1/explain-mistake` (trả `fallback: true` về `approved_explanation` nếu model/nguồn tắt) và `POST /internal/v1/assignment/grade-hint` (`GroundedTaskPipeline`, từ chối `503` nếu llama tắt hoặc output chứa điểm số theo Rule `D5`).

---

## 4. Runtime, Concurrency & Background Worker

- `RagRuntime` (`app/runtime/rag_runtime.py`) quản lý slot scheduler dùng chung (`P0` Tutor SSE, `P1` Quiz proposals/teacher hints, `P2` background quiz jobs), thread executor `AI_RAG_WORKERS` và admission timeout `AI_RAG_ADMISSION_SECONDS`. Số slot cấu hình qua `AI_LLM_SLOTS` (mặc định `1` cho `LLAMA_MODE=local`, tự mở rộng tới `min(AI_RAG_WORKERS, 8)` cho `LLAMA_MODE=openai_compatible`); `AI_QA_JUDGE_ENABLED` điều khiển bật/tắt `judge_verifier` cho `QUICK_QA`.
- Cờ Tutor P1–P4 (mặc định đều bật): `AI_SENTENCE_ID_CITATIONS` (trích dẫn sentence-ID `qa-quick-2`), `AI_STEP_V2_ENABLED` (`qa-step-plan-2` + `qa-step-turn-1`), `AI_SOFT_LANDING_ENABLED` (soft landing 5 cổng khi thiếu căn cứ), `AI_TURN_DEADLINE_SECONDS` (mặc định `25`, khoảng `3–120`, ngân sách thời gian một lượt Tutor). Chi tiết engine: [rag/DESIGN.md](../rag/DESIGN.md).
- Chế độ LLM `LLAMA_MODE`: `disabled` (khởi động service/chạy fallback có kiểm soát hoặc test), `local` (loopback HTTP `LLAMA_URL` với GGUF model/sha256 đã ghim), hoặc `openai_compatible` (`LLM_API_BASE`, `LLM_API_KEY`, `LLM_MODEL` với prompt schema rút gọn không lặp `quote` enum).
- `python -m app.background_worker` thực hiện theo chu kỳ (`AI_WORKER_POLL_SECONDS`):
  1. Thu hồi trạng thái treo quá `AI_STALE_OPERATION_SECONDS`: chuyển tin nhắn `STREAMING` mồ côi → `FAILED` (xóa payload dở) và job quiz `RUNNING` treo → `QUEUED`.
  2. Thực thi tiếp các job `QUEUED`.
  3. Retry xuất sang Learning các `QuizItemDraft` đang `EXPORT_PENDING` cùng khóa idempotency.

---

## 5. Bảo mật container & Ranh giới triển khai

- Container đọc-chỉ (`read_only: true`, `tmpfs: /tmp`), drop toàn bộ capabilities, user non-root `UID 10002`, tắt access log nhạy cảm, redaction error messages tiếng Việt.
- Trong `compose.yaml` + `compose.full.yaml`, container AI lắng nghe cổng `8001` và ánh xạ ra host cổng **`8002`** (`127.0.0.1:${AI_PORT:-8002}:8001`) để không xung đột cổng `8001` của Document Service.
