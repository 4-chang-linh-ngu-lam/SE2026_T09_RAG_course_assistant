# Notification Service

Notification sở hữu notification in-app, read state, inbox sự kiện, jobs và preferences. Service dùng PostgreSQL credential riêng, không truy cập Core/Learning database. Public user authentication dùng CORE-10 introspection; Service JWT chỉ dùng cho event producers và Core/Learning recipient resolution.

## Chạy local

Yêu cầu Python 3.12+, PostgreSQL riêng và cài `packages/service-auth` cùng `services/notification`.

```powershell
Set-Location services/notification
python -m notification_service.bootstrap_database
python -m alembic upgrade head
python -m uvicorn notification_service.main:app --app-dir src --port 8300
```

Local Compose profile: `docker compose --profile notification --profile learning up --build -d`. Profile tạo database/user riêng cho từng service trên PostgreSQL local; provisioning chỉ chạy khi có opt-in Development/Testing và chỉ chấp nhận host local.

Worker chạy riêng bằng `python -m notification_service.worker_main`. `NOTIFICATION_DATABASE_URL` phải trỏ DB riêng; local provisioning chỉ hoạt động khi bật `NOTIFICATION_ALLOW_LOCAL_DATABASE_PROVISIONING=true` ở Development/Testing và admin URL trỏ local PostgreSQL `postgres` database.

## Event contract

`POST /internal/v1/events` nhận envelope có `event_id`, `event_type`, `event_version`, `source`, `occurred_at`, `request_id`, `payload`. Caller Service JWT phải khớp `source`; Core gửi schema version 2, Learning version 1. Inbox và worker job được commit nguyên tử trước khi trả 202. Cùng ID/fingerprint replay idempotent; cùng ID khác payload trả 409. HTTP 202 chỉ xác nhận durable acceptance.

Tùy chọn Cloud Tasks mặc định tắt. Khi `NOTIFICATION_CLOUD_TASKS_DISPATCH_ENABLED=true`, cấu hình thêm `NOTIFICATION_CLOUD_TASKS_PROJECT`, `NOTIFICATION_CLOUD_TASKS_REGION`, `NOTIFICATION_CLOUD_TASKS_QUEUE`, `NOTIFICATION_CLOUD_TASKS_WORKER_JOB` và `NOTIFICATION_CLOUD_TASKS_INVOKER_SERVICE_ACCOUNT`. Sau khi commit inbox/job, service enqueue một Cloud Task dùng OAuth để chạy Cloud Run Job worker có cấu hình `--once`. Nếu enqueue chưa xác nhận, endpoint trả 503 và job vẫn nằm trong database; producer có thể retry cùng event ID. Một task trùng hoặc HTTP 409 từ Cloud Tasks không chứng minh worker đã xử lý job.

Khi đã bật dispatch, operator có thể chạy một lượt khôi phục có giới hạn bằng `python -m notification_service.reconcile_tasks --attempt 1 --limit 100`. Lệnh chỉ phát tín hiệu cho job đến hạn hoặc lease đã hết, giữ nguyên lease/fencing của worker; exit code khác 0 khi có enqueue chưa xác nhận. `--attempt` là số thứ tự của lần reconciliation do operator/scheduler lưu bền vững: dùng lại số cũ cho retry cùng lần, sau khi kiểm tra database có thể cấp số mới cho lần tiếp theo. Dispatch tắt cũng ngăn reconciliation; job đang chờ vẫn được giữ trong database. Chưa có trigger tự động sau crash giữa commit và enqueue hoặc sau retry/backoff, chưa kiểm thử Cloud Tasks/IAM runtime; không bật profile này làm bằng chứng delivery end-to-end.

Worker resolve Core event và Learning assignment/attempt qua authenticated internal APIs; không đọc DB của hai service. Nếu resolver unavailable, job được retry cùng event identity với bounded exponential jitter và circuit breaker. Lease expiration/reclaim và fencing token bảo vệ worker restart/concurrency. Notification tạo mỗi `(event_id, recipient_id)` tối đa một lần. Nội dung template không chứa điểm, đáp án, bài nộp, nội dung file hay hội thoại AI.

## Public API

- `GET /api/v1/notifications?limit=20&cursor=...`
- `GET /api/v1/notifications/unread-count`
- `PATCH /api/v1/notifications/{id}/read`
- `POST /api/v1/notifications/read-all`
- `DELETE /api/v1/notifications/{id}` (soft delete tombstone để replay không tạo lại)
- `GET /api/v1/notification-preferences`
- `PUT /api/v1/notification-preferences`

Preferences mặc định bật. Tắt event bị fail-closed cho đến khi mandatory-event policy được chốt. Email/SMS/WebSocket/push và Gateway/frontend routing không thuộc Phase 3.

Configure `NOTIFICATION_SERVICE_JWT_*` signing/trusted keys và `NOTIFICATION_CORE_API_URL`, `NOTIFICATION_LEARNING_API_URL`; mọi key phải được mount từ secret manager/runtime bên ngoài repository. Core và Learning signer cần `aud=notification`, scope `notification:events:write`; Notification signer cần `aud=core`/`learning` với scope `core:notifications:resolve`/`learning:notifications:resolve`. Core/Learning trust maps phải allowlist Notification với scope tương ứng; Notification trust map chỉ cho phép Core/Learning gửi event. Chi tiết còn mở được ghi trong Phase 3 report.
