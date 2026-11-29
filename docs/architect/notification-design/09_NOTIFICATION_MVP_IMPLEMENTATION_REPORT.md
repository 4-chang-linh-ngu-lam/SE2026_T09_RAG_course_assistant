# Notification MVP — Báo cáo triển khai Phase 3

**Ngày:** 29/11/2026  
**Branch:** `codex/rag-technical-discovery`  
**Baseline:** `57bc987`  
**Phạm vi:** Notification Service, Core/Learning outbox delivery và đối chiếu Core MVP còn lại. Đây là local engineering report, không thay thế PostgreSQL/runtime acceptance.

## Tóm tắt

Đã bổ sung service Notification riêng với database/schema riêng, durable event inbox, worker có lease/fencing, public in-app API và preferences fail-closed. Core gửi business outbox tới Notification; Learning gửi Learning outbox cùng event identity qua Service JWT. Việc ghi outbox vẫn thuộc transaction của Core/Learning; gửi HTTP chạy ngoài transaction. 202 chỉ được producer xem là durable acceptance, không phải event đã xử lý hoặc notification đã hiển thị.

**Không có N-AC01–N-AC20 nào được đánh dấu PASS trong báo cáo này.** Regression/unit tests và SQLite test harness không chứng minh PostgreSQL concurrency, cross-service runtime, Service JWT key provisioning, frontend routing hoặc acceptance đầy đủ.

## Database và migration

Notification dùng DB/user PostgreSQL riêng, schema `notification`, không có cross-service FK. Migration `0001_notification_schema` tạo bốn bảng:

- `event_inbox`: event ID, source/type/version, occurred/request IDs, payload, fingerprint và trạng thái.
- `notification_jobs`: unique mỗi inbox event, attempt count, due time, lease/fencing và error code.
- `notifications`: recipient/event dedup unique, template text/resource ref, read/delete tombstone; soft-delete giữ unique key để replay không tạo lại.
- `notification_preferences`: unique user/event type, mặc định enabled.

Local DB bootstrap chỉ chạy khi có opt-in ở Development/Testing, PostgreSQL URL dùng host local và admin database `postgres`; Production bị từ chối. Không chạy migration trên PostgreSQL trong lượt này.

Core/Learning không cần migration mới: mỗi producer hiện có một target Notification. Core dùng `published_at`, `available_at`, `attempts` generation và `last_error_code` để lưu acceptance/retry/fencing/hold; Learning dùng status, `next_action_at` và `attempts` generation. Đây là state của một target hiện hành; nếu có thêm downstream target sẽ cần delivery rows riêng.

## API và security

`POST /internal/v1/events` yêu cầu Service JWT `aud=notification`, scope `notification:events:write`; `source` phải trùng service identity `core` hoặc `learning`. Core event version 2 và Learning version 1 được kiểm schema/allowlist trước khi lưu. Inbox và job được commit nguyên tử trước 202; replay cùng fingerprint idempotent, cùng ID khác fingerprint trả 409. Persistence error không trả success ack.

Public API dùng CORE-10 introspection, canonical error envelope/correlation ID và user ID từ verified principal:

- `GET /api/v1/notifications`, `GET /api/v1/notifications/unread-count`
- `PATCH /api/v1/notifications/{id}/read`, `POST /api/v1/notifications/read-all`
- `DELETE /api/v1/notifications/{id}` (tombstone)
- `GET /api/v1/notification-preferences`, `PUT /api/v1/notification-preferences`

Truy vấn/mark/read-all/delete đều recipient-scoped và `Cache-Control: no-store`. Preferences hiện mặc định bật; `enabled=false` bị từ chối vì mandatory-event policy chưa chốt. Không có email, SMS, push hoặc WebSocket. API mới chưa được nối qua Gateway/frontend; việc đó thuộc Phase 4.

## Worker, recipients và templates

Worker claim PostgreSQL `FOR UPDATE SKIP LOCKED`, commit scheduling/generation trước HTTP. Kết quả chỉ commit nếu generation/lease còn hiện hành. Retry dùng exponent bị giới hạn trước phép lũy thừa, exponential jitter và circuit breaker; dependency outage không được đánh dấu success/confirmed business failure. Notification insert và job completion commit cùng transaction; unique `(event_id, recipient_id)` chặn duplicate.

Core events được resolve qua Core internal API, tái sử dụng schema/recipient checks hiện có. Learning events được resolve qua Learning internal API rồi Core kiểm tra recipients hiện hành. Notification không đọc DB service khác. Template chỉ chứa câu tiếng Việt đã định trước và resource ID; không chứa điểm số, đáp án, bài nộp, nội dung file hay chat.

| Producer | Event types hiện có/accepted | Recipient resolution |
|---|---|---|
| Core | `CLASS_ENROLLMENT_CHANGED`, `CLASS_ENROLLMENT_MODE_CHANGED`, `CLASS_TEACHERS_CHANGED`, `CLASS_STATUS_CHANGED`, `CLASS_STUDENT_TRANSFERRED`, `HOMEROOM_STUDENT_TRANSFERRED`, `SOCIAL_POST_CREATED`, `SOCIAL_COMMENT_CREATED`, `CALENDAR_DEADLINE_CHANGED` | Core hiện hành từ schema outbox v2, Identity account status, roster/teaching assignment và access checks |
| Learning | `learning.assignment_published`, `learning.assignment_due_soon`, `learning.submission_received`, `learning.grade_published`, `learning.grade_updated` | Learning kiểm tra assignment/attempt và trả class/recipient kind/user ID tối thiểu; Core xác minh account/membership/teaching assignment |
| Document | Ingestion success/failure được nêu trong design | PARTIAL/BLOCKED: Document chưa có durable notification producer/outbox trong phạm vi triển khai này |

`learning.assignment_due_soon` chưa có scheduler hoặc ngưỡng “sắp đến hạn” đã duyệt; resolver chỉ hỗ trợ event nếu producer phát. Không tự chọn thời lượng reminder.

## Core và Learning integration

- Core producers hiện ghi event trong cùng transaction business mutation. Core background worker gửi event ID/payload giữ nguyên; 202 đánh dấu durable acceptance. Retry dùng event ID ổn định. `attempts` làm fencing generation; `available_at` lưu lease/retry, `last_error_code` là reconciliation hold marker cho target Notification. Không cần migration Core mới.
- Core internal resolver chỉ cho caller Notification; Core public notification API không còn được mount. Legacy Core notification tables/migrations được giữ nguyên, không hard-delete dữ liệu/schema.
- Learning outbox ghi cùng transaction với assignment/submission/grade mutation. Worker gửi HTTP ngoài transaction; status/attempt generation/`next_action_at` lưu delivery/retry và fencing trong DB Learning hiện có, không cần migration mới.
- Notification lỗi không rollback mutation đã commit ở Core/Learning. Key/trust-map provisioning vẫn là runtime prerequisite; thiếu key thì outbox giữ lại/retry, không fallback.

### Remaining Core MVP

Code Core hiện có các module Identity/admin account, Classroom lifecycle/roster/teaching assignment, Social feed/comments/moderation, Administration và audit; lượt Phase 3 chỉ mở rộng Core outbox delivery/recipient resolver, không rewrite các module này. Không có full Core suite rerun/acceptance trong lượt này vì interpreter local là Python 3.11 trong khi Core dùng syntax Python 3.12.

Personal-data delete/retention/backup erasure liên service còn BLOCKED theo policy/contract hiện hành. Không coi local soft delete là completion.

## N-AC status

| AC | Trạng thái | Bằng chứng/giới hạn |
|---|---|---|
| N-AC01 | PARTIAL | Inbox/job atomic trong transaction; SQLite test harness; chưa PostgreSQL. |
| N-AC02 | LOCAL-TESTED | Event type/version/schema rejection trong unit tests. |
| N-AC03 | LOCAL-TESTED | Replay cùng event/fingerprint không tạo job mới. |
| N-AC04 | LOCAL-TESTED | Cùng ID khác payload trả 409. |
| N-AC05 | PARTIAL | Worker reclaim Processing lease hết hạn trong SQLite harness; chưa process restart/PostgreSQL. |
| N-AC06 | LOCAL-TESTED | Fencing test xác nhận lease cũ không ghi notification sau generation mới. |
| N-AC07 | LOCAL-TESTED | Dependency failure retry cùng event ID; bounded exponential jitter và circuit cooldown. |
| N-AC08 | LOCAL-TESTED | Event/recipient unique và replay không tạo notification trùng. |
| N-AC09 | PARTIAL | Core resolver dùng membership hiện hành; chưa cross-service runtime. |
| N-AC10 | PARTIAL | Learning resolver dùng assignment/attempt hiện hành; chưa cross-service runtime. |
| N-AC11 | PARTIAL | Default enabled; disable fail-closed đến khi mandatory policy được duyệt. |
| N-AC12–N-AC16 | LOCAL-TESTED | SQLite API tests cho pagination/unread/read/read-all/delete/cross-user boundary; chưa PostgreSQL. |
| N-AC17 | PARTIAL | Missing Service JWT/source mismatch/validation được test; invalid/expired JWT với runtime key chưa verify. |
| N-AC18 | BLOCKED | Deletion/retention completion liên service chưa có accepted workflow. |
| N-AC19 | PARTIAL | Core/Learning outbox có retry/idempotency; offline cross-service recovery chưa E2E. |
| N-AC20 | BLOCKED | Real cross-service event tới frontend chờ runtime keys/PostgreSQL và Phase 4 Gateway/frontend. |

## Verification đã chạy

- Targeted tests: **28 passed** — Notification tests, Learning notification-outbox tests và Core outbox-delivery client tests chạy bằng Python 3.11.9 với dependencies tạm.
- Ruff check trên các file Notification/Core/Learning đã đổi: **passed**.
- OpenAPI validation: Notification (9 paths), Learning (28 paths): **passed**.
- `docker compose --profile notification --profile learning config --quiet`: **passed**.
- Alembic offline SQL: Notification migration tạo đủ bốn bảng; Learning schema/outbox baseline sinh SQL: **passed**. Core không cần migration mới vì delivery state tái dùng cột outbox hiện có.
- `git diff --check`: **passed**.

## Remaining gates / deferred work

- SERVER-01 Testing SSH endpoint/fingerprint chưa được xác minh; PostgreSQL migrations, concurrent delivery, DB restart, full suites, Docker builds và cross-service integration **BLOCKED**. Không có Production access.
- Python 3.12 verification **BLOCKED**; Core full tests không chạy được trên interpreter local 3.11 do syntax 3.12. Không chạy heavy tests local 8 GB.
- Service JWT key/trust-map runtime provisioning chưa xác minh; thiếu config phải fail-closed/giữ outbox.
- NTF-06 Gateway/frontend chuyển Phase 4; email/SMS/WebSocket/push không thuộc Phase 3.
- Reminder schedule/threshold, preference disable/mandatory event policy, Document notification producer, retention/deletion/backup-erasure semantics còn PARTIAL/BLOCKED; không tự suy diễn.
- Local SQLite/unit evidence không phải PostgreSQL/server acceptance; **không có N-AC nào được đánh dấu PASS**.
