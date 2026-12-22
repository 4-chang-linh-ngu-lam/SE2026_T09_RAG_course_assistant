# AI Service — Hợp đồng API (API_CONTRACT)

**Phiên bản:** `0.1.0-IMPLEMENTED` · **Cập nhật:** `2026-12-23`
**Hợp đồng cấp service (chi tiết schema):** [services/ai/API_CONTRACT.md](../../../../services/ai/API_CONTRACT.md)  
**Tài liệu liên quan:** [DESIGN.md](DESIGN.md), [FOLDER_STRUCTURE.md](FOLDER_STRUCTURE.md), [Core API_CONTRACT](../core/API_CONTRACT.md), [Document API_CONTRACT](../document/API_CONTRACT.md), [Learning API_CONTRACT](../learning/API_CONTRACT.md).

---

## 1. Quy ước chung & Proxy Web

- **Base paths:**
  - Public API (trình duyệt đi qua Next.js allowlist proxy `/api/ai/v1/...`, tổng cộng 26 operations được kiểm tra chặt trong `apps/web/src/lib/api/ai-operations.ts` & `proxy.ts`): `/api/v1/...`, Bearer JWT từ Core (introspect tập trung qua Core `POST /internal/v1/auth/introspect` + `GET /internal/v1/classes/{id}/access`).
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
| `PUT /tutor/conversations/{conversation_id}` | Chủ hội thoại (`read_own_history`, `STUDENT`) | `{title}` (1–200 ký tự) → `200 ConversationSummary`. Fail-closed `404` nếu không thuộc chủ sở hữu. |
| `DELETE /tutor/conversations/{conversation_id}` | Chủ hội thoại (`read_own_history`, `STUDENT`) | `200 {"deleted": true}`. Hủy stream đang chạy (nếu có) và xóa vĩnh viễn hội thoại cùng toàn bộ tin nhắn (`ON DELETE CASCADE`). Fail-closed `404` với người dùng khác. |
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

| Method & Path | Caller / scope | Hợp đồng tóm tắt |
| `POST /internal/v1/ingestion-jobs` | Document Service JWT, `aud=ai`, `scope=ai:ingestion:submit`; Cloud Run IAM | `{local_job_id, document_id, version_id, file_url, file_headers}` cùng `Idempotency-Key == local_job_id` → `202` với remote `job_id` bền vững. URL phải cùng origin Document và trỏ đúng `/internal/v1/versions/{version_id}/file`; payload trùng trả lại cùng job, dùng lại key với payload khác trả `409`. |
| `GET /internal/v1/ingestion-jobs/{job_id}?local_job_id=...` | Document Service JWT, `aud=ai`, `scope=ai:ingestion:status`; Cloud Run IAM | Chỉ trả trạng thái cho đúng cặp remote/local job. AI worker tải file theo job scope, xác minh checksum, chạy IDP/OCR rồi lập chỉ mục; heartbeat, lease và run fencing bảo vệ retry/restart. |
|---|---|---|
| `PUT /internal/v1/document-versions/{document_version_id}/index` | `AI_INTERNAL_SERVICE_SECRET` | `{generation_id, expected_generation_id?, source_id, source_sha256}` → `204` sau khi kiểm tra bundle `AI_INDEX_ROOT/<generation_id>`. Xung đột/lỗi trả `409`. |
| `POST /internal/v1/document-versions/{document_version_id}/index/build` | Document Service JWT, `aud=ai`, `scope=ai:ingestion:submit`; Cloud Run IAM | `{document_id, canonical_sha256?}` → `202`, header `X-Index-Build-Status: queued` (hoặc `skipped_unconfigured`). Ghi yêu cầu build vào PostgreSQL; ai-worker dựng generation `READY`. Bản `READY` cũ phục vụ đến khi bản mới được công bố; gọi lặp không tạo yêu cầu trùng. |
| `POST /internal/v1/document-versions/{document_version_id}/index/failure` | `AI_INTERNAL_SERVICE_SECRET` | `{source_sha256}` → `204`; giữ nguyên bản `READY` trước đó. |
| `POST /internal/v1/idp-ocr/page?language=...&psm=...&output_format=hocr\|tsv\|text` | `AI_INTERNAL_SERVICE_SECRET` | Raw PNG/JPEG bytes → định dạng OCR được chọn; chỉ gọi OCR external khi backend và shared budget gates bật, không fallback local. |
| `POST /internal/v1/document-versions/{document_version_id}/grant-invalidation` | Document Service JWT, `aud=ai`, `scope=ai:ingestion:submit`; Cloud Run IAM | `204`; vô hiệu cache retriever, canonical source text và term-stat của version; grant vẫn được xác minh ở Document. |
| `GET /internal/v1/telemetry/tutor` | `AI_INTERNAL_SERVICE_SECRET` | `200` snapshot `TutorTelemetry` tổng hợp không PII (K5). |
| `POST /internal/v1/classes/{class_id}/tutor/topic-summary` | `AI_ANALYTICS_SERVICE_SECRET` | **`DISABLED BY DEFAULT (`AI_LEGACY_TOPIC_SUMMARY_ENABLED=false` → `404`, `P0-6`, đã đồng bộ code 2026-12-13).`** Endpoint legacy nhận `{school_id, rows}` (`student_id + topic_id` từ caller ngoài) đã tắt mặc định để tuân thủ `F3`/`K5`. Phiên bản hậu MVP sẽ do AI tự gắn nhãn nội bộ và chỉ xuất số liệu đã gộp đạt `O6`. |
| `POST /internal/v1/explain-mistake` | `AI_INTERNAL_SERVICE_SECRET` | `{school_id, class_id, grade_level, question, student_choice, correct_answer, misconception, approved_explanation, pinned_evidence}` → `200 {explanation, evidence, fallback}`. Trả lời trong `AI_INTERNAL_DEADLINE_SECONDS` (mặc định `20 s`, nhỏ hơn timeout `25 s` của Learning); quá hạn thì `fallback: true` với lời giải thích đã duyệt. |
| `POST /internal/v1/assignment/grade-hint` | `AI_INTERNAL_SERVICE_SECRET` | `{school_id, class_id, assignment_title, instructions, submission_note}` → `200 {feedback, limitations}` (Rule `D5`: không sinh điểm số, `503` nếu llama tắt/bận, output chứa điểm hoặc quá `AI_INTERNAL_DEADLINE_SECONDS`). **Phạm vi MVP chốt 2026-12-13:** chỉ đọc đề bài + `submission_note` (nêu rõ giới hạn trên UI); đọc tệp PDF/ảnh thuộc hậu MVP sau chính sách `F1`. |

### 4.2. Upstream clients AI gọi sang Core, Document, Learning

- **Core:** `POST /internal/v1/auth/introspect`, `GET /api/v1/classes/{id}`, `GET /internal/v1/classes/{id}/access`.
- **Document:** `GET /internal/v1/classes/{class_id}/documents/active-grants?school_id={school_id}` (chấp nhận cả `ActiveGrantsResponse` từ `services/document` lẫn `GrantSnapshot` legacy, fail closed `503` khi sai `class_id`/`school_id`/trùng `source_id`; đọc `canonical_sha256` của từng item làm khoá cache canonical, nên mọi process kể cả ai-worker bỏ bản cũ khi Document công bố lại) và `POST {DOCUMENT_LOCATE_PATH}` (gửi kèm `projection_version` = `idp-canonical-projection-2`; Document trả `409` khi lệch, AI coi như không định vị được trang).
- **Learning:** `GET {LEARNING_ACTIVE_ASSESSMENT_PATH}?user_id=&school_id=` (`D6`), `POST {LEARNING_QUIZ_EXPORT_PATH}` (`Idempotency-Key`), `POST {LEARNING_BANK_COVERAGE_PATH}` (dedup & pre-flight), và `POST {LEARNING_EXAM_PAPER_IMPORT_PATH}` (`Idempotency-Key`).
