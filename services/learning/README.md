# Learning Service

Learning sở hữu ngân hàng câu hỏi, phiên bản đề, assignment, bài làm, điểm, analytics và notification outbox. Service dùng PostgreSQL/schema riêng; Core là nguồn xác thực người dùng và quyền lớp. Không truy vấn database của service khác.

## Chạy local

Yêu cầu Python 3.12+. Cài package `packages/service-auth` và `services/learning`, cấu hình `LEARNING_DATABASE_URL`, rồi chạy migration và API:

```powershell
Set-Location services/learning
python -m alembic upgrade head
python -m uvicorn learning_service.main:app --app-dir src --port 8200
```

Các thiết lập Core/Service JWT dùng prefix `LEARNING_`: `CORE_API_URL`, `CORE_TIMEOUT_SECONDS`, `SERVICE_JWT_IDENTITY`, `SERVICE_JWT_ISSUER`, `SERVICE_JWT_KEY_ID`, `SERVICE_JWT_PRIVATE_KEY_FILE`, `SERVICE_JWT_TRUSTED_KEYS_JSON`, audience và scopes. Core không sẵn sàng hoặc không xác minh được quyền thì request bị từ chối.

`LEARNING_AI_MODE=mock` chỉ được bật với `LEARNING_ENVIRONMENT=testing`. Mock trả nội dung đánh dấu Testing và không tự công bố câu hỏi hay điểm. HTTP AI cần hợp đồng vận chuyển/Service JWT hoàn tất trước khi bật; chế độ mặc định là `disabled`.

Chạy tác vụ nền bằng `python -m learning_service.worker_main`. Worker khôi phục AI lease hết hạn, tự nộp attempt đã hết thời gian và gửi Learning outbox tới Notification bằng Service JWT. Mỗi lần gửi dùng nguyên event ID, request ID ổn định, timeout hữu hạn và trạng thái delivery/attempt generation trong cùng DB riêng; Notification downtime không rollback mutation bài tập, submission hoặc điểm. Bật `LEARNING_NOTIFICATION_API_URL` và provision Service JWT trust entry trước khi bật worker ngoài Testing.

## Luồng nghiệp vụ đã triển khai

- Question Bank tạo/version/ẩn câu hỏi; AI generation lưu job bền vững và yêu cầu giáo viên duyệt trước khi nhập vào bank.
- Assessment lưu snapshot question version, yêu cầu `ASSESSMENT_APPROVE` của Core trước khi công bố đề chính thức.
- Assignment tham chiếu assessment version đã công bố; attempt dùng server clock, idempotency key, autosave revision và khóa phiên bản đề.
- Câu khách quan chấm exact match; essay chờ giáo viên xác nhận. Kết quả chính thức chỉ hiện sau publish; sửa điểm đã công bố cần lý do và `GRADE_CORRECTION_APPROVE` cho Assessment.
- D6 kiểm tra Service JWT caller AI, membership hiện hành và attempt Assessment đang làm; không xác minh được thì trả `BLOCK`.

Các acceptance cần hợp đồng roster snapshot/late policy, AI HTTP, due-soon scheduling và cross-service Notification transport đầy đủ chưa được chứng nhận bằng PostgreSQL integration test.
