# AI Service — Hợp đồng API (API_CONTRACT)

**Phiên bản:** `0.1.0-IMPLEMENTED` · **Cập nhật:** `2026-12-13`  
**Hợp đồng cấp service (chi tiết schema):** [services/ai/API_CONTRACT.md](../../../../services/ai/API_CONTRACT.md)  
**Tài liệu liên quan:** [DESIGN.md](DESIGN.md), [FOLDER_STRUCTURE.md](FOLDER_STRUCTURE.md), [Core API_CONTRACT](../core/API_CONTRACT.md), [Document API_CONTRACT](../document/API_CONTRACT.md), [Learning API_CONTRACT](../learning/API_CONTRACT.md).

---

## 1. Quy ước chung & Proxy Web

- **Base paths:**
  - Public API (trình duyệt đi qua Next.js allowlist proxy `/api/ai/v1/...`, tổng cộng 24 operations được kiểm tra chặt trong `apps/web/src/lib/api/ai-operations.ts` & `proxy.ts`): `/api/v1/...`, Bearer JWT từ Core (introspect tập trung qua Core `POST /internal/v1/auth/introspect` + `GET /internal/v1/classes/{id}/access`).
  - Internal API: `/internal/v1/...` dùng header `X-Service-Key` (`AI_INTERNAL_SERVICE_SECRET` hoặc `AI_ANALYTICS_SERVICE_SECRET` riêng cho analytics topic summary). Bị chặn tại Web proxy.
  - Health API: `/health/live`, `/health/ready`.
- **Correlation & Error Envelope:** mọi phản hồi gắn `X-Correlation-ID` (UUID) và lỗi dạng `{"error": {"code": "...", "message": "...", "correlation_id": "..."}}` bằng tiếng Việt, không phản chiếu input/prompt/quote nhạy cảm.

---

## 2. Health Endpoints

| Method & Path | Mô tả |
|---|---|
| `GET /health/live` | `200 {"status": "live"}`. |
| `GET /health/ready` | `200` khi DB đúng schema head và phép kiểm tra model thành công hoặc model đang tắt. Với provider OpenAI-compatible, `llama: "configured"` cho biết provider trả 404/405 cho danh mục model. Lỗi xác thực, kết nối hoặc danh mục sai trả `503`. |

---

## 3. Public API (`/api/v1/...`)

### 3.1. AI Tutor & Cấu hình lớp

| Method & Path | Quyền | Request / Response chính |
|---|---|---|
| `GET /classes/{class_id}/tutor/conversations` | Chủ sở hữu (`use_ai_tutor` hoặc `read_own_history`) | Danh sách hội thoại thuộc user trong lớp, mới nhất trước (`limit` mặc định 50, tối đa 100). |
| `POST /classes/{class_id}/tutor/conversations` | Học sinh ACTIVE (`use_ai_tutor` + kiểm tra D6 `false`) | `{title, default_mode?}` → `201 {id}` (`QUICK_QA` hoặc `STEP_BY_STEP`). Nếu đang có assessment chính thức trả `403`; lớp `ARCHIVED` trả `409`/`403`. |
| `GET /tutor/conversations/{conversation_id}/messages` | Chủ hội thoại (`read_own_history` + D6 `false`) | Danh sách tin nhắn mới nhất theo thứ tự thời gian. Tự động đối chiếu Document `active-grants` để che quote/location nếu nguồn bị thu hồi (`masked: true`). **Đã đồng bộ code 2026-12-13 (`D6`):** kiểm tra `assessment-lock` trước khi trả lịch sử hội thoại, trả `403 ASSESSMENT_LOCK_ACTIVE` kèm `active_assessment_id`/`active_assessment_title` (fail-closed `503` khi Learning lỗi). |
| `POST /tutor/conversations/{conversation_id}/messages` | Chủ hội thoại (`use_ai_tutor` + D6 `false` + lớp ACTIVE) | `{operation?: "ASK"\|"CHECK"\|"HINT"\|"REVEAL", mode?, text?, retry_of_message_id?}` → `200 text/event-stream` (`event: start`, tùy chọn `event: status` với `stage: "retrieving"\|"generating"\|"locating"`, và `event: message` ở `COMPLETED\|STOPPED\|FAILED`). Kiểm tra lại grant/session trước khi phát. `rendered.step` trả `allow_solution_reveal`, `valid_attempts`, `hint_reveal_after`, `attempts_until_reveal`, `can_reveal_solution`; `REVEAL` trả `403 REVEAL_REQUIRES_ATTEMPTS` / `SOLUTION_REVEAL_DISABLED` nếu chưa đủ điều kiện; từ chối an toàn cho học sinh trả `rendered.refusal_reason = "safety_blocked"`. |
| `POST /tutor/conversations/{conversation_id}/messages/{message_id}/stop` | Chủ hội thoại | `200 {"stopped": bool}` chuyển lượt đang `STREAMING` sang `STOPPED` và báo hủy producer. |
| `GET /classes/{class_id}/tutor/config` | Giáo viên lớp ACTIVE (`participate_current_class`) | Trả `allow_general_knowledge`, `hint_reveal_after`, `allow_solution_reveal`, `guidance_level`, `max_answer_words`, `version` (`null` nếu mặc định). |
| `PUT /classes/{class_id}/tutor/config` | Giáo viên lớp ACTIVE | Kèm `expected_version` (`null` khi tạo mới, `409` nếu xung đột phiên bản) → `200` cấu hình mới (hành vi `GD-02`/`GD-06` [BUSINESS_RULES.md](../../BUSINESS_RULES.md) **đã đồng bộ code 2026-12-13**). |

### 3.2. Sinh câu hỏi AI & Đề thi THPT (`Quiz` & `Exam Studio`)

| Method & Path | Quyền | Request / Response chính |
|---|---|---|
| `GET /classes/{class_id}/quiz/sources` | Giáo viên lớp ACTIVE (`participate_current_class`) | Danh sách nguồn cấp cho Quiz/Exam Studio (`CLASS_GRANT` + `TEACHER_LIBRARY` của giáo viên): `{document_id, document_version_id, source_id, title, version_number, access_scope}`. |
| `GET /classes/{class_id}/quiz/presets` | Giáo viên lớp ACTIVE | Danh sách preset THPT 2025 (`thpt_2025_toan`, `thpt_2025_khtn`, `thpt_2025_khxh`, `hybrid_70_30`) gồm phần thi, điểm từng phần, thời lượng và `scoring_rules` (không gọi LLM). |
| `POST /classes/{class_id}/quiz/sections` | Giáo viên lớp ACTIVE | `{scope, content?}` → danh sách chương/mục (`section_path`, `label`, `theory_units`, `exercise_units`) của các phiên bản tài liệu. |
| `POST /classes/{class_id}/quiz/preflight` | Giáo viên lớp ACTIVE | Phân tích độ phủ zero-LLM cho ma trận `{scope, matrix, include_bank_coverage?, job_mode?, blueprint?}` → `200 {rows, summary}` (`status`: `ok \| tight \| uncached \| shortage`, cache hit trong `ai.quiz_unit_fact_cache` và đối soát Learning `bank/coverage`). |
| `POST /classes/{class_id}/quiz/proposals` | Giáo viên lớp ACTIVE (`participate_current_class`) | `{scope, total (<=100), purpose?, subject?, language?, options?, focus_topic?, content?}` → `200` ma trận đề xuất P1 (`section`, `type`, `level`, `count`, `source`). `content` ∈ `theory` (mặc định) \| `exercise` \| `mixed`. |
| `GET /classes/{class_id}/quiz/jobs` | Giáo viên lớp ACTIVE | Danh sách job sinh câu hỏi/đề thi của lớp (`limit` 1..50), kèm `job_mode`, `blueprint`, `exam_critic`. |
| `POST /classes/{class_id}/quiz/jobs` | Giáo viên lớp ACTIVE | `{scope, matrix, purpose?, focus_topic?, content?, job_mode? ("QUICK_QUIZ" \| "THPT_EXAM"), blueprint?}` → `202 {id, status: "QUEUED"}`. Hỗ trợ `single_choice`, `multiple_choice`, `true_false_4`, `short_answer`, `short_essay`; mỗi hàng `matrix` có thể gắn `section_key`, `points`, `answer_format` (`text \| thpt_4char_numeric`). |
| `GET /classes/{class_id}/quiz/jobs/{job_id}` | Giáo viên lớp ACTIVE | Trạng thái & tiến độ (`QUEUED\|RUNNING\|COMPLETED\|FAILED`), `shortages`, `job_mode`, `blueprint`, `exam_critic`. |
| `POST /classes/{class_id}/quiz/jobs/{job_id}/cancel` | Giáo viên lớp ACTIVE | Hủy job đang `QUEUED` hoặc `RUNNING` → `200 {cancelled, status}`. |
| `GET /classes/{class_id}/quiz/jobs/{job_id}/items` | Giáo viên lớp ACTIVE | Danh sách slot draft (`row_index`, `section_key`, `points`, `answer_format`); đặt `item: null` khi nguồn của slot mất quyền grant. |
| `POST /classes/{class_id}/quiz/jobs/{job_id}/review-batch` | Giáo viên lớp ACTIVE | `{draft_ids, decision: "accept" \| "reject", reason?}` → `200 {updated, results}`. |
| `POST /classes/{class_id}/quiz/jobs/{job_id}/export-batch` | Giáo viên lớp ACTIVE | `{draft_ids}` → `200 {exported, failed, results}` xuất hàng loạt câu hỏi đã duyệt sang Ngân hàng Learning. |
| `POST /classes/{class_id}/quiz/jobs/{job_id}/cells/{row_index}/regenerate` | Giáo viên lớp ACTIVE | Sinh lại hàng loạt các draft chưa duyệt/xuất thuộc một ô ma trận `row_index` → `200 DraftView[]` gồm các draft sinh lại thành công. Chạy song song tối đa `min(số slot LLM, AI_RAG_WORKERS / 2)` draft. Knowledge unit dựng một lần cho cả ô. Draft lỗi trở về trạng thái và nội dung trước đó (không kẹt ở `REGENERATE`); mọi draft đều lỗi → trả lỗi của draft đầu tiên (thường `503`). Web chờ tối đa 180 s. |
| `POST /classes/{class_id}/quiz/jobs/{job_id}/export-paper` | Giáo viên lớp ACTIVE | `{target_kind? ("ASSESSMENT"\|"PRACTICE"), title?, topic?, code?, paper_header?, duration_minutes?, draft_ids?, form_index?, idempotency_key?}` → gọi Learning `POST /internal/v1/exam-papers/import` tạo bản nháp đề thi đồng bộ (D1, B6/B7 fail-closed). Draft đã `EXPORTED` vào ngân hàng câu hỏi vẫn vào đề nhưng giữ `learning_item_id` cũ. **Đã đồng bộ `P0-7` (2026-12-13):** khi job có nhiều `form_index` (`parallel_forms > 1`), bắt buộc truyền `form_index` (1..20) hoặc `draft_ids` cùng một đề (`422 FORM_INDEX_REQUIRED`, `MIXED_PARALLEL_FORMS`, `FORM_INDEX_MISMATCH`, `FORM_INDEX_EMPTY`). |
| `POST /classes/{class_id}/quiz/items/{draft_id}/review` | Giáo viên lớp ACTIVE | `{decision: "accept"\|"edit"\|"reject"\|"regenerate", reason?, edited_item?}` → `200 {status}`. `edited_item.blocks` (nếu có) thay danh sách block: bảng phải hợp lệ, hình chỉ được giữ hoặc bỏ hình gốc (`edit_invalid_blocks`). |
| `POST /classes/{class_id}/quiz/items/{draft_id}/regenerate` | Giáo viên lớp ACTIVE | `{instruction?}` → sinh lại ngay slot ở trạng thái `REGENERATE` (`409` nếu khác trạng thái). |
| `POST /classes/{class_id}/quiz/items/{draft_id}/export` | Giáo viên lớp ACTIVE | Xuất draft đã duyệt sang Learning `POST /internal/v1/quiz-items/import` với `Idempotency-Key: draft_id`. |

**`item.blocks` (tuỳ chọn, mọi kiểu câu):** nội dung in kèm câu hỏi, chép từ evidence chứ không do model viết (rag DESIGN §9.5.5). Tối đa 3 phần tử, mỗi phần tử là một trong hai dạng:

- `{kind: "table", caption, headers[≤12], rows[≤50][…]}`;
- `{kind: "image", caption, document_id, document_version_id, block_id, page?}`. Hình chỉ là tham chiếu: Document phục vụ ảnh theo quyền hiện hành của người xem (luật hình ảnh, Learning API_CONTRACT).

Item không có block thì không có khóa `blocks` (shape cũ giữ nguyên). Draft view, `export`, `export-batch` và `export-paper` chuyển `blocks` sang Learning nguyên vẹn.

---

## 4. Internal API (`/internal/v1/...`) & Client phụ thuộc

### 4.1. Endpoints AI cung cấp

| Method & Path | Key xác thực | Hợp đồng tóm tắt |
|---|---|---|
| `PUT /internal/v1/document-versions/{document_version_id}/index` | `AI_INTERNAL_SERVICE_SECRET` | `{generation_id, expected_generation_id?, source_id, source_sha256}` → `204` sau khi kiểm tra bundle `AI_INDEX_ROOT/<generation_id>`. Xung đột/lỗi trả `409`. |
| `POST /internal/v1/document-versions/{document_version_id}/index/build` | `AI_INTERNAL_SERVICE_SECRET` | `{document_id, canonical_sha256?}` → `202`, header `X-Index-Build-Status: queued` (hoặc `skipped_unconfigured` khi thiếu cấu hình embedding). Chỉ ghi yêu cầu build (`indexed_document_versions.build_requested_at`, migration `0006`) vào PostgreSQL rồi trả ngay; ai-worker tải `/canonical`, dựng bundle corpus + BGE-M3 vào `AI_INDEX_ROOT` và công bố generation `READY`. Bản `READY` cũ vẫn phục vụ tới khi bản mới công bố; gọi lặp không sinh build trùng. Khi `AI_INLINE_QUIZ_EXECUTION=true` (không có ai-worker), API build sau khi đã trả response. |
| `POST /internal/v1/document-versions/{document_version_id}/index/failure` | `AI_INTERNAL_SERVICE_SECRET` | `{source_sha256}` → `204`; giữ nguyên bản `READY` trước đó. |
| `POST /internal/v1/document-versions/{document_version_id}/index/delete` *(ADR-002 · Planned Phase 1–2)* | `AI_INTERNAL_SERVICE_SECRET` | `204`; idempotent: đánh dấu run `DELETED`, xóa cache canonical/retriever và lên lịch dọn Qdrant points + S3 artifacts sau grace period khi nhận `document.deleted` từ Document. |
| `POST /internal/v1/document-versions/{document_version_id}/grant-invalidation` | `AI_INTERNAL_SERVICE_SECRET` | `204`; vô hiệu cache retriever của version. |
| `GET /internal/v1/telemetry/tutor` | `AI_INTERNAL_SERVICE_SECRET` | `200` snapshot `TutorTelemetry` tổng hợp không PII (K5). |
| `POST /internal/v1/classes/{class_id}/tutor/topic-summary` | `AI_ANALYTICS_SERVICE_SECRET` | **`DISABLED BY DEFAULT (`AI_LEGACY_TOPIC_SUMMARY_ENABLED=false` → `404`, `P0-6`, đã đồng bộ code 2026-12-13).`** Endpoint legacy nhận `{school_id, rows}` (`student_id + topic_id` từ caller ngoài) đã tắt mặc định để tuân thủ `F3`/`K5`. Phiên bản hậu MVP sẽ do AI tự gắn nhãn nội bộ và chỉ xuất số liệu đã gộp đạt `O6`. |
| `POST /internal/v1/explain-mistake` | `AI_INTERNAL_SERVICE_SECRET` | `{school_id, class_id, grade_level, question, student_choice, correct_answer, misconception, approved_explanation, pinned_evidence}` → `200 {explanation, evidence, fallback}`. Trả lời trong `AI_INTERNAL_DEADLINE_SECONDS` (mặc định `20 s`, nhỏ hơn timeout `25 s` của Learning); quá hạn thì `fallback: true` với lời giải thích đã duyệt. |
| `POST /internal/v1/assignment/grade-hint` | `AI_INTERNAL_SERVICE_SECRET` | `{school_id, class_id, assignment_title, instructions, submission_note}` → `200 {feedback, limitations}` (Rule `D5`: không sinh điểm số, `503` nếu llama tắt/bận, output chứa điểm hoặc quá `AI_INTERNAL_DEADLINE_SECONDS`). **Phạm vi MVP chốt 2026-12-13:** chỉ đọc đề bài + `submission_note` (nêu rõ giới hạn trên UI); đọc tệp PDF/ảnh thuộc hậu MVP sau chính sách `F1`. |

### 4.2. Upstream clients AI gọi sang Core, Document, Learning

- **Core:** `POST /internal/v1/auth/introspect`, `GET /api/v1/classes/{id}`, `GET /internal/v1/classes/{id}/access`.
- **Document:** `GET /internal/v1/classes/{class_id}/documents/active-grants?school_id={school_id}` (chấp nhận cả `ActiveGrantsResponse` từ `services/document` lẫn `GrantSnapshot` legacy, fail closed `503` khi sai `class_id`/`school_id`/trùng `source_id`; đọc `canonical_sha256` của từng item làm khoá cache canonical, nên mọi process kể cả ai-worker bỏ bản cũ khi Document công bố lại) và `POST {DOCUMENT_LOCATE_PATH}` (gửi kèm `projection_version` = `idp-canonical-projection-2`; Document trả `409` khi lệch, AI coi như không định vị được trang).
- **Learning:** `GET {LEARNING_ACTIVE_ASSESSMENT_PATH}?user_id=&school_id=` (`D6`), `POST {LEARNING_QUIZ_EXPORT_PATH}` (`Idempotency-Key`), `POST {LEARNING_BANK_COVERAGE_PATH}` (dedup & pre-flight), và `POST {LEARNING_EXAM_PAPER_IMPORT_PATH}` (`Idempotency-Key`).

### 4.3. Bổ sung hợp đồng theo lộ trình [ADR-002](../ADR-002.md) *(Planned Phase 2–4)*

- **Mã lỗi `429 QUOTA_EXCEEDED` (Phase 3):** Khi bật `AI_QUOTA_ENABLED=true` và vượt giới hạn `redis-quota` (Lua atomic fixed-window), API trả HTTP `429` theo Error Envelope kèm header `Retry-After`.
- **Mã lỗi `503` Circuit-Open (Phase 2–3):** Khi `ServingCircuitBreaker` mở mạch cho LLM/Embedding/Reranker (lỗi transport/5xx/429 sau retry, không tính `409` hủy lượt), request trả fail-closed `503` (hoặc rơi mềm theo policy của endpoint).
- **Observability endpoints (Phase 4):** `GET /metrics.prom` và `GET /alerts` (bảo vệ bằng `AI_INTERNAL_SERVICE_SECRET`, chỉ mở trên mạng nội bộ, không gắn PII/user/class/chat vào labels).
