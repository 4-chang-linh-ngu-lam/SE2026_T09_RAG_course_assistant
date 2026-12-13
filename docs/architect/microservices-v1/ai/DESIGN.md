# AI Service — Thiết kế chi tiết (DESIGN)

**Mã tài liệu:** `LUMI-LLD-AI-001` · **Trạng thái:** `IMPLEMENTED — CODE GROUNDED (QAS-06 GGUF eval pending; đã đồng bộ code quyết định 2026-12-13 & P0-1..P0-7)` · **Cập nhật:** `2026-12-13`  
**Owner chính:** Phụ trách Service AI (`TASK-018`)  
**Nguồn chuẩn:** [BUSINESS_RULES.md](../../BUSINESS_RULES.md) (`B2`, `B6`, `B7`, `C1–C6`, `D1`, `D5`, `D6`, `E5`, `F3`, `F5`, `F6`, `H2`, `H3`, `H5`), [ADR-001](../ADR-001.md), [ADR-002](../ADR-002.md), [ARCHITECTURE.md](../ARCHITECTURE.md), [QUALITY_ATTRIBUTES.md](../QUALITY_ATTRIBUTES.md) (`QAS-01`, `QAS-02`, `QAS-04`, `QAS-06`, `QAS-10`).

---

## 1. Phạm vi, công nghệ và ranh giới

- **Dịch vụ độc lập:** `services/ai/`, kết hợp engine truy hồi/sinh văn bản chia sẻ `services/rag/`. Stack: Python 3.12, FastAPI, Uvicorn (`python -m app`), worker nền (`python -m app.background_worker`), SQLAlchemy 2, Alembic (`migrations/`, schema riêng `ai`), PostgreSQL 16, `httpx`, `PyJWT`, `pydantic-settings`.
- **Không truy cập SQL dịch vụ khác:** Không đọc schema `core`, `document` hay `learning`; không tạo foreign key xuyên service.
- **Tài khoản & quyền kép (Fail Closed):**
  - Mọi request public mang Bearer JWT được xác thực tập trung qua Core `POST /internal/v1/auth/introspect` (`X-Service-Key: CORE_SERVICE_KEY`, không giữ `CORE_JWT_SECRET` trên AI), và kiểm tra quyền lớp/tài nguyên qua Core `GET /internal/v1/classes/{class_id}/access` (`X-Service-Key`).
  - Actions sử dụng: `use_ai_tutor`, `read_own_history`, `read_document_source`, `participate_current_class`.
  - Đồng giáo viên bị chặn xem/hủy/duyệt/xuất các job dùng `TEACHER_LIBRARY` thuộc sở hữu giáo viên khác.
- **Cô lập lỗi (`QAS-01`, `QAS-02`):** Khi AI hoặc `llama.cpp` ngừng hoạt động, Core/Document/Web tiếp tục bình thường; nhánh Learning `explain-mistake` rơi mềm về `approved_explanation` (`fallback: true`).

---

## 2. Dữ liệu thuộc schema `ai` (`0001_initialize_ai_schema` .. `0007_ai_index_build_attempts`)

| Bảng | Mục đích & bất biến nghiệp vụ |
|---|---|
| `ai.tutor_configs` | Một bản ghi cấu hình sư phạm theo lớp (`allow_general_knowledge`, `hint_reveal_after`, `allow_solution_reveal`, `guidance_level`, `max_answer_words`, `version`); kiểm tra `expected_version` chống ghi đè đồng thời (`409`). **Mục tiêu chốt 2026-12-13:** tách `allow_solution_reveal` (mở xem lời giải ở `STEP_BY_STEP` sau `hint_reveal_after` lần thử hợp lệ) khỏi quy tắc `QUICK_QA` luôn chỉ hướng dẫn khi gặp bài tập cụ thể (`GD-06`), và cho phép `allow_general_knowledge=true` trả lời độc lập có gắn nhãn ngoài tài liệu lớp (`GD-02`). |
| `ai.conversations` | Hội thoại AI Tutor gắn `(user_id, class_id, school_id, title, default_mode: QUICK_QA \| STEP_BY_STEP)`. Quyền đọc riêng tư chỉ thuộc chủ sở hữu (`read_own_history`); Admin hoặc giáo viên không mặc định được đọc (`E5`, `F3`). |
| `ai.messages` | Tin nhắn `USER` / `ASSISTANT` theo thứ tự thời gian, trạng thái `STREAMING \| COMPLETED \| STOPPED \| FAILED`, `rendered_payload_json`, `pedagogical_hint` (`StepSession` lưu phía server), hỗ trợ `retry_of_message_id` trong cùng hội thoại. |
| `ai.indexed_document_versions` | Quản lý generation chỉ mục (`generation_id`, `source_id`, `source_sha256`, `status`), kiểm tra SHA-256 và bundle hoàn chỉnh `AI_INDEX_ROOT/<generation_id>` trước khi đổi con trỏ; build lỗi giữ nguyên bản READY trước đó (`QAS-10`). (0006) `build_requested_at`: có yêu cầu build chưa xong. `POST /index/build` chỉ ghi cột này (dòng mới là `FAILED`/`INDEX_NEEDS_REBUILD` vì chưa có gì để phục vụ; dòng `READY` giữ nguyên và tiếp tục phục vụ). (0007) `build_attempts`: đếm số lần build thất bại liên tiếp để áp dụng exponential backoff, chặn lặp vô hạn ở `AI_INDEX_BUILD_MAX_ATTEMPTS` (`INDEX_BUILD_EXHAUSTED` / `INDEX_BUILD_INVALID`) và gia hạn lease `retry_after` bằng heartbeat khi đang build. ai-worker claim theo lease `retry_after`, ưu tiên dòng có yêu cầu; xong thì chỉ xoá đúng yêu cầu đã phục vụ, nên yêu cầu tới trong lúc build vẫn được build lại. |
| `ai.quiz_jobs` | Hàng đợi sinh câu hỏi AI theo `scope`, `matrix`, trạng thái `QUEUED \| RUNNING \| COMPLETED \| FAILED`, tiến độ `completed_items / total_items`. `run_id` là claim của lần chạy hiện tại: heartbeat, ghi draft và kết thúc chỉ có hiệu lực khi job còn `RUNNING` với đúng `run_id`; runner (kể cả trong `ai-worker`) dừng ở lần gọi mô hình kế tiếp khi claim bị huỷ, thất bại hoặc bị khôi phục về `QUEUED`. `transient_retries` (0003), `shortages_json` (0004), `job_mode` `QUICK_QUIZ \| THPT_EXAM`, `blueprint_json`, `exam_critic_json` (0005), `fact_cache` là cache fact riêng của job. |
| `ai.quiz_item_drafts` | Slot câu hỏi AI chờ giáo viên duyệt (`D1`) kèm `slot_id`, `level`, `seed`, `status` (`...`, `ACCEPTED`, `REJECTED`, `REGENERATE`, `EXPORT_PENDING`, `EXPORTED`), `reviewer_id`, `review_reason`, `learning_item_id`; `slot_meta_json` giữ `type`, `source` (`theory`/`exercise`), `ku_id`, `fact_ids`, `flags`. |
| `ai.quiz_unit_fact_cache` | (0005) Cache fact dùng chung giữa các job, khoá `cache_key` (họ extractor + nội dung unit), kèm `document_version_id`, `ku_id`, `extractor_version`, `section_path_json`, `level_counts_json`. Kết quả rỗng của unit đủ nội dung (`is_content_rich`) không được ghi và nếu đọc thấy thì coi như chưa có, để một lần trích lỗi không ẩn unit khỏi mọi job sau. |
| `ai.generation_provenance` | Ghi vết ẩn danh (`task`, `seed`, SHA-256 hash, số lần thử, trạng thái, latency/token metrics) đi qua bộ lọc mã cố định; không lưu nguyên văn prompt, nội dung chat hoặc quote nguồn. |

---

## 3. Tích hợp liên dịch vụ (`Core ↔ Document ↔ AI ↔ Learning`)

1. **Core (`integrations/core_client.py`):**
   - Internal introspection `POST /internal/v1/auth/introspect`, `GET /api/v1/classes/{id}`, và `GET /internal/v1/classes/{id}/access` (`CORE_SERVICE_KEY`).
2. **Document (`integrations/document_client.py`):**
   - Hỗ trợ 3 chế độ `DOCUMENT_MODE`: `disabled`, `local_dev` (chỉ khi `AI_ENVIRONMENT=local_dev`), `http`.
   - `HttpDocumentClient.active_grants(class_id, school_id, correlation_id)` gọi `GET /internal/v1/classes/{class_id}/documents/active-grants?school_id={school_id}` (`X-Service-Key`) và hỗ trợ song song định dạng `ActiveGrantsResponse` của `services/document` (`items` gồm `serving_version_id`, `serving_version_number`, `school_id`, `title`) lẫn `GrantSnapshot` legacy (`grants`). Mọi mismatch `class_id`, khác `school_id` trên từng phần tử hoặc trùng `source_id` đều **fail closed** (`503`).
   - Re-check grant được thực hiện **trước khi truy hồi và trước khi phát trích dẫn/đọc lịch sử** (`B6`, `B7`); trích dẫn từ nguồn bị thu hồi bị che (`masked: true`, ẩn `quote` và `location`).
   - `canonical_sha256` của mỗi item `active-grants` được giữ trong `GrantSnapshot.canonical_hashes` và làm khoá cache canonical trong `RagRuntime`: bản ghi parse từ hash khác bị bỏ, nên ai-worker (không nhận `grant-invalidation`) không sinh quiz từ nội dung cũ sau khi giáo viên duyệt thêm khối bị giữ.
   - Phiên bản có trong `active-grants` mà chưa có dòng `indexed_document_versions` (sự kiện publish bị mất) được `active_corpora` tự ghi yêu cầu build; tới lúc build xong, lượt đó phục vụ bằng canonical fallback.
   - `locate` gửi `projection_version` (`PROJECTION_VERSION` của `rag.indexing.canonical_text`); Document trả `409` nếu lệch và trích dẫn để trống trang thay vì gắn sai trang.
   - Outbox relay của `services/document` đẩy `document.version.published` → `POST /internal/v1/document-versions/{id}/index/build` (`202`: ghi yêu cầu; ai-worker tải `/canonical` → dựng corpus BGE-M3 vào `AI_INDEX_ROOT` nếu đã cấu hình model) và đẩy `document.grant.changed` (thu hồi) / `document.deleted` → `/grant-invalidation`; `POST /internal/v1/documents/locate` trả vị trí `page`/`slide`/`section` theo `source_spans`. `compose.full.yaml` bật `DOCUMENT_MODE=http` và `DOCUMENT_LOCATE_PATH=/internal/v1/documents/locate`.
3. **Learning (`integrations/learning_client.py` & `modules/tutor/learning_internal.py`):**
   - **D6 Assessment Lock:** Trước khi tạo hội thoại, gửi lượt hỏi Tutor mới hoặc đọc lịch sử hội thoại cũ (`GET /messages`), `require_tutor_available` gọi `GET {LEARNING_API_URL}{LEARNING_ACTIVE_ASSESSMENT_PATH}?user_id=&school_id=`; `active_official_assessment == true` trả `403 ASSESSMENT_LOCK_ACTIVE` kèm `active_assessment_id`/`active_assessment_title`, lỗi/timeout/mismatched scope trả `503` (**LD-06** fail-closed, **đã đồng bộ code 2026-12-13**).
   - **Quiz Export (D1):** Draft đã duyệt/chỉnh sửa có thể xuất sang Learning qua `POST {LEARNING_QUIZ_EXPORT_PATH}` với `Idempotency-Key: <draft_id UUID>`; nếu Learning lỗi, giữ `EXPORT_PENDING` để API hoặc `ai-worker` thử lại an toàn.
   - **Phục vụ Learning (`X-Service-Key`):** `POST /internal/v1/explain-mistake` (trả `fallback: true` về `approved_explanation` nếu model/nguồn tắt) và `POST /internal/v1/assignment/grade-hint` (`GroundedTaskPipeline`, từ chối `503` nếu llama tắt hoặc output chứa điểm số theo Rule `D5`; **phạm vi MVP chốt 2026-12-13:** chỉ đọc đề bài + `submission_note` và nêu rõ giới hạn này trên UI/tài liệu, đọc file PDF/ảnh thuộc hậu MVP sau khi chốt chính sách **F1**). Cả hai bị chặn bởi `AI_INTERNAL_DEADLINE_SECONDS` (mặc định `20`, khoảng `3–60`) tính cho cả lấy grant, canonical và gọi model, vì Learning bỏ chờ sau `LEARNING_AI_TIMEOUT_SECONDS` (`25`).

---

## 4. Runtime, Concurrency & Background Worker

- `RagRuntime` (`app/runtime/rag_runtime.py`) quản lý slot scheduler (`P0` Tutor SSE, `P1` Quiz proposals/teacher hints, `P2` background quiz jobs), thread executor `AI_RAG_WORKERS` và admission timeout `AI_RAG_ADMISSION_SECONDS`. Với `LLAMA_MODE=local` + PostgreSQL, `DistributedSlotScheduler` điều phối khóa slot và cổng ưu tiên `P0/P1 > P2` xuyên container `ai` và `ai-worker` qua PostgreSQL advisory locks (autocommit). Ở `openai_compatible`, `ai-worker` giới hạn riêng bằng `AI_WORKER_LLM_SLOTS` (mặc định tối đa `effective_llm_slots // 2`), còn `AI_INLINE_QUIZ_EXECUTION` mặc định `false` khi `AI_ENVIRONMENT=service` (`true` ở `local_dev`).
- `python -m app.background_worker` tách 3 vòng chạy bất đồng bộ độc lập (`_quiz_loop`, `_index_loop`, `_maintenance_loop`) theo chu kỳ `AI_WORKER_POLL_SECONDS`:
  1. Thu hồi trạng thái treo quá `AI_STALE_OPERATION_SECONDS`: chuyển tin nhắn `STREAMING` mồ côi → `FAILED`, requeue job quiz `RUNNING` treo → `QUEUED` tối đa `AI_MAX_JOB_RECOVERIES` lần rồi chuyển `JOB_RECOVERY_EXHAUSTED`.
  2. Thực thi tiếp các job `QUEUED` (có tổng deadline `AI_QUIZ_JOB_MAX_SECONDS`).
  3. Retry xuất sang Learning các `QuizItemDraft` đang `EXPORT_PENDING` cùng khóa idempotency.
  4. Build index: claim phiên bản cần build trên `index_executor` độc lập, gia hạn lease khi build, áp dụng backoff/exhaustion sau `AI_INDEX_BUILD_MAX_ATTEMPTS`, và GC generation không còn tham chiếu.

---

## 5. Bảo mật container & Ranh giới triển khai

- Container đọc-chỉ (`read_only: true`, `tmpfs: /tmp`), drop toàn bộ capabilities, user non-root `UID 10002`, tắt access log nhạy cảm, redaction error messages tiếng Việt.
- Trong `compose.yaml` + `compose.full.yaml`, container AI lắng nghe cổng `8001` và ánh xạ ra host cổng **`8002`** (`127.0.0.1:${AI_PORT:-8002}:8001`) để không xung đột cổng `8001` của Document Service.

---

## 6. Đồng bộ quyết định nghiệp vụ 2026-12-13 & Hạng mục P0/P1 đã triển khai

Các quyết định nghiệp vụ đã chốt tại [BUSINESS_RULES.md](../../BUSINESS_RULES.md) ngày 2026-12-13 và các lỗi `P0` liên quan **đã được đồng bộ vào code & kiểm thử tự động**:

1. **`GD-06` (`tutor/generation.py`, `StepSession` — đã đồng bộ 2026-12-13):** Tách hoàn toàn cờ `allow_solution_reveal` (Step-by-step) khỏi quy tắc luôn chỉ hướng dẫn bài tập ở `QUICK_QA` (`force_guidance_only = _is_concrete_exercise(...)`), lọc câu trả lời rác/bỏ lượt (`step_invalid_attempt`, không tăng `valid_attempts`/`wrong_attempts`), và bắt buộc `valid_attempts >= hint_reveal_after` (`REVEAL_REQUIRES_ATTEMPTS`) hoặc `allow_solution_reveal=true` (`SOLUTION_REVEAL_DISABLED`) trước khi mở `REVEAL`.
2. **`GD-02` (`qa/quick.py`, `tutor/generation.py` — đã đồng bộ 2026-12-13):** Khi giáo viên bật `allow_general_knowledge=true` cho lớp, `QUICK_QA` cho phép trả lời độc lập bằng kiến thức phổ thông chung ngay cả khi lớp chưa có tài liệu/không có trích dẫn khớp, gắn nhãn rõ `"Kiến thức phổ thông chung (ngoài tài liệu lớp)"`.
3. **`D6` mở rộng (`tutor/service.py`, `learning_client.py` — đã đồng bộ 2026-12-13):** Mở rộng kiểm tra `assessment-lock` sang cả `GET /tutor/conversations/{id}/messages` và chuyển tiếp `active_assessment_id`/`active_assessment_title` với mã lỗi `403 ASSESSMENT_LOCK_ACTIVE`; giữ nguyên fail-closed `503` (**LD-06**).
4. **`P0-6` (`analytics_export/router.py`, `app/main.py`, `app/config.py` — đã đồng bộ 2026-12-13):** Endpoint `POST /internal/v1/classes/{class_id}/tutor/topic-summary` đã được khóa mặc định sau `AI_LEGACY_TOPIC_SUMMARY_ENABLED=false` (trả `404` khi chưa bật cờ tương thích ngược). Phiên bản hậu MVP sẽ do AI tự phân loại chủ đề nội bộ và chỉ xuất số liệu đã gộp đạt k-anonymity **O6**.
5. **`P0-4` & `P0-7` (`modules/quiz/service.py`, `modules/quiz/router.py` — đã đồng bộ 2026-12-13):**
   - `P0-4`: `run_queued_job` chỉ lấy draft đã duyệt (`ACCEPTED`/`EDITED_ACCEPTED`/`EXPORTED`) thuộc các `QuizJob` có `scope` nằm hoàn toàn trong `scope.grants` hiện hành của giáo viên chạy job (loại bỏ draft `PASSED`/`FLAGGED` chưa duyệt và job `TEACHER_LIBRARY` của đồng giáo viên khác).
   - `P0-7`: `export_exam_paper` nhận `form_index` (1..20) và kiểm tra chặt job đa mã đề (`FORM_INDEX_REQUIRED`, `MIXED_PARALLEL_FORMS`, `FORM_INDEX_MISMATCH`, `FORM_INDEX_EMPTY`).

---

## 7. Lộ trình Data-Plane đã duyệt ([ADR-002](../ADR-002.md) · Planned Phase 1–4)

> Các hạng mục dưới đây đã được phê duyệt ở [ADR-002](../ADR-002.md) và triển khai dần từ Phase 1 đến Phase 4 (chưa mặc định kích hoạt ở runtime hiện tại ngoại trừ hạ tầng nền Compose Phase 0):

1. **Lưu trữ S3/RustFS & Hydration (Phase 1):** `S3CorpusStore` đọc danh sách file động từ `manifest.json` (giữ `embeddings/canary.json`), upload bằng `put_stream` lên bucket `lumi-ai-index`, và cache đĩa theo nội dung `cache_root/bundles/<manifest_sha256>` (thiếu bản local thì tải lại từ S3, không đánh dấu rebuild).
2. **Schema Blue/Green & `PersistentCorpusIndexer` (Phase 1–2):** Migration `0008+` bổ sung `ai.retrieval_generations` (duy nhất 1 `ACTIVE`) và `ai.document_indexing_runs`, giữ 5 bất biến Blue/Green (`IndexingKey` mở rộng kèm `CHUNKING_VERSION`/`PROJECTION_VERSION`/`canary`, `run_isolated` tự nạp encoder từ config, `LeaseHeartbeat`, cổng coverage/chất lượng trước khi switch, và grace window ≥ 24h để rollback không rebuild).
3. **Qdrant Blue/Green Prefetch (Phase 2–3):** Collection `lumi_<retrieval_gen_hex>` với payload index `document_version_id`; truy vấn prefetch 1 RPC/plan-query bằng `query_points_groups(group_by="document_version_id", limit=min(len(vids), ai_qdrant_max_groups), group_size=depth * ai_qdrant_overfetch_factor)` kết hợp `SearchParams(exact=True)` dưới ngưỡng và lọc `eligible` (không raise `ValueError`).
4. **API-First Model Plane & Resilience (Phase 2–3):** Bổ sung `AI_EMBEDDING_MODE=http|local_onnx` (`HttpEmbeddingEncoder` `/v1/embeddings`) và `AI_RERANKER_MODE=http|local_onnx|disabled` (`HttpCrossEncoderReranker` NIM/standard, khóa API riêng không fallback `LLM_API_KEY`, `fits_pair_budget`, batching `max_pairs`); bọc LLM/Embedding/Reranker bằng `ServingCircuitBreaker` (single half-open probe, loại trừ `409` hủy lượt).
5. **Redis Cache/Quota & Prompt Sanitizer (Phase 3):** Tách `redis-cache` (`allkeys-lru`) và `redis-quota` (`noeviction`, Lua nguyên tử, mặc định `AI_QUOTA_ENABLED=false`). Chỉ cache `QUICK_QA` không phụ thuộc history sau khi đã qua `authorize_new_turn()` + khóa D6; không lưu lịch sử chat vào Redis. `evidence_sanitizer` chạy ở chế độ detect/quarantine không sửa text gốc.
6. **Ops & Observability tách service (Phase 4):** `POST /internal/v1/document-versions/{id}/index/delete`, reconciler riêng của `ai`, `rollout_cli`, `compose.observability.yaml` (`/metrics.prom`, `/alerts`), JSON spans, và tách role Postgres `ai_migrator`/`ai_svc`.
7. **Dọn legacy self-hosted runtime (Cleanup):** Gỡ bỏ hoàn toàn đường chạy ONNX cục bộ (`OnnxBgeM3`, `OnnxCrossEncoder`, `quantize_onnx_int8`) và `llama.cpp` cục bộ (`LlamaGenerator`, `DistributedSlotScheduler`, chế độ `local_onnx`/`llama_mode=local`), tách pure-Python contracts sang `rag.embedding.contracts`, đặt `compose.full.yaml` mặc định dùng `s3` + `http` + Qdrant.
