# Learning Service — Thiết kế chi tiết (DESIGN)

**Mã tài liệu:** `LUMI-LLD-LE-001` · **Trạng thái:** `IMPLEMENTED L0–L4 — CODE GROUNDED (QAS-05 chưa đo; đã đồng bộ code quyết định 2026-12-13)` · **Cập nhật:** `2026-12-13`
**Owner chính:** Phụ trách Service Learning (`TASK-019`)
**Nguồn chuẩn:** [BUSINESS_RULES.md](../../BUSINESS_RULES.md) (`D0–D8`, `I1–I7`, `L3`, `L4`, `M1–M4`, `O3–O5`, `B7`, `H4`, `K5`), [ADR-001](../ADR-001.md), [ARCHITECTURE.md](../ARCHITECTURE.md), [QUALITY_ATTRIBUTES.md](../QUALITY_ATTRIBUTES.md) (`QAS-01`, `QAS-03`, `QAS-05`).
**Tài liệu đi kèm:** [API_CONTRACT](API_CONTRACT.md) · [EVENT_CONTRACT](EVENT_CONTRACT.md) · [FOLDER_STRUCTURE](FOLDER_STRUCTURE.md) · [AI DESIGN](../ai/DESIGN.md) · [Document DESIGN](../document/DESIGN.md).

> **Mốc code:** `services/learning` không có trên nhánh `feat/rag-ai-core-web` (thư mục bị ignore, chỉ còn cache). Tài liệu mô tả code ở nhánh `feat/rag-tutor-p1-p4-and-split-ux`, commit `98b88d3` (2026-11-29). Bản này thay bản `PROPOSED` ngày 2026-11-21. Tài liệu không đặt Business Rule mới. Các lựa chọn mặc định chưa được Product chốt nằm ở §11.

---

## 1. Phạm vi và ranh giới

### 1.1 Learning sở hữu

| Miền | Bảng |
|---|---|
| Ngân hàng câu hỏi đã duyệt của lớp (thủ công + nhập từ AI) | `question_items` |
| Hoạt động và phiên bản đề bất biến (Practice / Assessment / Assignment) | `activities`, `activity_versions`, `activity_audience`, `due_overrides` |
| Luyện tập, tách khỏi điểm chính thức (**D3, D8**) | `practice_attempts`, `practice_answers` |
| Kiểm tra chính thức (**D4, D6, I1–I4**) | `assessment_attempts`, `attempt_answers` |
| Bài tập nộp file (**D5, I5, M3, O5**) | `assignment_uploads`, `assignment_submissions` |
| Điểm chính thức, sửa điểm, phúc khảo, điều chỉnh câu sai (**I6, I7, M4**) | `grades`, `grade_revisions`, `appeals`, `scoring_adjustments` |
| Hạ tầng | `idempotency_records`, `outbox_events`, `audit_events` |

Learning là **nguồn chính thức** của deadline (Core Calendar chỉ hiển thị bản chiếu, **L3**) và của trạng thái "đang làm Assessment chính thức" (**D6**).

### 1.2 Learning không sở hữu

- Sinh câu hỏi và RAG: thuộc **AI**. AI đẩy câu đã được giáo viên duyệt vào Learning qua internal import. Learning không gọi LLM để sinh đề.
- Tài liệu và quyền nguồn: thuộc **Document**. Learning lưu `source_ref` và kiểm `active-grants` trước khi hiện nguồn cho học sinh (**B7, H4**).
- User, lớp, roster, phân công giáo viên, lịch, thông báo: thuộc **Core**. Không SQL hay FK sang schema `core`.
- Mastery và Recommendation: thuộc Learner Intelligence (G5, chưa triển khai). Learning chỉ ghi sự kiện và mở endpoint đối soát.

### 1.3 Stack và process

- Python 3.12, FastAPI (`python -m app`, cổng **8003**), SQLAlchemy 2, Alembic (schema `learning`, 4 migration), PostgreSQL 16, `httpx` (async), `PyJWT`, `pydantic-settings`.
- **Worker** `python -m app.background_worker`: sweeper tự nộp bài hết giờ, relay outbox deadline và notification sang Core, dọn file upload hết hạn. Chu kỳ `SWEEPER_INTERVAL_SECONDS` (mặc định 10 s).
- Compose riêng (`services/learning/compose.yaml`): `migrate` → `learning` (`127.0.0.1:${LEARNING_PORT:-8003}`) + `learning-worker`, healthcheck `/health/ready`.
- Lưu file: `LocalFsBlobStore` dưới `BLOB_STORAGE_DIR`.

```mermaid
flowchart LR
  W[Web BFF /api/learning/v1] -->|Bearer| L[Learning :8003]
  L -->|GET /api/v1/users/me<br/>GET /api/v1/classes/:id<br/>GET /internal/v1/classes/:id/access| C[Core]
  L -->|GET active-grants| D[Document]
  L -->|explain-mistake, grade-hint| A[AI]
  A -->|assessment-lock D6, quiz-items/import| L
  LW[learning-worker] -->|PUT calendar/learning-deadlines<br/>POST notifications/learning-events| C
  L --> DB[(PostgreSQL schema learning)]
  LW --> DB
  L --> BL[(BLOB_STORAGE_DIR)]
  LI[Learner Intelligence G5] -. GET grades/confirmed .-> L
```

---

## 2. Mô hình dữ liệu

Mọi PK là UUID, mọi thời gian là `TIMESTAMPTZ` UTC. `school_id`, `class_id`, `student_id`, `*_by` là ID opaque của Core. FK chỉ có trong nội bộ schema `learning`.

| Migration | Bảng |
|---|---|
| `0001_initialize_learning_schema` | `idempotency_records`, `outbox_events`, `audit_events`, `question_items`, `activities`, `activity_versions`, `practice_attempts`, `practice_answers` |
| `0002_assessment_attempts` | `assessment_attempts`, `attempt_answers` |
| `0003_assignments_uploads` | `activity_audience`, `due_overrides`, `assignment_uploads`, `assignment_submissions` |
| `0004_grades_appeals_adjustments` | `grades`, `scoring_adjustments`, `grade_revisions`, `appeals` |

### 2.1 Nội dung và phiên bản

| Bảng | Cột chính | Bất biến |
|---|---|---|
| `question_items` | `type`, `prompt`, `body_json` (options/statements, **không đáp án**), `key_json` (đáp án), `explanation`, `rubric`, `topic`, `default_points`, `source_ref_json`, `origin ∈ {MANUAL, AI}`, `ai_draft_id`, `ai_provenance_json`, `edited_after_generation`, `reviewed_by/at`, `created_by` | `UNIQUE(ai_draft_id)`: một draft AI chỉ nhập một lần |
| `activities` | `kind ∈ {PRACTICE, ASSESSMENT, ASSIGNMENT}`, `code`, `title`, `topic`, `instructions`, `current_version_id` (bản PUBLISHED), `draft_version_id` (bản đang soạn) | |
| `activity_versions` | `version_number`, `status ∈ {DRAFT, PENDING_APPROVAL, PUBLISHED, SUPERSEDED, CLOSED}`, `revision` (optimistic lock), `content_snapshot_json` (câu hỏi + `points`, `reviewed`, `source`, key), `content_sha256`, `settings_json`, `deadline_version`, `proposed_*`, `approved_*`, `rejection_reason`, `published_*` | `UNIQUE(activity_id, version_number)`. **Bản PUBLISHED không bao giờ bị sửa** (I4, O3). Sửa thì tạo version mới. |
| `activity_audience` | PK `(activity_id, student_id)`, `assigned` | Không có dòng nào thì áp dụng cả lớp |
| `due_overrides` | `student_id` (NULL = cả lớp), `new_due_at`, `reason`, `applies_to_future_only` | Gia hạn chỉ cho lần nộp tương lai (O5) |

### 2.2 Làm bài

| Bảng | Cột chính | Ràng buộc |
|---|---|---|
| `practice_attempts` | `activity_version_id` (ghim), `student_id`, `attempt_number`, `status ∈ {IN_PROGRESS, COMPLETED}`, `current_question_index`, `correct_count`, `total_count`, `score_percentage` | Không bao giờ tạo `grades` (D8) |
| `practice_answers` | `question_id`, `answer_json`, `is_checked`, `is_correct`, `feedback_json` | `UNIQUE(attempt_id, question_id)` |
| `assessment_attempts` | `activity_version_id` (ghim), `student_id`, `student_name`, `attempt_number`, `status ∈ {IN_PROGRESS, SUBMITTED, AUTO_SUBMITTED, GRADED, RELEASED}`, `started_at`, `ends_at`, `submitted_at`, `saved_revision`, `submit_operation_id`, `submit_reason ∈ {MANUAL, TIMEOUT}`, `receipt_json`, `results_released_*` | `UNIQUE(activity_id, student_id, attempt_number)`, `UNIQUE(submit_operation_id)`. Hai index một phần `WHERE status='IN_PROGRESS'`: `(school_id, student_id)` cho D6 và `(ends_at)` cho sweeper. |
| `attempt_answers` | `question_id`, `answer_json`, `saved_revision` | `UNIQUE(attempt_id, question_id)` |
| `assignment_uploads` | `blob_ref`, `file_name`, `mime_type`, `file_size_bytes`, `file_sha256`, `expires_at` | Upload tạm, worker dọn khi hết hạn và chưa được nộp |
| `assignment_submissions` | `submission_number`, `assignment_revision`, `upload_id`, `blob_ref`, file meta, `note`, `operation_id`, `is_late`, `is_graded_version`, `submitted_at` | `UNIQUE(activity_id, student_id, submission_number)`, `UNIQUE(operation_id)` |

### 2.3 Điểm

| Bảng | Cột chính | Ràng buộc |
|---|---|---|
| `grades` | `target_type ∈ {ASSESSMENT_ATTEMPT, ASSIGNMENT_SUBMISSION}`, `target_id`, `student_id`, `effective_revision_id`, `effective_version`, `is_released`, `released_at` | `UNIQUE(target_type, target_id)`. **Không có Practice.** |
| `grade_revisions` | `version`, `base_version`, `scores_by_question_json`, `total_score`, `max_score` (mặc định 10), `feedback`, `status ∈ {PROPOSED, APPROVED, REJECTED}`, `change_kind ∈ {INITIAL_AUTO, INITIAL_TEACHER, CORRECTION_PROPOSAL, SCORING_ADJUSTMENT, ADMIN_EXCEPTION}`, `reason`, `appeal_id`, `proposed_by(_name)`, `decided_by(_name)`, `decision_reason`, `adjustment_id` | `UNIQUE(grade_id, version)`. Lịch sử bất biến. |
| `appeals` | `target_type`, `target_id`, `question_id`, `student_id`, `reason`, `status ∈ {OPEN, PROPOSED, RESOLVED}`, `resolution_note`, `resolved_*` | |
| `scoring_adjustments` | `activity_version_id`, `question_id`, `action ∈ {VOID_QUESTION, GRANT_FULL_CREDIT, ACCEPT_ADDITIONAL_KEY}`, `payload_json`, `reason`, `status ∈ {PROPOSED, APPROVED, REJECTED}`, `proposed_by`, `decided_*`, `decision_reason` | Không sửa `activity_versions` (M4) |

### 2.4 Hạ tầng

- `idempotency_records(scope_key PK, request_hash, status_code, response_body_json, expires_at)`: cùng key khác payload thì `409 IDEMPOTENCY_PAYLOAD_MISMATCH`.
- `outbox_events(event_type, aggregate_type, aggregate_id, aggregate_version, payload_json, status PENDING|SENT, retry_count, next_retry_at, sent_at)`: xem [EVENT_CONTRACT](EVENT_CONTRACT.md).
- `audit_events(correlation_id, school_id, class_id, actor_id, actor_roles_json, action, target_type, target_id, reason_code, metadata_json)`: chỉ ID, phiên bản, mã lý do, điểm trước/sau. **Không** ghi bài làm (K5).

---

## 3. Xác thực và quyền

### 3.1 Hai lớp kiểm tra (`common/auth.py`, `common/access.py`)

1. **Token:** Learning tự verify JWT HS256 bằng `CORE_JWT_SECRET` (claims bắt buộc `sub`, `roles`, `session_version`, `exp`, `iat`; `exp > iat`). Sau đó gọi Core `GET /api/v1/users/me` để xác nhận phiên còn sống, `status == ACTIVE` và `id == sub`. Thiếu secret thì `503`, sai token thì `401`.
2. **Quyền lớp:** Core `GET /internal/v1/classes/{id}/access?user_id=&action=` (`X-Service-Key: CORE_SERVICE_KEY`). Learning kiểm `(class_id, user_id, action)` trong response khớp với request. Lỗi mạng hoặc response sai dạng thì **`503` (fail closed)**. Không cache quyết định.

| Helper | Vai trò | Core action | Điều kiện thêm | Lỗi |
|---|---|---|---|---|
| `require_active_teacher` | `LECTURER` | `participate_current_class` | Lớp `ACTIVE`, có `teaching_role` (PRIMARY/ASSISTING) | Lớp ARCHIVED → `409 CLASS_ARCHIVED`. Không thấy lớp → `404`. |
| `require_primary_teacher` | `LECTURER` | như trên | `teaching_role == PRIMARY` | `403 PRIMARY_APPROVAL_REQUIRED` |
| `require_class_teacher_read` | `LECTURER` | `read_class_content` | có `teaching_role` (đọc được cả lớp ARCHIVED) | `403/404` |
| `require_active_student` | `STUDENT` | `participate_current_class` | Lớp `ACTIVE`, **không** có `teaching_role` | `409 CLASS_ARCHIVED` / `403` |
| `require_class_reader` | bất kỳ | `read_class_content` | | |
| `require_own_history` | `STUDENT` | `read_own_history` | Bản ghi phải của chính học sinh (kiểm ở service) | |
| `require_grade_submitted_work` | `LECTURER` | `grade_submitted_work` | có `teaching_role` | `409 CLASS_ARCHIVED` (xem LD-05) |
| `require_admin_reason` | `ADMIN` có `school_id` | — | Header `X-Admin-Reason` thuộc `ADMIN_REASON_CODES` | `400 ADMIN_REASON_REQUIRED` |

Mọi truy vấn còn lọc thêm theo `school_id` của actor (`school_scope`). Tài nguyên khác trường hoặc khác lớp thì `404`.

### 3.2 Service-to-service

| Header | Secret | Dùng cho |
|---|---|---|
| `X-Service-Key` | `LEARNING_INTERNAL_SERVICE_SECRET` | AI gọi `assessment-lock`, `quiz-items/import` |
| `X-Service-Key` | `LEARNING_ANALYTICS_SERVICE_SECRET` | Learner Intelligence gọi `grades/confirmed` |

Hai secret khác nhau, so sánh thời gian hằng. Chưa cấu hình thì `503`.

---

## 4. Máy trạng thái

### 4.1 Phiên bản hoạt động

```mermaid
stateDiagram-v2
  [*] --> DRAFT: create / POST .../versions (V+1)
  DRAFT --> PUBLISHED: Practice publish (100% câu reviewed, D1)
  DRAFT --> PUBLISHED: Assignment save draft với publish=true
  DRAFT --> PENDING_APPROVAL: Assessment propose (có câu, đã review hết, cửa sổ hợp lệ)
  PENDING_APPROVAL --> PUBLISHED: PRIMARY APPROVE
  PENDING_APPROVAL --> DRAFT: PRIMARY REJECT (reason)
  PUBLISHED --> SUPERSEDED: bản V+1 được công bố
```

- Mỗi lần lưu, review hoặc chuyển trạng thái tăng `revision`. Client phải gửi `expected_revision`, sai thì `409 REVISION_CONFLICT`.
- Khi công bố: tính `content_sha256` (snapshot + settings), `deadline_version = previous + 1`, đặt `current_version_id`, xóa `draft_version_id`, ghi outbox `activity.version.published` (+ `calendar.deadline.upsert` với Assessment/Assignment).
- Attempt và submission **ghim** `activity_version_id`. Công bố bản mới không đổi bài đang làm hay đã nộp.
- `CLOSED` có trong enum nhưng hiện chưa có endpoint đóng hoạt động.

### 4.2 Lượt kiểm tra

```mermaid
stateDiagram-v2
  [*] --> IN_PROGRESS: start (ghim version, ends_at = min(now+duration, closes_at))
  IN_PROGRESS --> SUBMITTED: submit(operation_id) — MANUAL
  IN_PROGRESS --> AUTO_SUBMITTED: hết ends_at — sweeper hoặc lazy close (TIMEOUT)
  SUBMITTED --> GRADED: auto-grade (+ GV chấm câu manual)
  AUTO_SUBMITTED --> GRADED
  GRADED --> RELEASED: PRIMARY release-results sau results_at
```

### 4.3 Điểm và phúc khảo

```mermaid
stateDiagram-v2
  [*] --> APPROVED: chấm lần đầu (INITIAL_AUTO / INITIAL_TEACHER)
  [*] --> PROPOSED: sửa điểm đã công bố (CORRECTION_PROPOSAL / ADMIN_EXCEPTION) / M4 (SCORING_ADJUSTMENT)
  PROPOSED --> APPROVED: PRIMARY (≠ người đề xuất) → effective_version+1
  PROPOSED --> REJECTED: PRIMARY từ chối
```

Phúc khảo: `OPEN` (học sinh gửi trong cửa sổ) → `PROPOSED` (giáo viên tạo revision gắn `appeal_id`) → `RESOLVED` (`resolution_note`, tùy chọn `linked_revision_id`).

---

## 5. L1 — Practice và ngân hàng câu hỏi

1. **Nhập câu từ AI** (`POST /internal/v1/quiz-items/import`, `Idempotency-Key = draft_id`). Header phải trùng `body.idempotency_key`. Learning làm giàu `sources[]` bằng `active-grants` (gắn `document_id`, `document_version_id`, `access_scope`) khi Document khả dụng. `normalize_ai_item_to_bank` đổi `true_false_4` thành `true_false`, chuẩn hóa key, tolerance và cờ chấm tay. Ghi `question_items` với `origin=AI`, `reviewed_by = approved_by`. Trùng `ai_draft_id` thì trả `200` cùng `learning_item_id` (replay).
2. **Soạn:** tạo Practice, lưu nháp (câu hỏi inline), gắn câu từ ngân hàng (`items/attach`), duyệt từng câu (`questions/{qid}/review`). **Publish chỉ khi 100% câu `reviewed`** (D1). Ghi outbox `activity.version.published` và notification `PRACTICE_PUBLISHED`.
3. **Làm bài:** `start` ghim version và trả câu hỏi đã qua `strip_answer_keys` (không key, không rubric). `draft` lưu nháp. `check` chấm ngay một câu và lưu `feedback_json` (D3). `finish` chuyển `COMPLETED`, tính `correct_count/total_count/score_percentage`, ghi outbox `practice.attempt.completed`. **Không ghi `grades`** (D8).
4. **"Vì sao mình sai?"** (`.../explain-mistake`): chỉ cho câu **đã check và sai**, nếu không thì `409`. Nếu câu có `sourceRef`, kiểm grant hiện hành. Nguồn bị thu hồi thì trả ngay giải thích của giáo viên (`fallback: true`) và không gửi evidence. Gọi AI `POST /internal/v1/explain-mistake` với `school_id, class_id, grade_level, question, student_choice, correct_answer, misconception, approved_explanation, pinned_evidence`, **không có `student_id`**. AI tắt (`AI_MODE=disabled`) hoặc lỗi thì rơi mềm về `approved_explanation` (QAS-01).

> **Đã đồng bộ code 2026-12-13 cho Practice (`services/learning`, migration `0006_practice_model_answer`):**
> - **`short_essay` (P0-1, D2/D3):** Đã tách cột/trường `model_answer` (đáp án mẫu để học sinh tự đối chiếu) khỏi `grading_rubric`/`rubric` (chỉ giáo viên xem). Trong Practice, câu `short_essay` chạy chế độ **tự đối chiếu** (`is_correct=None, is_self_check=True, score=None, modelAnswer`), không chấm đúng/sai, không tính vào `score_percentage` hoặc điểm yếu `E3`, và không bao giờ trả `rubric` về cho học sinh (kể cả Practice lẫn Assessment đã công bố).
> - **Điểm bán phần (P0-2, D3/E1):** `check` và `finish` tôn trọng `scoring_rules` (`tiered_2025` cho `true_false` 4 ý và `multiple_choice_partial`) kèm `score`/`maxScore`.
> - **Lưu lần check đầu cho Analytics (P0-3, E3/J2/D8):** Đã lưu `check_count`, `first_check_correct`, `first_check_score` trong `PracticeAnswer`; `practice.attempt.completed` chỉ phát kết quả lần check đầu (và loại `short_essay`) trong khi vẫn cho học sinh thử lại.
> - **Khóa D6 trong Practice:** Khi học sinh đang có Assessment chính thức `IN_PROGRESS`, chặn luôn `check` và `explain-mistake` trong Practice kèm tên bài thi đang khóa.

---

## 6. L2 — Assessment chính thức

- **Settings:** `title, topic, code, opens_at, closes_at, duration_minutes, max_attempts, grading_policy ∈ {BEST, LATEST, AVERAGE}, results_at, appeal_window_days`. `opens_at < closes_at`, nếu không thì `422 INVALID_WINDOW`.
- **Duyệt (D7):** ASSISTING hoặc PRIMARY `propose`, chỉ PRIMARY `decision` (APPROVE/REJECT + reason). Ghi audit `ASSESSMENT_PUBLISH_*`, notification `ASSESSMENT_APPROVAL_PENDING` / `ASSESSMENT_APPROVAL_REJECTED`. *Quyết định **LD-09** đã chốt `DECIDED (2026-12-13)`: cho phép PRIMARY tự duyệt công bố Assessment do chính mình đề xuất kèm audit log bắt buộc; ASSISTING vẫn không được tự phê duyệt (**M2**).*
- **Bắt đầu:** trong `[opens_at, closes_at)`, chưa có lượt `IN_PROGRESS`, còn lượt (`max_attempts`). Nếu không thì `409 ASSESSMENT_NOT_OPEN` / `ATTEMPT_LIMIT_REACHED`. Server tính `ends_at = min(now + duration, closes_at)` và mọi response trả kèm `server_now` (I1).
- **Lưu có ACK:** `PUT .../answers {expected_revision, answers[]}` khóa hàng attempt. Quá `ends_at` thì đóng `AUTO_SUBMITTED` trước rồi trả trạng thái. Sai revision thì `409 REVISION_CONFLICT`. Đúng thì `saved_revision += 1`.
- **Nộp idempotent (QAS-03):** `POST .../submit {expected_revision, operation_id}` (header `Idempotency-Key` nếu có phải trùng `operation_id`). `UNIQUE(submit_operation_id)` + khóa hàng: retry cùng `operation_id` trả lại **cùng biên nhận**. `operation_id` khác hoặc payload lệch thì `409 IDEMPOTENCY_PAYLOAD_MISMATCH`. Mất mạng thì gọi `GET .../reconcile?operation_id=` để lấy biên nhận hoặc trạng thái hiện tại.
- **Biên nhận** `AssessmentReceipt`: `id, class_id, assessment_id, attempt_id, version_id, version_number, reason (MANUAL|TIMEOUT), submitted_at, saved_answer_count, total_question_count, saved_revision, result_released`.
- **Tự nộp hai lớp (I2):** (1) sweeper `FOR UPDATE SKIP LOCKED` trên `ends_at <= now`; (2) lazy close ở mọi đọc, lưu, nộp và D6. Chỉ chấm trên các câu **đã ACK**.
- **Chấm:** auto-grade khi đóng (`record_initial_grade`, `INITIAL_AUTO`). Câu `short_answer` có `manual_grading_required` trong Assessment thì để `score = None` và đưa vào hàng chờ chấm (D4). Giáo viên chấm qua `POST .../attempts/{id}/grade`.
- **Công bố kết quả:** PRIMARY `release-results {reason}` chỉ công bố attempt có `results_at` (hoặc `closes_at`) ≤ now và grade chưa công bố. Đặt `is_released`, ghi notification `ASSESSMENT_RESULT_RELEASED` cho từng học sinh. Học sinh chỉ xem `result` sau khi đã công bố.
- **D6:** `GET /internal/v1/assessment-lock?user_id&school_id` lazy close các lượt hết giờ của học sinh, rồi trả `active_official_assessment = EXISTS(IN_PROGRESS AND ends_at > now)` kèm `active_assessment_id` và `active_assessment_title`. AI fail closed khi Learning lỗi (LD-06). **Đã đồng bộ code `DECIDED (2026-12-13)`:** khóa toàn bộ trợ giúp AI tích hợp gồm tạo/gửi lượt Tutor mới, **đọc lịch sử hội thoại Tutor cũ**, và **Practice `check` / `explain-mistake`**.
- **Hình trong câu hỏi:** `blocks` kiểu `image` là tham chiếu hình Document. `_public_question` (Assessment) và đường làm bài Practice lọc block bằng `grading_engine.visible_blocks` theo grant hiện hành, giống cách `mask_current_source` che nguồn. Xuất đề: `exam_export.service.prepare_export_figures` lấy PNG lúc tạo job (`STUDENT_SAFE` chỉ dùng `CLASS_GRANT`; `TEACHER_FULL` dùng thêm thư viện của giáo viên), và worker xoá bản tạm sau job. **Luật hình ảnh (đã chính thức hóa tại [BUSINESS_RULES.md](../../BUSINESS_RULES.md) — `B7`):** hình trong câu hỏi đi theo quyền hiện hành của tài liệu chứa nó. Học sinh và đề in `STUDENT_SAFE` chỉ thấy hình của tài liệu đang chia sẻ cho lớp (`CLASS_GRANT`). Hình từ thư viện riêng của giáo viên (`TEACHER_LIBRARY`) không bao giờ hiện cho học sinh. Đề in `TEACHER_FULL` được in hình thư viện của chính giáo viên tạo job. Thu hồi chia sẻ: hình biến mất khỏi câu hỏi và khỏi các bản in mới. PDF đã tạo trước đó giữ nguyên. Learning chỉ lưu **tham chiếu**, không lưu bản sao ảnh lâu dài.
- **Chuyển lớp khi đang làm (LD-01):** nếu học sinh mất `participate_current_class` nhưng còn `read_own_history` trên lớp ACTIVE, hành vi theo `TRANSFER_PENDING_ATTEMPT_POLICY`: `allow_finish_until_ends_at` (mặc định, cho làm tiếp tới `ends_at`) hoặc `auto_submit_on_transfer` (đóng ngay).

---

## 7. L3 — Assignment

- **Policy** (`AssignmentPolicy`): `max_versions`, `allow_late`, `late_until`, `resubmit_until`, `graded_version ∈ {LATEST, FIRST}`, `max_bytes`, `accepted_types`, `new_enrollment`, `appeal_window_days`, `max_score`. Lưu nháp với `publish=true` thì công bố luôn (không qua PRIMARY) và ghi deadline sang Core.
- **Người nhận:** `PUT .../recipients {expected_revision, student_ids}` ghi `activity_audience`. Học sinh ngoài danh sách nhận `403 NOT_IN_AUDIENCE`.
- **Hai bước nộp:**
  1. `POST .../uploads` (multipart): `validate_upload` kiểm đuôi ↔ MIME ↔ magic bytes (PDF, DOCX, PPTX, ZIP, PNG, JPEG, TXT, MD), làm sạch tên file, giới hạn `min(policy.max_bytes, ASSIGNMENT_MAX_UPLOAD_BYTES = 25 MiB)` (vượt → `413`). Lưu blob kèm SHA-256 và trả `upload_id`.
  2. `POST .../submissions {expected_revision, upload_id, operation_id, note}`: kiểm audience, `max_versions` (`SUBMISSION_LIMIT_REACHED`), `resubmit_until` (`RESUBMISSION_CLOSED`), hạn hiệu lực (ưu tiên `due_overrides`) và `allow_late` / `late_until` (`LATE_SUBMISSION_NOT_ALLOWED`). Đặt `is_late` **nhưng không tự trừ điểm** (LD-03). `is_graded_version` theo `LATEST`/`FIRST`. Idempotent theo `UNIQUE(operation_id)`, có `GET .../submissions/reconcile`.
- **Gia hạn (O5):** `POST .../due-overrides {student_id?, new_due_at, reason}` tạo override và tăng `deadline_version`. Gia hạn cả lớp đẩy `calendar.deadline.upsert`, gia hạn riêng ghi `assignment.deadline.extended` (giữ trong Learning) và notification `ASSIGNMENT_DEADLINE_EXTENDED` cho học sinh. Không sửa bài đã nộp hay số lượt đã dùng.
- **Tải file:** `GET /submissions/{id}/files/{file_id}` cho chủ bài (`read_own_history`) hoặc giáo viên (`grade_submitted_work`).
- **Chấm (D5):** `POST /submissions/{id}/grade {expected_grade_version, score, feedback}` chỉ trên bản `is_graded_version` (`409 NOT_GRADED_VERSION`), ghi notification `ASSIGNMENT_GRADED`. `POST .../grade-hint` gọi AI `/internal/v1/assignment/grade-hint`: chỉ là gợi ý phản hồi, AI không quyết định điểm. **Phạm vi MVP chốt 2026-12-13:** chỉ đọc đề bài (`assignment_title`, `instructions`) + ghi chú nộp bài (`submission_note`) và hiển thị giới hạn rõ trên UI/tài liệu; mở rộng đọc tệp PDF/ảnh bài nộp chuyển hậu MVP sau khi chốt chính sách xử lý dữ liệu người chưa thành niên (**F1**).
- **Tài liệu tham khảo của bài tập** chỉ nhận nguồn `CLASS_GRANT`, không nhận `TEACHER_LIBRARY` (B7).

---

## 8. L4 — Sửa điểm, M4, phúc khảo, nhiều lượt

- **Điểm hiệu lực nhiều lượt (I3):** `compute_effective_assessment_score` lấy các revision `APPROVED` (chỉ bản đã công bố khi phục vụ học sinh) theo `grading_policy`: `BEST` (max), `LATEST` (lượt cuối), `AVERAGE` (trung bình).
- **Sửa điểm đã công bố (I6):** `POST /grades/{id}/revisions {expected_grade_version, scores|total_score, feedback, reason, appeal_id?}` chỉ khi grade đã công bố (nếu chưa thì `409`). Quyền `grade_submitted_work`, hoặc ADMIN với `X-Admin-Reason` (`ADMIN_EXCEPTION`). Tạo revision `PROPOSED` và notification `GRADE_PROPOSAL_PENDING`.
- **Duyệt:** `POST /grade-revisions/{id}/decision {decision, reason, expected_grade_version}` cần PRIMARY (hoặc ADMIN có lý do). **Người đề xuất không được tự duyệt** (`403 SELF_APPROVAL_FORBIDDEN`). Kiểm `expected_grade_version` và `base_version` (`409 GRADE_VERSION_CONFLICT`). APPROVE thì `effective_version + 1`, outbox `grade.revision.confirmed` (nếu đã công bố) và notification `GRADE_REVISION_APPROVED`. **Quy tắc lớp 1 giáo viên (chốt 2026-12-13, `I6`):** giữ nguyên `SELF_APPROVAL_FORBIDDEN`; với lớp chỉ có một giáo viên chính (không có đồng giáo viên duyệt thay), yêu cầu sửa điểm đã công bố bắt buộc chuyển qua luồng `ADMIN_EXCEPTION` (`X-Admin-Reason` + audit log).
- **Câu hỏi sai sau công bố (M4):** `POST /classes/{cid}/activity-versions/{vid}/scoring-adjustments {question_id, action, payload, reason}`:
  - `VOID_QUESTION`: loại câu khỏi tổng điểm (giảm điểm tối đa).
  - `GRANT_FULL_CREDIT`: mọi học sinh được trọn điểm câu đó.
  - `ACCEPT_ADDITIONAL_KEY`: chấp nhận thêm đáp án (payload bắt buộc, sai thì `422`).

  PRIMARY duyệt `POST /scoring-adjustments/{id}/decision`. Khi APPROVE, mọi attempt của version đó được chấm lại và mỗi attempt có một revision `SCORING_ADJUSTMENT`. Bản đã công bố thì phát `grade.revision.confirmed`. **Phiên bản đề không bị sửa.**
- **Phúc khảo (I7, O4, M1):** học sinh `POST /classes/{cid}/appeals {target_type, target_id, question_id?, reason}` với quyền `read_own_history` (dùng được cả sau chuyển lớp hoặc archive). Chỉ trong cửa sổ `appeal_window_days` của activity (hoặc mặc định `DEFAULT_APPEAL_WINDOW_DAYS = 7`) tính từ lúc công bố, quá hạn thì `403 APPEAL_WINDOW_EXPIRED`. Mỗi câu chỉ có một appeal chưa `RESOLVED`. Ghi notification `APPEAL_CREATED`. Giáo viên (`grade_submitted_work`) `resolve {resolution_note, linked_revision_id?}` → `RESOLVED`, notification `APPEAL_RESOLVED`.
- **Lịch sử:** `GET /history/results/{result_id}` (học sinh) trả kết quả, lịch sử revision đã duyệt và trạng thái phúc khảo.

---

## 9. Quy tắc chấm (`bank/grading_engine.py`)

| Loại | Mặc định trong code | Tùy chọn (`settings.scoring_rules`) |
|---|---|---|
| `single_choice` | Đúng thì trọn điểm, sai thì 0 | — |
| `multiple_choice` | All-or-nothing (đúng đủ tập) | `multiple_choice_partial`: `max(0, (đúng − sai)/|key|) × điểm` |
| `true_false` (`true_false_4` từ AI được chuẩn hóa) | 4 mệnh đề, `true_false_mode = tiered_2025`: 0/1/2/3/4 ý đúng → 0 / 0.1 / 0.25 / 0.5 / 1.0 × điểm | `true_false_scale` tùy biến. Khác 4 mệnh đề thì tỉ lệ tuyến tính. |
| `short_answer` | So với `expectedAnswer` + tối đa 5 `acceptedAnswers`. Số so theo tolerance (mặc định `1e-6`, có tolerance tương đối) qua bộ parse an toàn, **không `eval`**. Chữ so sau chuẩn hóa. | `manual_grading_required` trong Assessment thì chuyển giáo viên chấm. Không khớp và không có đáp án mẫu trong Assessment thì cũng chấm tay. |
| `short_essay` | **Đã đồng bộ code 2026-12-13 (`D2`, `D3`, `P0-1`):** Assessment luôn đặt `score = None` (`requires_manual_grading = True`), giáo viên chấm tay bằng `rubric` (kết quả công bố hiển thị `explanation`/`model_answer`, không lộ `rubric`). Practice chạy chế độ **tự đối chiếu** bằng `model_answer` (`is_correct = None, is_self_check = True`, không tính vào `%`/điểm yếu, không lộ `rubric`). | Tách riêng `model_answer` (học sinh tự đối chiếu) và `rubric` (chỉ giáo viên xem). |

Câu hỏi gửi học sinh luôn đi qua `strip_answer_keys`. Hàm này **dựng lại theo whitelist**: chỉ giữ `id, type, prompt, points, topic, sourceRef/source`, cộng `options[{id,label,text}]` hoặc `statements[{id,label,text}]`. Mọi key, đáp án mẫu (`model_answer`), `grading_rubric`/`rubric` và lời giải đều bị loại khi làm bài (`model_answer` và `explanation` chỉ hiển thị sau khi `check` Practice hoặc sau khi công bố kết quả Assessment; `grading_rubric` **không bao giờ** trả xuống API học sinh). Nguồn đi qua `mask_current_source`: nguồn không còn grant thì `accessible=false` và che trích đoạn.

---

## 10. Bảo mật, lỗi, phi chức năng

- Envelope lỗi tiếng Việt `{error: {code, message, correlation_id, details}}` như Core/AI. `code` nghiệp vụ cụ thể: `REVISION_CONFLICT`, `GRADE_VERSION_CONFLICT`, `IDEMPOTENCY_PAYLOAD_MISMATCH`, `CLASS_ARCHIVED`, `PRIMARY_APPROVAL_REQUIRED`, `SELF_APPROVAL_FORBIDDEN`, `NOT_IN_AUDIENCE`, `APPEAL_WINDOW_EXPIRED`, `INVALID_UPLOAD_FILE`, …
- `X-Correlation-ID` mọi request/response. Log redaction theo danh sách sự kiện cố định (`common/logging.py`), không log bài làm.
- Config fail-fast: `LEARNING_DATABASE_URL` phải là `postgresql+psycopg`. URL Core/AI/Document chỉ là origin (không path, không credential). `DOCUMENT_MODE=local_dev` chỉ được khi `LEARNING_ENVIRONMENT=local_dev`. CORS là danh sách origin chuẩn hóa.
- **Cô lập lỗi:** AI lỗi thì explain/grade-hint rơi mềm, làm bài và chấm bài không ảnh hưởng. Document lỗi thì nguồn bị che (`optional_grants`), không lộ nguồn. Core lỗi thì fail closed `503`.
- **QAS-03:** khóa hàng + `UNIQUE(operation_id)` + idempotency record. Có test đồng thời `test_l2_qas03_concurrency.py`. **QAS-05 (p95) chưa đo**, không tuyên bố đạt.

---

## 11. Quyết định mặc định trong code và trạng thái

Code đã chọn giá trị mặc định cho các điểm dưới đây để chạy được. Product hoặc Operator **vẫn phải xác nhận** chúng; tài liệu không coi chúng là Business Rule.

| ID | Chủ đề | Mặc định đang chạy | Cấu hình | Trạng thái |
|---|---|---|---|---|
| LD-01 | Lượt `IN_PROGRESS` khi chuyển lớp | Cho làm tới `ends_at` | `TRANSFER_PENDING_ATTEMPT_POLICY` | `PENDING PRODUCT` |
| LD-02 | Cửa sổ phúc khảo | 7 ngày sau công bố, giáo viên chỉnh theo activity | `DEFAULT_APPEAL_WINDOW_DAYS`, `appeal_window_days` | `PENDING PRODUCT` |
| LD-03 | Nộp muộn | Chỉ cờ `is_late` + `allow_late` / `late_until`, không trừ điểm | policy | `PENDING PRODUCT` |
| LD-04 | Thang chấm, 5 loại câu hỏi D2 và Practice | §9. API nhận `true_false_4` → `true_false`, hỗ trợ `thpt_4char_numeric` và `short_essay`; Practice tự đối chiếu `short_essay` (tách `model_answer` / `rubric`), tôn trọng điểm bán phần và lưu `first_check_correct` cho analytics | `scoring_rules`, `grading_engine.py`, `practice/service.py` | `DECIDED (2026-12-13)` *(đã đồng bộ code `P0-1`, `P0-2`, `P0-3`)* |
| LD-05 | Chấm bài trên lớp ARCHIVED (M1) | Phụ thuộc Core `grade_submitted_work`. Core từ chối thì `409 CLASS_ARCHIVED`. | Core | `PENDING ARCHITECTURE` |
| LD-06 | Phạm vi khóa D6 và fail closed | Khóa toàn bộ trợ giúp AI tích hợp (Tutor mới, đọc lịch sử chat cũ, Practice `check` / `explain-mistake`), AI fail closed khi Learning lỗi, trả kèm metadata bài thi đang khóa | `assessment-lock`, Practice, AI Tutor | `DECIDED (2026-12-13)` *(fail-closed đang chạy; chờ mở rộng phạm vi & metadata)* |
| LD-07 | File Assignment | Whitelist đuôi/MIME/magic, tối đa 25 MiB, **chưa quét virus**, lưu đĩa cục bộ | `ASSIGNMENT_MAX_UPLOAD_BYTES`, `BLOB_STORAGE_DIR` | `PENDING DESIGN` |
| LD-08 | Action Core cho soạn đề | Dùng `participate_current_class` + `teaching_role`, đọc bằng `read_class_content`. Chưa có `manage_class_learning`. | Core | `PENDING ARCHITECTURE` |
| LD-09 | Phê duyệt lớp 1 giáo viên (Assessment & sửa điểm) | Cho phép PRIMARY tự công bố Assessment do chính mình đề xuất kèm audit log; sửa điểm đã công bố giữ `SELF_APPROVAL_FORBIDDEN` (lớp 1 GV chuyển Admin duyệt ngoại lệ có lý do) | `assessments/.../decision`, `grade-revisions/.../decision` | `DECIDED (2026-12-13)` |

**Còn mở khác:** consumer Learner Intelligence cho các sự kiện domain ([EVENT_CONTRACT §3](EVENT_CONTRACT.md)); endpoint đóng hoạt động (`CLOSED`); đo QAS-05; đưa `services/learning` trở lại nhánh PR (hiện bị ignore trên `feat/rag-ai-core-web`).

---

## 12. Kiểm thử

```powershell
cd services/learning
python -m pip install -e ".[dev]"
python -m pytest -q
$env:LEARNING_TEST_DATABASE_URL = 'postgresql+psycopg://…/learning_test'   # thêm Alembic upgrade/check/downgrade + cô lập schema
python -m pytest -q
```

| Test | Phạm vi |
|---|---|
| `test_health_and_auth.py` | Health + envelope lỗi, redaction log, phiên và role sống fail closed, phạm vi service key, migration PostgreSQL |
| `test_l1_practice.py` | Import quiz idempotent, review 4 loại câu, lời giải, Practice không tạo điểm chính thức |
| `test_l2_assessment.py` | Nguồn của draft theo grant hiện hành, PRIMARY công bố + ghim version, xung đột ACK + lazy auto-submit + D6, D6 tự đóng lượt hết giờ, sweeper + retry deadline, chính sách chuyển lớp |
| `test_l2_qas03_concurrency.py` | Bão retry vẫn chỉ ra 1 biên nhận và 1 bản điểm (QAS-03) |
| `test_l3_assignment.py` | Audience, kiểm file blob, đếm deadline, bản được chấm, hạn nộp muộn/nộp lại, dọn upload thừa |
| `test_l4_grading_appeals.py` | Release đóng lượt hết giờ, công bố + sửa điểm chủ quan, M4 chấm lại bài đã nộp và bài sau này, phúc khảo lịch sử, audit Admin, ranh giới tenant |
| `test_teacher_reads.py` | Đọc bài chấm Assessment/Assignment theo version ghim, báo cáo người nhận, kiểm role và đường dẫn tài nguyên |
| `test_authoring_hardening.py` | Thư viện giáo viên và cô lập học sinh, che trích dẫn v1 cũ khi lệch version, kiểm draft, `can_approve`/`results_at`/M4 chưa công bố, bản không được chấm, chuẩn hóa câu AI |
| `test_cross_service_wire.py` | Wire Learning↔Core (deadline, notification + retry khi mất ACK), AI↔Learning (D6, quiz export, explain/hint khi llama tắt), Learning↔Document (active-grants + cô lập lỗi). Cần `PYTHONPATH` trỏ tới `services/` (test import `rag`) |
| `test_question_figures.py` | Tham chiếu hình AI được kiểm; học sinh chỉ thấy hình tài liệu chia sẻ cho lớp (không lộ mã tài liệu thư viện); đề in `TEACHER_FULL` có cả hình thư viện, `STUDENT_SAFE` thì không; hình thu hồi bị bỏ khỏi bản in mới; zip có file hình; bản tạm bị xoá; chỉ tên `fig-<sha16>.png` được ghi cạnh `.tex` |
| `test_ai_item_blocks.py` | Bảng của câu AI đi qua import → snapshot Practice/Assessment → học sinh → lint xuất đề |
| `test_latex_contract.py` | Allowlist LaTeX giống từng byte với bản của AI, lệnh mới được phép (`\overset`, `\nearrow`, `\boxed`, …), lỗi thiếu glyph gắn đúng câu, đề mẫu dựng đủ 6 artifact; biên dịch XeLaTeX thật khi có `xelatex` (chạy trong image `learning-latex-worker`: `python -m app.modules.exam_export.smoke /tmp/out`) |
