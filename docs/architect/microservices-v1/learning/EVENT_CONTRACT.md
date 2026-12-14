# Learning Service — Hợp đồng sự kiện (EVENT_CONTRACT)

**Trạng thái:** `IMPLEMENTED — CODE GROUNDED` · **Cập nhật:** `2026-11-29` · **Mốc code:** `feat/rag-tutor-p1-p4-and-split-ux@98b88d3` (`app/common/outbox.py`, `app/background_worker.py`, `modules/bank/activities.py`, `modules/grading/service.py`, `modules/practice/service.py`).

---

## 1. Outbox

- `learning.outbox_events` được ghi trong **cùng transaction** với thay đổi nghiệp vụ (`record_outbox_event`, `record_learning_notification`).
- Cột: `id`, `schema_version = 1`, `event_type`, `aggregate_type`, `aggregate_id`, `aggregate_version`, `payload_json`, `status ∈ {PENDING, SENT}`, `retry_count`, `next_retry_at`, `sent_at`, `created_at`. Index `(status, next_retry_at, created_at)`.
- Payload chỉ có ID, thời gian, điểm số và phiên bản. **Không** có bài làm, nội dung câu hỏi hay tên học sinh.

## 2. Worker dispatch (`python -m app.background_worker`)

Mỗi chu kỳ (`SWEEPER_INTERVAL_SECONDS`, mặc định 10 s):

1. **Sweeper:** đóng các lượt Assessment `IN_PROGRESS` có `ends_at ≤ now` (`FOR UPDATE SKIP LOCKED`) → `AUTO_SUBMITTED` + chấm tự động.
2. **Relay** tối đa 100 event/chu kỳ, `status = PENDING` và `next_retry_at` rỗng hoặc đã tới. Mỗi event một transaction và `SKIP LOCKED`. Thành công thì `SENT`. Lỗi thì `retry_count += 1`, `next_retry_at = now + min(300, 2^min(9, retry_count))` giây.
3. Dọn `assignment_uploads` hết hạn mà chưa được nộp.

**Chỉ hai nhóm event được gửi đi.** Các event domain khác được ghi lại cho consumer tương lai (§3).

### 2.1 `calendar.deadline.upsert` → Core Calendar

`PUT {CORE_API_URL}/internal/v1/calendar/learning-deadlines`

Cloud Run caller `learning` xác thực bằng Service JWT `aud=core`, scope
`core:calendar:learning-deadlines:write`; IAM ID token đi riêng trong
`X-Serverless-Authorization`.

```jsonc
{ "school_id", "class_id",
  "external_ref": "learning:activity:<activity_id>",
  "title": "≤200", "starts_at", "ends_at",
  "version": <deadline_version> }
```

Phát khi công bố Assessment hoặc Assignment, hoặc khi deadline/tiêu đề đổi, hoặc khi gia hạn **cả lớp**. `aggregate_version = deadline_version`. Core chống trùng và chống lệch thứ tự theo `(external_ref, version)`. Receipt có `version` nhỏ hơn version gửi thì Learning coi là lỗi và retry.

Gia hạn **riêng một học sinh** ghi `assignment.deadline.extended` (có `student_id`) và **không** đẩy sang Calendar, vì bản chiếu Calendar là theo lớp.

### 2.2 Notification → Core

`POST {CORE_API_URL}/internal/v1/notifications/learning-events`. Body: `{source_event_id = event.id, event_type, school_id, class_id, resource_type, resource_id, student_id?}`. Core dedupe theo `source_event_id` và tự chọn người nhận theo quyền lớp hiện hành.

Cloud Run caller `learning` xác thực bằng Service JWT `aud=core`, scope
`core:notifications:learning-events:write`; IAM ID token đi riêng trong
`X-Serverless-Authorization`.

| `event_type` | Phát khi | `resource_type` | `student_id` |
|---|---|---|---|
| `PRACTICE_PUBLISHED` | Practice được công bố | `activity` | — |
| `ASSESSMENT_APPROVAL_PENDING` | Assessment được đề xuất | `assessment` | — |
| `ASSESSMENT_APPROVAL_REJECTED` | PRIMARY từ chối | `assessment` | — |
| `ASSESSMENT_RESULT_RELEASED` | Công bố kết quả (mỗi học sinh) | `assessment_attempt` | có |
| `ASSIGNMENT_GRADED` | Chấm bài tập | `assignment_submission` | có |
| `ASSIGNMENT_DEADLINE_EXTENDED` | Gia hạn | `activity` | có khi gia hạn riêng |
| `GRADE_PROPOSAL_PENDING` | Đề xuất sửa điểm | `grade_revision` | — |
| `GRADE_REVISION_APPROVED` | Duyệt sửa điểm | `grade_revision` | có |
| `APPEAL_CREATED` | Học sinh gửi phúc khảo | `appeal` | — |
| `APPEAL_RESOLVED` | Giáo viên giải quyết | `appeal` | có |

## 3. Event domain (ghi lại, chưa có consumer)

Các event này **không** được worker gửi đi. Chúng nằm trong outbox với `status = PENDING`, dành cho Learner Intelligence (G5) khi có hợp đồng consumer.

| `event_type` | Aggregate / version | Payload |
|---|---|---|
| `activity.version.published` | `activity` / `version_number` | `{school_id, class_id, activity_id, kind, version_number, due_at?, closes_at?, deadline_version?, published_at}` |
| `practice.attempt.completed` | `practice_attempt` / `1` | `{school_id, class_id, student_id, activity_id, activity_version_id, attempt_id, topic, correct_count, total_count, …}`. Bằng chứng luyện tập, **không phải điểm** (D8). |
| `grade.revision.confirmed` | `grade` / `effective_version` | `{school_id, class_id, student_id, activity_id, target_type, target_id, grade_id, grade_version, total_score, max_score, confirmed_at}`. Chỉ phát cho điểm **đã công bố** (gồm cả M4). |
| `assignment.deadline.extended` | `activity` / `deadline_version` | Như `calendar.deadline.upsert` + `student_id` |

Consumer phải dedupe theo `id` và áp dụng theo `grade_version` để chống lệch thứ tự (FT-06). Muốn đối soát thì gọi `GET /internal/v1/classes/{class_id}/grades/confirmed?since_version=` ([API_CONTRACT §7](API_CONTRACT.md#7-internal-api)).

## 4. Việc còn mở

- Hợp đồng consumer Learner Intelligence (cách giao, ack, cursor) và chính sách dọn các event `PENDING` không có consumer: chưa đặc tả (Quy tắc 4 AGENTS).
- Trạng thái `FAILED` hay dead-letter: hiện retry không giới hạn với backoff tối đa 300 s.
