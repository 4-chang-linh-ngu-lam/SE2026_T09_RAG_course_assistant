# AI Service — Hợp đồng API (API_CONTRACT)

**Phiên bản:** `0.1.0-IMPLEMENTED` · **Cập nhật:** `2026-11-22`  
**Hợp đồng cấp service (chi tiết schema):** [services/ai/API_CONTRACT.md](../../../../services/ai/API_CONTRACT.md)  
**Tài liệu liên quan:** [DESIGN.md](DESIGN.md), [FOLDER_STRUCTURE.md](FOLDER_STRUCTURE.md), [Core API_CONTRACT](../core/API_CONTRACT.md), [Document API_CONTRACT](../document/API_CONTRACT.md), [Learning API_CONTRACT](../learning/API_CONTRACT.md).

---

## 1. Quy ước chung & Proxy Web

- **Base paths:**
  - Public API (trình duyệt đi qua Next.js allowlist proxy `/api/ai/v1/...`, tổng cộng 15 operations được kiểm tra chặt trong `apps/web/src/lib/api/ai-operations.ts` & `proxy.ts`): `/api/v1/...`, Bearer JWT từ Core (kiểm tra live qua Core `GET /api/v1/users/me` + `GET /internal/v1/classes/{id}/access`).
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
| `GET /tutor/conversations/{conversation_id}/messages` | Chủ hội thoại (`read_own_history`) | Danh sách tin nhắn mới nhất theo thứ tự thời gian. **Tự động đối chiếu Document `active-grants` để che quote/location nếu nguồn bị thu hồi (`masked: true`).** |
| `POST /tutor/conversations/{conversation_id}/messages` | Chủ hội thoại (`use_ai_tutor` + D6 `false` + lớp ACTIVE) | `{operation?: "ASK"\|"CHECK"\|"HINT"\|"REVEAL", mode?, text?, retry_of_message_id?}` → `200 text/event-stream` (`event: start`, `event: message` ở `COMPLETED\|STOPPED\|FAILED`). Kiểm tra lại grant/session trước khi phát. |
| `POST /tutor/conversations/{conversation_id}/messages/{message_id}/stop` | Chủ hội thoại | `200 {"stopped": bool}` chuyển lượt đang `STREAMING` sang `STOPPED` và báo hủy producer. |
| `GET /classes/{class_id}/tutor/config` | Giáo viên lớp ACTIVE (`participate_current_class`) | Trả `allow_general_knowledge`, `hint_reveal_after`, `allow_solution_reveal`, `guidance_level`, `max_answer_words`, `version` (`null` nếu mặc định). |
| `PUT /classes/{class_id}/tutor/config` | Giáo viên lớp ACTIVE | Kèm `expected_version` (`null` khi tạo mới, `409` nếu xung đột phiên bản) → `200` cấu hình mới. |

### 3.2. Sinh câu hỏi AI (`Quiz`)

| Method & Path | Quyền | Request / Response chính |
|---|---|---|
| `POST /classes/{class_id}/quiz/proposals` | Giáo viên lớp ACTIVE (`participate_current_class`) | `{scope, total (<=100), purpose?, subject?, language?, options?, focus_topic?}` → `200` ma trận đề xuất P1 (`section`, `type`, `level`, `count`). |
| `GET /classes/{class_id}/quiz/jobs` | Giáo viên lớp ACTIVE | Danh sách job sinh câu hỏi của lớp (`limit` 1..50). |
| `POST /classes/{class_id}/quiz/jobs` | Giáo viên lớp ACTIVE | `{scope, matrix, purpose?, focus_topic?}` → `202 {id, status: "QUEUED"}`. `focus_topic` (chuỗi ≤ 300 ký tự, tuỳ chọn) là phần giáo viên muốn chú trọng. Hệ thống ưu tiên đoạn nguồn và fact liên quan nhưng không vượt `scope` hoặc `matrix.section`; quá 300 ký tự trả `422`. |
| `GET /classes/{class_id}/quiz/jobs/{job_id}` | Giáo viên lớp ACTIVE | Trạng thái & tiến độ (`QUEUED\|RUNNING\|COMPLETED\|FAILED`). |
| `GET /classes/{class_id}/quiz/jobs/{job_id}/items` | Giáo viên lớp ACTIVE | Danh sách slot draft; đặt `item: null` khi nguồn của slot mất quyền grant. |
| `POST /classes/{class_id}/quiz/items/{draft_id}/review` | Giáo viên lớp ACTIVE | `{decision: "accept"\|"edit"\|"reject"\|"regenerate", reason?, edited_item?}` → `200 {status}`. |
| `POST /classes/{class_id}/quiz/items/{draft_id}/regenerate` | Giáo viên lớp ACTIVE | Sinh lại ngay slot ở trạng thái `REGENERATE` (`409` nếu khác trạng thái). |
| `POST /classes/{class_id}/quiz/items/{draft_id}/export` | Giáo viên lớp ACTIVE | Xuất draft đã duyệt sang Learning `POST /internal/v1/quiz-items/import` với `Idempotency-Key: draft_id`. Lỗi tạm thời giữ `EXPORT_PENDING` và trả `503`. Mỗi lần thử lại, worker xác minh phân công của người duyệt và quyền tài liệu. Draft mất quyền chuyển sang `BLOCKED`. |

---

## 4. Internal API (`/internal/v1/...`) & Client phụ thuộc

### 4.1. Endpoints AI cung cấp

| Method & Path | Key xác thực | Hợp đồng tóm tắt |
|---|---|---|
| `PUT /internal/v1/document-versions/{document_version_id}/index` | `AI_INTERNAL_SERVICE_SECRET` | `{generation_id, expected_generation_id?, source_id, source_sha256}` → `204` sau khi kiểm tra bundle `AI_INDEX_ROOT/<generation_id>`. Xung đột/lỗi trả `409`. |
| `POST /internal/v1/document-versions/{document_version_id}/index/build` | `AI_INTERNAL_SERVICE_SECRET` | `{document_id, canonical_sha256?}` → `204`; tải `/canonical` từ Document, dựng bundle corpus + BGE-M3 embedding vào `AI_INDEX_ROOT` (nếu đã cấu hình) và công bố generation `READY` (`409`/`503` nếu lỗi). Khi thiếu cấu hình embedding, lưu việc chờ dựng vào PostgreSQL trước khi xác nhận Document. |
| `POST /internal/v1/document-versions/{document_version_id}/index/failure` | `AI_INTERNAL_SERVICE_SECRET` | `{source_sha256}` → `204`; giữ nguyên bản `READY` trước đó. |
| `POST /internal/v1/document-versions/{document_version_id}/grant-invalidation` | `AI_INTERNAL_SERVICE_SECRET` | `204`; vô hiệu cache retriever của version. |
| `POST /internal/v1/idp-ocr/page?language=...&psm=...&output_format=hocr\|tsv\|text` | `AI_INTERNAL_SERVICE_SECRET` | Raw PNG/JPEG bytes → định dạng OCR được chọn; chỉ gọi OCR external khi backend và shared budget gates bật, không fallback local. |
| `POST /internal/v1/classes/{class_id}/tutor/topic-summary` | `AI_ANALYTICS_SERVICE_SECRET` | `{school_id, rows}` → tổng hợp ẩn danh `topic_id` (ẩn nhóm `< 5` học sinh phân biệt). |
| `POST /internal/v1/explain-mistake` | `AI_INTERNAL_SERVICE_SECRET` | `{school_id, class_id, grade_level, question, student_choice, correct_answer, misconception, approved_explanation, pinned_evidence}` → `200 {explanation, evidence, fallback}`. |
| `POST /internal/v1/assignment/grade-hint` | `AI_INTERNAL_SERVICE_SECRET` | `{school_id, class_id, assignment_title, instructions, submission_note}` → `200 {feedback, limitations}` (Rule `D5`: không sinh điểm số, `503` nếu llama tắt/bận hoặc output chứa điểm). |

### 4.2. Upstream clients AI gọi sang Core, Document, Learning

- **Core:** `GET /api/v1/users/me`, `GET /api/v1/classes/{id}`, `GET /internal/v1/classes/{id}/access`.
- **Document:** `GET /internal/v1/classes/{class_id}/documents/active-grants?school_id={school_id}` (chấp nhận cả `ActiveGrantsResponse` từ `services/document` lẫn `GrantSnapshot` legacy, fail closed `503` khi sai `class_id`/`school_id`/trùng `source_id`) và `POST {DOCUMENT_LOCATE_PATH}`.
- **Learning:** `GET {LEARNING_ACTIVE_ASSESSMENT_PATH}?user_id=&school_id=` (`D6`) và `POST {LEARNING_QUIZ_EXPORT_PATH}` (`Idempotency-Key`).
