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

## Public read models và UI workflows

Các public routes dưới `/api/v1` dùng Bearer user token đã introspect qua CORE-10. Mỗi route kiểm tra quyền hiện hành qua Core CORE-04 trước khi đọc/tác động tài nguyên; endpoint grading chỉ trả detail sau `GRADE_MANAGE`, student attempt/history truy vấn theo `user.sub`.

| Resource | Public routes | Audience/data boundary |
|---|---|---|
| Question Bank | `GET /classrooms/{classroom_id}/questions`, `GET /questions/{question_id}`, `GET /questions/{question_id}/versions` | Lecturer có `ASSESSMENT_MANAGE`; đáp án/rubric chỉ trả trong scope đó. |
| Assessment draft/review | `POST /classrooms/{classroom_id}/assessments/drafts`, `PUT /assessments/{assessment_id}/draft`, `POST /assessments/{assessment_id}/questions/{question_id}/review`, `POST /assessments/{assessment_id}/submit-for-approval`, `POST /assessments/{assessment_id}/review`, `POST /assessments/{assessment_id}/versions` | Draft dùng version revision optimistic check. Question versions và AssessmentItem snapshot được lưu trong transaction; câu AI ở trạng thái DRAFT không thể công bố trước khi review. PRIMARY phê duyệt bằng action Core riêng. |
| Assignment/attempt | `GET /classrooms/{classroom_id}/assignments`, `GET /assignments/{assignment_id}`, `GET /assignments/{assignment_id}/attempts/mine`, `POST /assignments/{assignment_id}/attempts`, `GET /attempts/{attempt_id}`, answer `PUT`, submit `POST` | Student response chỉ gồm attempt của actor; public attempt có `server_now`, `effective_deadline`, receipt và answer revision. Deadline do server xác định. |
| Lecturer submissions/grading | `GET /assignments/{assignment_id}/submissions`, `GET /attempts/{attempt_id}/grading`, `GET /attempts/{attempt_id}/grade-history`, grade `POST`, publish-result `POST` | Lecturer cần `GRADE_MANAGE`; student không thể đọc grading queue/detail hoặc điểm chưa công bố. Revision grade kiểm tra optimistic concurrency. |
| Practice | `GET /classrooms/{classroom_id}/practice-questions`, `POST /classrooms/{classroom_id}/practice-sessions`, `GET /classrooms/{classroom_id}/practice-sessions/history`, `GET /attempts/{attempt_id}/practice-feedback` | Student chỉ thấy practice của chính mình và câu hỏi trong lớp hiện được Core cho phép; catalog không trả answer key/rubric. Feedback/đáp án đúng chỉ có ở own practice attempt sau khi đã lưu câu trả lời. |
| Analytics cá nhân | `GET /classrooms/{classroom_id}/analytics/me?from_at=&as_of=` | Dữ liệu chỉ của actor, giới hạn 100 evidence rows; topic chỉ phát sinh từ topic metadata thực tế và mọi topic hiện kết luận `INSUFFICIENT_DATA`, không tạo recommendation suy đoán. |
| Assignment create & publish | `POST /classrooms/{classroom_id}/assignments/publish` với Assessment đã công bố và `Idempotency-Key` | Ghi assignment `PUBLISHED` và outbox event trong cùng transaction. Cùng key/cùng body trả cùng resource; key/body mismatch `409`. |

`main.py` tắt route `/openapi.json` trên public runtime. FastAPI OpenAPI schema được kiểm tra qua `app.openapi()` trong `tests/test_openapi_contract.py`; static contract test xác nhận các read/write paths mới, không tạo public docs endpoint.

Migration `0002_attempt_submission_reason` thêm ba trường tối thiểu: receipt reason (`MANUAL`/`TIMEOUT`), optimistic revision cho draft assessment, và unique assignment idempotency key. Upgrade dùng `IF NOT EXISTS` vì migration `0001` dựng schema từ model metadata hiện tại; do Testing PostgreSQL chưa xác minh, migration vẫn là runtime gate.
