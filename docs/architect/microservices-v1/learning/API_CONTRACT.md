# Learning Service — Hợp đồng API v1 (API_CONTRACT)

**Trạng thái:** `IMPLEMENTED L0–L4 — CODE GROUNDED (đã đồng bộ code 2026-12-13; migration 0006)` · **Cập nhật:** `2026-12-13` · **Mốc code:** `feat/rag-tutor-p1-p4-and-split-ux@98b88d3` (`services/learning/app/modules/*/router.py`, `schemas.py`).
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
| `GET /{practice_id}/editor` | teacher_read | — | Draft + `versionId` + câu hỏi + `available_sources` (grant hiện hành) |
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
| `POST /{practice_id}/attempts/{attempt_id}/check` | student | `{question_id, answer}` | Chấm ngay một câu → feedback + nguồn (đã mask theo grant). **Đã đồng bộ code 2026-12-13 (`P0-1`, `P0-2`, `P0-3`, `D6`):** khóa `D6` (`403 ASSESSMENT_LOCK_ACTIVE`, `explain-mistake` cũng bị khóa) khi đang có Assessment `IN_PROGRESS`; `short_essay` trả chế độ tự đối chiếu (`isCorrect: null`, `isSelfCheck: true`, `modelAnswer`, không lộ `rubric`); tôn trọng điểm bán phần (`tiered_2025`, `multiple_choice_partial`); cho phép thử lại và lưu riêng lần check đầu (`first_check_correct`, `first_check_score`, `check_count`) cho analytics. |
| `POST /{practice_id}/attempts/{attempt_id}/explain-mistake` | student | `{question_id}` | Chỉ câu đã check và sai (nếu không thì `409`). Trả `{explanation, citations, fallback}`. **Mục tiêu chốt 2026-12-13:** khóa khi đang có Assessment `IN_PROGRESS` (`D6`) và không áp dụng cho `short_essay` tự đối chiếu. |
| `POST /{practice_id}/attempts/{attempt_id}/finish` | student | — | `COMPLETED`, outbox `practice.attempt.completed` (chỉ tính điểm `%` theo thang điểm thực tế, loại `short_essay` tự đối chiếu, và xuất `first_check_correct` cho analytics). |
| `GET /{practice_id}/attempts/{attempt_id}/result` | own_history | — | Kết quả + lời giải (`model_answer` với `short_essay`; không bao giờ trả `grading_rubric`). |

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

`settings`: `{title, topic, code, opens_at, closes_at, duration_minutes, max_attempts, grading_policy: BEST|LATEST|AVERAGE, results_at, appeal_window_days, exam_format? ("STANDARD"|"THPT_2025"|"HYBRID"), paper_header?, sections[]?, question_groups[]?, matrix_snapshot[]?, scoring_rules?}`.
`Question`: `{id, type ("single_choice"|"multiple_choice"|"true_false"|"short_answer"|"short_essay"), prompt, points, key, model_answer?, options[{id,text,label}], statements[], explanation, rubric, reviewed, ai_proposed, manual_grading_required, accepted_answers[], tolerance, source, topic, section_key?, group_id?, cognitive_level?, answer_format? ("text"|"thpt_4char_numeric"), lock_option_order?}` (**đã đồng bộ code `P0-1` 2026-12-13:** tách `model_answer` hiển thị cho học sinh sau check/công bố khỏi `rubric` chỉ dành cho giáo viên).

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
| `POST /submissions/{submission_id}/grade-hint` | grader | — | Gợi ý từ AI, không phải điểm. AI tắt thì trả fallback. **Phạm vi MVP chốt 2026-12-13 (`D5`/`F1`):** chỉ đọc đề bài + `submission_note` (hiển thị giới hạn trên UI); đọc tệp PDF/ảnh chuyển hậu MVP. |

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
## 6b. Xuất đề thi LaTeX / PDF chuẩn THPT (`/api/v1/classes/{class_id}`)

| Method & path | Quyền | Body | Ghi chú |
|---|---|---|---|
| `POST /activities/{activity_id}/versions/{version_id}/exports` | teacher | `{form_codes[], seed?, template_id?, audience_mode ("TEACHER_FULL"\|"STUDENT_SAFE"), artifacts[], sort_by_difficulty?, header_override?}` | `201` tạo tác vụ xuất PDF/LaTeX (`ExamExportJob` trạng thái `QUEUED`). Yêu cầu 100% câu hỏi đã duyệt (D1) và lint LaTeX hợp lệ. `STUDENT_SAFE` ẩn mọi nguồn `TEACHER_LIBRARY`/thu hồi (B6/B7). |
| `GET /activities/{activity_id}/versions/{version_id}/exports` | teacher_read | — | Danh sách các job xuất PDF/LaTeX của phiên bản |
| `GET /exam-exports/{export_id}` | teacher_read | — | Trạng thái biên dịch (`QUEUED\|RUNNING\|COMPLETED\|FAILED`), `forms_manifest`, danh sách `files[]` và `compile_errors[]` |
| `GET /exam-exports/{export_id}/files/{file_id}` | teacher_read | — | Stream tệp PDF / `.tex.zip` (`Content-Disposition` UTF-8, `X-Content-Type-Options: nosniff`) |
| `POST /exam-exports/lint` | teacher | `{questions[], question_groups[]}` | Kiểm tra tĩnh cú pháp toán học `$...$` và danh sách lệnh LaTeX bị chặn (không gọi compiler) |

Danh sách lệnh/môi trường toán được phép và lệnh bị cấm nằm trong `app/modules/exam_export/latex_allowlist.json` (`latex-allowlist-1`). AI dùng bản sao giống từng byte (`services/rag/generation/contracts/latex_allowlist.json`) để kiểm câu khi sinh, nên câu AI đã duyệt không bị lint từ chối. Khi biên dịch, ký tự font không có glyph (XeLaTeX chỉ ghi "Missing character" và in khoảng trống) được trả về trong `compile_errors[]` kèm `question_id`, và job `FAILED` với `LATEX_COMPILE_FAILED`.

**Ký tự Unicode không bao giờ bị in trống.** Mọi văn bản đưa vào `.tex` (câu hỏi, lời giải, trích dẫn nguồn, tiêu đề, đáp án) đều đi qua cùng một bộ chuyển đổi, sau khi chuẩn hoá NFC:

- ký tự phông chữ chính (TeX Gyre Termes) có thì giữ nguyên;
- ký hiệu toán đã biết đổi thành lệnh LaTeX (`∈` → `\in`, `′` → `{}^{\prime}`, `ℝ` → `\mathbb{R}`);
- dãy chỉ số Unicode thành một nhóm (`x⁻¹` → `x^{-1}`, `CO₂` → `CO_{2}`);
- ký hiệu còn lại in bằng phông dự phòng Latin Modern Math (`\lumisymbol`, khai báo trong mọi template);
- trong công thức, chữ có dấu được đặt bằng phông chữ thường (`\mbox`); trong `\ce{…}` mũi tên Unicode đổi thành mũi tên ASCII của mhchem.

Độ phủ của từng phông **được đo thật**, không đoán: `exam_export/font_coverage.json` (U+00A0–U+2BFF). Đo lại khi đổi phông hoặc TeX Live:
`python -m app.modules.exam_export.font_coverage --write` trong image `learning-latex-worker`. Lỗi thiếu glyph ở bước biên dịch chỉ còn với chữ không phông nào có (CJK, emoji).

**Bảng và hình trong câu hỏi (`blocks`).** Câu hỏi (draft Assessment, snapshot Practice/Assessment, bank `body_json`) có thể mang `blocks` (tối đa 3 với câu AI, `ContentBlock` tối đa 10):

- `{kind: "table", caption, headers, rows}`;
- `{kind: "note", caption, text}`;
- `{kind: "image", caption, document_id, document_version_id, block_id, page?}`: tham chiếu hình của Document. Thiếu một trong ba mã thì `422`.
- `{kind: "variation_table" | "function_plot" | "chem_structure", id, schema_version: 1, origin, placement, computed, spec_hash, caption?, alt?, spec?, engine?}`: khối hình dạng Dual-Target Visual Block v1 (bảng biến thiên, đồ thị hàm số, cấu tạo hoá học). Hợp đồng dùng chung nằm ở `services/rag/visual/contract.py` và được sao **nguyên byte** sang `services/learning/app/modules/exam_export/visual_contract.py`. `placement` là `stem` / `option` / `solution`; `origin` là `ai_spec` / `teacher` / `teacher_manual`. Learning không có engine nên **không tính lại `computed`**: chỉ kiểm cấu trúc, giới hạn giá trị và `spec_hash` theo hợp đồng chung; giáo viên đã xác thực và đang phụ trách lớp được coi là bên gửi tin cậy (quyết định kỹ thuật 2026-12-15). Hình của bản nháp AI đã được AI dựng lại từ `spec` khi giáo viên sửa. `option_id?` (chỉ đi với `placement: "option"`) là id của phương án mà hình minh họa; câu hỏi chỉ được gắn hình vào phương án nó có và mỗi phương án tối đa một hình (`Question` → 422 khi sai; Luyện tập → `422 INVALID_VISUAL_OPTION`). Khi nhập câu AI, `option_id` dạng `answer:<i>` / `distractor:<i>` được đổi sang id `opt-N` sau khi xáo phương án (tham chiếu không trỏ tới phương án nào → 422); hình gắn phương án không tính vào giới hạn 3 khối của câu AI (thêm tối đa 5). `option_id` được giữ trong bản cho học sinh để hiển thị hình đúng phương án.

Learning kiểm mọi khối hình bằng `validate_visual_block(..., require_spec=False)` ở cả ba đường vào (`ContentBlock` khi lưu nháp, `item.blocks` của import AI, lint trước khi xuất). Sai `kind`, `schema_version`, `computed` hoặc `spec_hash` (và `spec` không khớp `spec_hash` nếu có) thì `422`, không tự sửa và không lưu. Khối `table` / `note` / `image` giữ nguyên hành vi; các trường của khối hình chỉ xuất hiện trên khối hình.

**Quy tắc `spec` và `solution` với học sinh.** `spec` và `engine` chỉ dành cho giáo viên (sửa lại hình). Mọi phản hồi cho học sinh (làm bài Assessment/Practice, kết quả đã công bố) và bản in `STUDENT_SAFE` đều đi qua `public_block(..., audience="student")`: cắt `spec` và `engine`, xoá hẳn khối có `placement == "solution"` và khối không còn hợp lệ, và bỏ khối có `kind` lạ. Giáo viên (soạn đề, chấm, xuất `TEACHER_FULL`) dùng `audience="teacher"` và nhận khối đầy đủ. Mặc định của mọi hàm là `student` (fail closed).

Khi xuất, chỉ `computed` được vẽ (không bao giờ `spec`): `variation_table` → `tkz-tab` (nhãn hàng theo `computed.fn`: `y'`/`y`, `f'(x)`/`f(x)`, `g'(x)`/`g(x)`; `computed.rows = ["sign"]` là bảng xét dấu: chỉ `\tkzTabLine`, không có hàng biến thiên), `function_plot` → `pgfplots` (toạ độ định dạng `:.4f`, tiệm cận nét đứt bằng `\draw[dashed]`, không dùng `expression`/`gnuplot`), `chem_structure` → `tikzpicture` dựng từ `atoms`/`bonds`. Khối `stem`/`option` in trong đề; hình có `option_id` in sau các khối khác, theo thứ tự nhãn và dưới nhãn phương án **của mã đề đó** (tra theo id gốc, nên vẫn đúng khi xáo phương án); khối `solution` chỉ in trong bản đáp án `TEACHER_FULL`. Khối lỗi khi dựng TeX chỉ thay bằng `alt` đã làm sạch, không làm hỏng cả đề. Gói `tikz`, `pgfplots`, `tkz-tab` chỉ được nạp khi tài liệu có khối hình. Tên tệp tài nguyên sinh ra là `fig-<sha256[:16]>.png` hoặc `.pdf`.

Học sinh nhận câu hỏi đã lọc block theo grant hiện hành. Block ảnh không được phép bị xoá hẳn, kể cả các mã tài liệu. Web tải ảnh qua Document `GET /api/v1/classes/{class_id}/documents/{document_id}/versions/{version_id}/figures/{block_id}` bằng token của chính người xem.

Khi tạo job xuất, Learning lấy PNG của các hình được phép qua Document internal `…/figures/{block_id}`. Hình thiếu, đã thu hồi hoặc Document lỗi thì bị bỏ qua, không làm hỏng job. PNG được lưu tạm trong blob store, worker ghi cạnh file `.tex` với tên sinh ra `fig-<sha256[:16]>.png` và in bằng `\includegraphics` (template có `graphicx`). Bản `.tex.zip` có kèm các file hình. Bản tạm bị xoá khi job kết thúc.

**Luật hình ảnh (đã chính thức hóa trong [BUSINESS_RULES.md](../../BUSINESS_RULES.md) — `B7`):** hình trong câu hỏi đi theo quyền hiện hành của tài liệu chứa nó.
- Học sinh và đề in `STUDENT_SAFE` chỉ thấy hình của tài liệu đang chia sẻ cho lớp (`CLASS_GRANT`).
- Hình từ thư viện riêng của giáo viên (`TEACHER_LIBRARY`) không bao giờ hiện cho học sinh. Đề in `TEACHER_FULL` được in hình thư viện của chính giáo viên tạo job.
- Thu hồi chia sẻ: hình biến mất khỏi câu hỏi và khỏi các bản in mới. PDF đã tạo trước đó giữ nguyên.
- Learning chỉ lưu **tham chiếu**, không lưu bản sao ảnh lâu dài.

---

## 7. Internal API

| Method & path | Xác thực | Request | Response |
|---|---|---|---|
| `GET /internal/v1/assessment-lock` | `X-Service-Key` = `LEARNING_INTERNAL_SERVICE_SECRET` | `?user_id=&school_id=` | `{user_id, school_id, active_official_assessment: bool, active_assessment_id?: uuid, active_assessment_title?: string}` (D6, lazy close trước khi trả; **đã đồng bộ code 2026-12-13** để AI/Web báo rõ tên bài kiểm tra đang khóa). |
| `POST /internal/v1/quiz-items/import` | như trên + `Idempotency-Key: <draft UUID>` | `{class_id, school_id, idempotency_key, item, level, generated_by, approved_by, edited_after_generation, provenance, sources[]}` | `201` (mới) / `200` (replay) `{class_id, school_id, idempotency_key, learning_item_id}`. `item.blocks` (bảng / tham chiếu hình, xem §6b) được kiểm và lưu vào `body_json.blocks`; block sai dạng thì `422`. |
| `POST /internal/v1/bank/coverage` | như trên | `{class_id, school_id, limit_recent_texts?}` | `{total_items, by_type, by_topic_type[], recent_texts[]}` (zero-LLM pre-flight & dedup cho AI) |
| `POST /internal/v1/exam-papers/import` | như trên + `Idempotency-Key` | `{class_id, school_id, idempotency_key, approved_by, target_kind, title, exam_format, sections[], matrix_snapshot[], items[]}` | `201`/`200` `{activity_id, version_id, target_kind, question_count, learning_item_ids[]}` |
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
| AI | `POST /internal/v1/explain-mistake`, `POST /internal/v1/assignment/grade-hint` (`AI_SERVICE_KEY`) | `AI_MODE=http`. Timeout riêng `LEARNING_AI_TIMEOUT_SECONDS` (mặc định `25 s`), không dùng `LEARNING_DEPENDENCY_TIMEOUT_SECONDS` (`3 s`) của các phụ thuộc khác: AI trả lời trong `20 s`, Web chờ hai thao tác này `30 s`. | Rơi mềm `fallback: true` |
