# Learning Service — Hợp đồng API v1 (API_CONTRACT)

**Trạng thái:** `IMPLEMENTED L0–L4 — CODE GROUNDED` · **Cập nhật:** `2026-11-29` · **Mốc code:** `feat/rag-tutor-p1-p4-and-split-ux@98b88d3` (`services/learning/app/modules/*/router.py`, `schemas.py`).
Xem [DESIGN](DESIGN.md) cho quyền, máy trạng thái, quy tắc chấm. Xem [EVENT_CONTRACT](EVENT_CONTRACT.md) cho sự kiện. Thay đổi endpoint, schema hay quyền phải cập nhật file này và test trong cùng PR (Quy tắc 3 AGENTS).

---

## 0. Quy ước chung

- **Base:** Learning lắng nghe `:8003`. Web gọi qua BFF `/api/learning/v1/*` (`apps/web/src/lib/api/learning-operations.ts`), BFF chuyển sang `/api/v1/*`.
- **Xác thực:** `Authorization: Bearer <access token Core>`. Learning tự verify HS256 rồi xác nhận phiên qua Core `/api/v1/users/me`. Internal dùng `X-Service-Key`.
- **Quyền:** cột "Quyền" dùng tên helper ở [DESIGN §3.1](DESIGN.md#31-hai-lớp-kiểm-tra-commonauthpy-commonaccesspy): `teacher` = `require_active_teacher`, `primary` = `require_primary_teacher`, `teacher_read` = `require_class_teacher_read`, `student` = `require_active_student`, `own_history` = `require_own_history`, `grader` = `require_grade_submitted_work`, `reader` = `require_class_reader`.
- **Optimistic concurrency:** `expected_revision` (phiên bản đề, assignment) và `expected_grade_version` (điểm). Lệch thì `409 REVISION_CONFLICT` / `GRADE_VERSION_CONFLICT`.
- **Idempotency:** thao tác nộp mang `operation_id` (UUID) trong body. Header `Idempotency-Key`, nếu gửi, phải bằng `operation_id`, nếu không thì `400`. Retry cùng ID trả lại cùng kết quả. Cùng ID khác payload thì `409 IDEMPOTENCY_PAYLOAD_MISMATCH`.
- **Thời gian:** ISO-8601 UTC. Response làm bài có `server_now` để client đếm ngược.
- **Phân trang** (internal): `limit`, `cursor`.
- **Lỗi:** `{ "error": { "code", "message", "correlation_id", "details" } }`. Tài nguyên khác trường hoặc lớp thì `404`. Core lỗi thì `503`.

---

## 1. Health

| Method & path | Response |
|---|---|
| `GET /health/live` | `200` |
| `GET /health/ready` | `200` khi DB sẵn sàng, nếu không thì `503` |

---

## 2. Ngân hàng và hoạt động chung

| Method & path | Quyền | Mô tả |
|---|---|---|
| `GET /api/v1/classes/{class_id}/activities` | teacher_read | Danh sách Practice/Assessment/Assignment của lớp kèm trạng thái version |
| `GET /api/v1/classes/{class_id}/question-bank` | teacher_read | Câu hỏi đã duyệt của lớp (có key, chỉ giáo viên) |

---

## 3. L1 — Practice (`/api/v1/classes/{class_id}/practices`)

### 3.1 Giáo viên

| Method & path | Quyền | Body | Ghi chú |
|---|---|---|---|
| `POST /practices` | teacher | `{title, topic}` | `201` tạo activity + version 1 `DRAFT` |
| `GET /{practice_id}/editor` | teacher_read | — | Draft + câu hỏi + `available_sources` (grant hiện hành) |
| `PUT /{practice_id}/draft` | teacher | `{expected_revision, title, topic, questions[]}` | Lưu nháp |
| `POST /{practice_id}/items/attach` | teacher | `{expected_revision, learning_item_ids[]}` | Gắn câu từ ngân hàng |
| `POST /{practice_id}/questions/{question_id}/review` | teacher | `{expected_revision, approved}` | Duyệt từng câu |
| `POST /{practice_id}/publish` | teacher | `{expected_revision}` | Cần 100% câu reviewed (D1), nếu không thì `422` |
| `POST /{practice_id}/versions` | teacher | — | `201` tạo DRAFT V+1 từ bản PUBLISHED |

### 3.2 Học sinh

| Method & path | Quyền | Body | Ghi chú |
|---|---|---|---|
| `GET /practices` | own_history | — | Practice đã công bố + lịch sử lượt |
| `POST /{practice_id}/attempts` | student | `{intent}` | `201` ghim version, trả câu hỏi **không key** |
| `GET /{practice_id}/attempts/{attempt_id}` | own_history | — | |
| `PUT /{practice_id}/attempts/{attempt_id}/draft` | student | `{answers, current_question_index}` | Lưu nháp |
| `POST /{practice_id}/attempts/{attempt_id}/check` | student | `{question_id, answer}` | Chấm ngay một câu → feedback + nguồn (đã mask theo grant) |
| `POST /{practice_id}/attempts/{attempt_id}/explain-mistake` | student | `{question_id}` | Chỉ câu đã check và sai (nếu không thì `409`). Trả `{explanation, citations, fallback}`. |
| `POST /{practice_id}/attempts/{attempt_id}/finish` | student | — | `COMPLETED`, outbox `practice.attempt.completed` |
| `GET /{practice_id}/attempts/{attempt_id}/result` | own_history | — | Kết quả + lời giải |

Dạng `answer`: `{singleChoiceValue}` | `{multipleChoiceValues: []}` | `{trueFalseValues: {stmt_id: bool}}` | `{shortAnswerValue}` (hoặc `{value}` chung).

---

## 4. L2 — Assessment (`/api/v1/classes/{class_id}/assessments`)

### 4.1 Giáo viên

| Method & path | Quyền | Body | Ghi chú |
|---|---|---|---|
| `POST ""` | teacher | — | `201` tạo draft |
| `GET /{assessment_id}/draft` | teacher_read | — | Draft + `available_sources` + `can_approve` (= PRIMARY) |
| `PUT /{assessment_id}/draft` | teacher | `{expected_revision, settings, questions[]}` | |
| `POST /{assessment_id}/questions/{question_id}/review` | teacher | `{expected_revision}` | |
| `POST /{assessment_id}/propose` | teacher | `{expected_revision}` | → `PENDING_APPROVAL`. `422 INVALID_WINDOW` / `NO_QUESTIONS` / `UNREVIEWED_QUESTIONS`. |
| `POST /{assessment_id}/decision` | **primary** | `{expected_revision, decision: APPROVE\|REJECT, reason}` | APPROVE → `PUBLISHED`, bản cũ → `SUPERSEDED` |
| `POST /{assessment_id}/versions` | teacher | — | `201` DRAFT V+1 |

`settings`: `{title, topic, code, opens_at, closes_at, duration_minutes, max_attempts, grading_policy: BEST|LATEST|AVERAGE, results_at, appeal_window_days}`.
`Question`: `{id, type, prompt, points, key, options[{id,text,label}], statements[], explanation, rubric, reviewed, ai_proposed, manual_grading_required, accepted_answers[], tolerance, source, topic}`.

### 4.2 Học sinh

| Method & path | Quyền | Body | Ghi chú |
|---|---|---|---|
| `GET ""` | student | — | Assessment đã công bố + trạng thái lượt |
| `GET /{assessment_id}` | student | — | Chi tiết công khai (không key) |
| `POST /{assessment_id}/attempts` | student | — | `201` `{attempt, ends_at, server_now, questions}`. `409 ASSESSMENT_NOT_OPEN` / `ATTEMPT_LIMIT_REACHED`. |
| `GET /{assessment_id}/attempts/{attempt_id}` | student (hoặc own_history khi đã chuyển lớp) | — | Lazy close nếu hết giờ |
| `PUT /{assessment_id}/attempts/{attempt_id}/answers` | như trên | `{expected_revision, answers: [{question_id, value}]}` | ACK `saved_revision` mới. Hết giờ → đóng `AUTO_SUBMITTED`. |
| `POST /{assessment_id}/attempts/{attempt_id}/submit` | như trên | `{expected_revision, operation_id}` | Trả `AssessmentReceipt`, idempotent |
| `GET /{assessment_id}/attempts/{attempt_id}/reconcile` | như trên | `?operation_id=` | Biên nhận nếu đã nộp, nếu không thì trạng thái hiện tại |
| `GET /{assessment_id}/attempts/{attempt_id}/result` | own_history | — | Chỉ sau `release-results` |

```jsonc
// AssessmentReceipt
{ "id", "class_id", "assessment_id", "attempt_id", "version_id", "version_number",
  "reason": "MANUAL|TIMEOUT", "submitted_at", "saved_answer_count", "total_question_count",
  "saved_revision", "result_released": false }
```

---

## 5. L3 — Assignment (`/api/v1/classes/{class_id}/assignments`)

| Method & path | Quyền | Body | Ghi chú |
|---|---|---|---|
| `POST ""` | teacher | — | `201` tạo draft |
| `PUT /{assignment_id}/draft` | teacher | `{expected_revision, title, topic, instructions, due_at, policy, source, publish, appeal_window_days}` | `publish=true` công bố luôn + đồng bộ deadline |
| `PUT /{assignment_id}/recipients` | teacher | `{expected_revision, student_ids[]}` | `204` |
| `GET /{assignment_id}/recipients` | teacher_read | — | Chế độ tự động / chỉ định / rỗng |
| `POST /{assignment_id}/due-overrides` | teacher | `{student_id?, new_due_at, reason}` | `201`. `student_id` null = cả lớp. |
| `GET ""` | teacher_read hoặc reader (học sinh) | — | Học sinh chỉ thấy bài mình được giao |
| `GET /{assignment_id}` | teacher_read hoặc reader | — | Học sinh: trạng thái nộp, hạn hiệu lực, nguồn `CLASS_GRANT` |
| `POST /{assignment_id}/uploads` | student | multipart `file`, `expected_revision` | `201 {upload_id, …}`. `413` / `422 INVALID_UPLOAD_FILE`. |
| `POST /{assignment_id}/submissions` | student | `{expected_revision, upload_id, operation_id, note}` | `201`. `409 SUBMISSION_LIMIT_REACHED` / `RESUBMISSION_CLOSED` / `LATE_SUBMISSION_NOT_ALLOWED`, `403 NOT_IN_AUDIENCE`. |
| `GET /{assignment_id}/submissions/reconcile` | own_history | `?operation_id=` | |
| `GET /{assignment_id}/submissions/{submission_id}/grading` | grader | — | Đề ghim version + bài của học sinh được chọn |

`policy` (`AssignmentPolicy`): `{max_versions, allow_late, late_until, resubmit_until, graded_version: LATEST|FIRST, max_bytes, accepted_types, new_enrollment, appeal_window_days, max_score}`.

| Method & path (prefix `/api/v1`) | Quyền | Body | Ghi chú |
|---|---|---|---|
| `GET /submissions/{submission_id}/files/{file_id}` | own_history (chủ bài) hoặc grader | — | Stream file |
| `POST /submissions/{submission_id}/grade` | grader | `{expected_grade_version, score, feedback}` | Chỉ bản `is_graded_version` |
| `POST /submissions/{submission_id}/grade-hint` | grader | — | Gợi ý từ AI, không phải điểm. AI tắt thì trả fallback. |

---

## 6. L4 — Chấm, công bố, sửa điểm, M4, phúc khảo (prefix `/api/v1`)

| Method & path | Quyền | Body | Ghi chú |
|---|---|---|---|
| `GET /classes/{class_id}/grading` | teacher_read | — | Hàng chờ chấm + trạng thái công bố/phúc khảo |
| `GET /classes/{class_id}/assessments/{assessment_id}/attempts/{attempt_id}/grading` | teacher_read | — | Bài làm theo version đã nộp + evidence hiện hành |
| `POST /classes/{class_id}/assessments/{assessment_id}/attempts/{attempt_id}/grade` | grader | `{expected_grade_version, scores: {qid: n}, feedback}` | Chấm câu manual |
| `POST /classes/{class_id}/assessments/{assessment_id}/release-results` | **primary** | `{reason}` | Công bố các lượt đã tới `results_at` |
| `POST /grades/{grade_id}/revisions` | grader, hoặc ADMIN + `X-Admin-Reason` | `{expected_grade_version, scores?, total_score?, feedback, reason, appeal_id?}` | `201 PROPOSED`. Chỉ với grade đã công bố. |
| `POST /grade-revisions/{revision_id}/decision` | **primary**, hoặc ADMIN + `X-Admin-Reason` | `{decision: APPROVE\|REJECT, reason, expected_grade_version}` | `403 SELF_APPROVAL_FORBIDDEN` |
| `POST /classes/{class_id}/activity-versions/{version_id}/scoring-adjustments` | teacher | `{question_id, action: VOID_QUESTION\|GRANT_FULL_CREDIT\|ACCEPT_ADDITIONAL_KEY, payload, reason}` | `201 PROPOSED` |
| `POST /scoring-adjustments/{adjustment_id}/decision` | **primary** | `{decision, reason}` | APPROVE → chấm lại mọi attempt của version |
| `POST /classes/{class_id}/appeals` | own_history | `{target_type, target_id, question_id?, reason}` | `201 OPEN`. `403 APPEAL_WINDOW_EXPIRED`. |
| `POST /classes/{class_id}/appeals/{appeal_id}/resolve` | grader | `{resolution_note, linked_revision_id?}` | → `RESOLVED` |
| `GET /history/results/{result_id}` | own_history | — | Kết quả + lịch sử revision đã duyệt + phúc khảo |

---

## 6a. Analytics

| Method & path | Quyền | Response | Ghi chú |
|---|---|---|---|
| `GET /classes/{class_id}/analytics` | Lecturer được Core xác nhận `analytics_view` | aggregate lớp, roster ACTIVE, hoạt động và topic evidence | Không suy đoán completion khi thiếu assigned-student snapshot; không trả điểm chưa công bố |
| `GET /classes/{class_id}/analytics/students/{student_id}` | Lecturer được phân công + Student thuộc roster ACTIVE từ Core | evidence cá nhân đã công bố/luyện tập và topic evidence | Learning kiểm tra roster hiện hành ở Core cho từng request |
| `GET /classes/{class_id}/analytics/me` | Student có `read_own_history` | evidence của chính Student | Không nhận student ID từ caller |
| `GET /classes/{class_id}/recommendations/me` | Student có `read_own_history` | recommendation theo topic/source | Cửa sổ 30 ngày; PRACTICE và OFFICIAL tách riêng; cần ít nhất 3 Question ID distinct; câu hỏi lặp dùng lượt hoàn tất mới nhất |
| `GET /analytics/school` | Admin đang hoạt động trong school hiện hành | số lớp, số lượt, trung bình điểm và evidence status | Learning dùng bearer của Admin để lấy danh sách lớp qua Core; response không chứa class ID hay dữ liệu cá nhân. Dedicated Core Service-JWT class-ID contract remains NOT IMPLEMENTED |

Mọi thời gian lọc phải có timezone và `from_at <= as_of`. Evidence chính thức chỉ lấy từ grade đã công bố; luyện tập được trả riêng theo Rule D8.

---

## 7. Internal API

| Method & path | Xác thực | Request | Response |
|---|---|---|---|
| `GET /internal/v1/assessment-lock` | `X-Service-Key` = `LEARNING_INTERNAL_SERVICE_SECRET` | `?user_id=&school_id=` | `{user_id, school_id, active_official_assessment: bool}` (D6, lazy close trước khi trả) |
| `POST /internal/v1/quiz-items/import` | như trên + `Idempotency-Key: <draft UUID>` | `{class_id, school_id, idempotency_key, item, level, generated_by, approved_by, edited_after_generation, provenance, sources[]}` | `201` (mới) / `200` (replay) `{class_id, school_id, idempotency_key, learning_item_id}` |
| `GET /internal/v1/classes/{class_id}/grades/confirmed` | `X-Service-Key` = `LEARNING_ANALYTICS_SERVICE_SECRET` | `?school_id=&since_version=0&limit&cursor` | Điểm đã công bố, theo `grade_version` (đối soát cho Learner Intelligence) |

Người gọi `assessment-lock` và `quiz-items/import` là `services/ai/app/integrations/learning_client.py` (`LEARNING_ACTIVE_ASSESSMENT_PATH`, `LEARNING_QUIZ_EXPORT_PATH`).

---

## 8. Learning gọi ra ngoài

| Đích | Endpoint | Khi nào | Lỗi |
|---|---|---|---|
| Core | `GET /api/v1/users/me` (Bearer) | Mỗi request | `401/503` |
| Core | `GET /api/v1/classes/{id}` (Bearer) | Lấy meta lớp (tên, khối) | `503` |
| Core | `GET /api/v1/classes/{id}/members`; `/classes` (Bearer) | Roster ACTIVE và danh sách lớp trong school hiện hành | Fail closed `401/403/404/503` |
| Core | `GET /internal/v1/classes/{id}/access?user_id=&action=` (`CORE_SERVICE_KEY`) | Mỗi thao tác theo lớp. Action: `participate_current_class`, `read_class_content`, `read_own_history`, `analytics_view`, `grade_submitted_work`. | Fail closed `503` |
| Core | `PUT /internal/v1/calendar/learning-deadlines` | Worker, event `calendar.deadline.upsert` | Retry backoff |
| Core | `POST /internal/v1/notifications/learning-events` | Worker, 10 loại notification | Retry backoff |
| Document | `GET /internal/v1/classes/{id}/documents/active-grants?school_id=[&owner_user_id=]` (`DOCUMENT_SERVICE_KEY`) | Hiện nguồn, import câu AI. `DOCUMENT_MODE ∈ {disabled, http, local_dev}`. | Lỗi thì che nguồn |
| AI | `POST /internal/v1/explain-mistake`, `POST /internal/v1/assignment/grade-hint` (`AI_SERVICE_KEY`) | `AI_MODE=http` | Rơi mềm `fallback: true` |
