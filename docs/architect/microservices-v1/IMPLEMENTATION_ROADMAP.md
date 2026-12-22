# Lộ trình — Core hoàn chỉnh trước

**Trạng thái:** BASELINE KẾ HOẠCH · **Ngày:** 2026-10-11. Các giai đoạn là tiêu chí để nghiệm thu, không phải đã hoàn thành.

| Giai đoạn | Phạm vi | Điều kiện chuyển |
|---|---|---|
| **G0 — Contract Core** | ERD, state machines, RBAC, API, folder ownership, mock | Nhóm review hợp đồng và phân công |
| **G1 — Core chức năng đầy đủ** | Identity/JWT, user/role, School/roster/lớp môn học, enrollment AUTO/MANUAL, Admin teaching assignment/transfer/archive, feed/comments/calendar, notification, Core admin/audit | Web → Core → DB thực hiện được các luồng, có test quyền |
| **G2 — Core tích hợp** | Compose, migration, CI, health, security, concurrency, API/contract/integration test | Demo toàn bộ Core trên môi trường sạch, có bằng chứng kiểm thử |
| **G3 — Document + AI** | File/version/grant/processing, source-bound notes/bookmarks, RAG Tutor | Quyền nguồn, thu hồi, citation/abstention được kiểm thử |
| **G4 — Learning** | Practice, Assessment, Assignment, grading, deadlines, appeal | Test deadline, attempt/version, audit, sửa điểm |
| **G5 — Learner Intelligence + MVP** | Evidence/mastery/recommendations, dashboard, báo cáo PDF/Excel và tích hợp | Kiểm tra Business Rules và Quality Attributes |

**Không chuyển G3 khi chỉ hoàn thành Core Foundation.** Notes/bookmarks gắn nguồn thuộc Document ở G3; báo cáo tổng hợp nhiều service được tích hợp G5, không loại khỏi MVP.

## Phân công G1–G2
- TV1: Identity/auth/security; TV2: Classroom/membership/permission.
- TV3: Social (feed/comments/calendar); TV4: Notification/administration/audit, CI và test tích hợp.
- Mỗi người thực hiện UI/API/test theo feature; shared files có reviewer; contract/mock cho phép làm song song.

## Thứ tự thực hiện
1. Chốt API/ERD/quyền và mock; tạo skeleton.
2. Dựng auth, database, migration, frontend shell.
3. Hoàn thiện identity/classroom public interface, triển khai social/notification/admin song song.
4. Tích hợp từng luồng, test cross-class, locked, archived, teacher assignment, enrollment sync, concurrent requests.
5. Chạy Compose từ môi trường sạch, CI, security/contract tests, lưu kết quả rồi mới sang G3.

## Checklist nghiệm thu Core

**Trạng thái backend trên `main` `2f7d70a` (2026-10-19):** Các luồng backend 001–016 đã triển khai; full Core PostgreSQL 16 đạt **342 passed, 0 skipped**. CI PR #10 đạt `core-tests`, `compose-smoke`, `web-build` trên head `bb7f88d` trước squash merge. Đo tải follow-up Core subset đạt ngưỡng backend (p95 18,79 ms), client p95 1,17 giây; đây chưa phải chứng nhận user-facing SLO/full TP-01. Checklist dưới đây vẫn là gate ký nghiệm thu Core G2: School mapping dữ liệu thật/FK, data-request policy/executor, owner review và consumer liên service còn pending. Web nghiệp vụ không nằm trong phạm vi backend đã chốt; `apps/web` build xanh không phải Web E2E.

- [ ] Admin provision/Student activate/login/refresh/logout/revoke, Admin account/roles/lock.
- [ ] Admin tạo lớp môn học gắn lớp hành chính/năm học, phân công giáo viên, nhập CSV/Excel, ghi danh AUTO/MANUAL, chuyển lớp và archive/restore; Student không tự join/leave; Lecturer không tạo lớp.
- [ ] Feed/comments/calendar/notifications và Core admin/audit end-to-end.
- [ ] OpenAPI, migration, Compose, health, CI, test quyền/tích hợp có bằng chứng.

[Core Design](core/DESIGN.md) · [Core API](core/API_CONTRACT.md) · [Quality Attributes](QUALITY_ATTRIBUTES.md).

## Điều chỉnh phạm vi sản phẩm và thứ tự ưu tiên
MVP Lumi hướng tới lớp chính khóa THCS/THPT (khối 6–12), không phải đại học hoặc lớp học thêm. Giữ 5 service và các mốc G1–G5. Trước khi hoàn thành Classroom/Core G1, cần chốt và kiểm thử metadata môn/khối/năm học/lớp hành chính, phân công giáo viên, ghi danh do Admin quản lý, không dùng mã lớp và **cấm học sinh tự rời lớp chính khóa**. Trước khi phát hành Identity cho học sinh thật, triển khai Admin provisioning + username/activation và phê duyệt chính sách bảo vệ dữ liệu người chưa thành niên. Không viết lại các task Identity đã hoàn thành chỉ vì đổi tên hiển thị; thay đổi hành vi/schema phải có task, migration, contract test riêng.


### Nghiệm thu mục tiêu theo 20 quyết định (chưa hoàn thành)
- **G0:** chốt ERD school/year/semester/homeroom/subject class, AUTO/MANUAL, teaching assignment, Student activation, action-based access, API legacy-vs-target.
- **G1:** Admin cấp tài khoản và nhập CSV/Excel có preview/confirm; username activation; Admin tạo lớp/phân công/ghi danh/sync/archive; Student không self-register/join/leave; không Lecturer tạo lớp. Tích hợp feed/calendar/notification như kế hoạch.
- **G2:** migration mới và contract/security/integration tests cho cross-school, cross-class, AUTO/MANUAL, bulk idempotency, activation expiry/replay, transfer/archive; CI/Compose.
- **G3:** tài liệu có grant và thu hồi, notes/bookmarks và chat lịch sử riêng tư, AI Tutor chỉ ở lớp hiện hành.
- **G4:** assessment draft/approval, grade proposal/approval, chuyển lớp với pending submission/attempt, lịch sử/phúc khảo.
- **G5:** analytics lịch sử và sửa điểm, yêu cầu dữ liệu Admin xử lý có audit, báo cáo PDF/Excel.
- Các dòng checklist cũ về join/approve/reject, Lecturer enrollment, owner transfer/archive và public Student registration được **thay thế** bởi baseline này; các phần code hiện có chưa được coi là hoàn tất nghiệp vụ mục tiêu.

## Backlog & Hiện trạng đồng bộ 4/5 Services (`2026-11-22`)

| Giai đoạn / Service | Hiện trạng mã nguồn & kiểm thử đã xác minh (`2026-11-22`) | Hạng mục còn mở (chưa tự đánh dấu xong) |
|---|---|---|
| **G1–G2 — Core** (`services/core/`) | Head `0015`; `ruff check` sạch; `290 passed, 195 skipped` (SQLite/app suite; `195` ca PostgreSQL bỏ qua khi chưa đặt `TEST_DATABASE_URL`); `identity/public.py` coverage `100%`; bổ sung `manage_class_documents`, `/internal/v1/auth/introspect`, `PUT /internal/v1/calendar/learning-deadlines`, `POST /internal/v1/notifications/learning-events` | Chạy lại full PG16 `TEST_DATABASE_URL` + full `TP-01`; policy `OD-02`/`OD-03` (`DELETE`/retention) |
| **G3 — Document** (`services/document/`) | P0/P1 hoàn chỉnh: head `0001`; `ruff` (54 files) sạch; `99 passed` (IDP 5 định dạng, `/accept`, grants, reader/notes/bookmarks, `active-grants`, `/canonical`, outbox); Compose E2E lịch sử `13/13 PASS` (`TASK-017H`) | Chạy lại full PG16 (`TEST_DATABASE_URL`), cập nhật `Bao_cao_DATN.docx` (`TASK-017F`), pha P2 Cloud/GCS (`TASK-017I`) |
| **G3 — AI** (`services/ai/` + `services/rag/`) | Head `0002_ai_quiz_slot_meta`; `ruff` (58 files) sạch; `39 passed, 8 skipped` (`test_document_client.py` xác minh `ActiveGrantsResponse` + legacy `GrantSnapshot` + fail-closed `503`); nối Core + Learning (`D6`, export, `explain-mistake`, `grade-hint`) + Web (`s.tutor`, `t.tutor`, `s.history`, Quiz) | Consumer bất đồng bộ `document.version.published` → `/canonical` + bật `DOCUMENT_MODE=http` / `LLAMA_MODE=local` trên corpus thật; benchmark `QAS-06` (`>= 100` câu hỏi GGUF thật) |
| **G4 — Learning** (`services/learning/`) | Head `0004_grades_appeals_adjustments`; `ruff` sạch; `34 passed, 1 skipped` (với `PYTHONPATH=services`, gồm `QAS-03` 1.008 concurrent submits, ASGI wire test Core ↔ Learning ↔ AI và HTTP wire `ActiveGrantsResponse` Document → Learning Practice Editor); `compose.full.yaml` bật `LEARNING_DOCUMENT_MODE=http` | Chạy `LEARNING_TEST_DATABASE_URL` PostgreSQL 16; chốt product decisions `LD-01..LD-08`; benchmark `QAS-05` theo `TP-01` |
| **Web (`apps/web/`)** | `npm run check` sạch boundaries, TypeScript, **`314/314` unit tests pass**; `NEXT_PUBLIC_DATA_MODE=live npm run build` build sạch `32/32` static + dynamic routes (`check:release` sạch). Đã đồng bộ dashboard (`s.home`, `t.home`, `s.overview`, `t.overview`), trích dẫn `s.reader?page=...`, `classHasSources` & `quickNotes` thực, cô lập `503` theo từng dịch vụ | Browser E2E tổng thể 4 service chạy sống đồng thời qua Compose (`core:8000`, `document:8001`, `ai:8002`, `learning:8003`, `web:3000`) |
| **G5 — Learner Intelligence** | `DEFERRED / NOT IMPLEMENTED` (`TASK-020`); giữ ẩn `s.progress`, `t.analytics`, `a.reports` trên UI live (`route-availability.ts`) | Thiết kế chi tiết + triển khai `services/learner_intelligence/`, báo cáo PDF/Excel, đánh giá `QAS-11` |

[Danh mục task](../../../tasks/README.md) ghi hiện trạng và phụ thuộc của `TASK-001–020` (đã đồng bộ ngày `2026-11-22`). Các checklist nghiệm thu G1–G5 và quyết định còn mở vẫn là cổng xác nhận chính thức trước khi công bố hoàn tất toàn hệ thống.

## Cập nhật hiện trạng triển khai Production (`2026-12-23`)

Toàn bộ 5 backend microservices + Gateway + Web/BFF đã được triển khai và kiểm chứng chạy thực tế trên Production (`https://lumiforbrightfuture.io.vn`, Cloud Run `asia-southeast1`, Neon PostgreSQL 16, GCS, Vercel):

| Thành phần | Trạng thái thực tế (`2026-12-23`) |
|---|---|
| **Core (`lumi-mvp-core`)** | Live `200 OK`: Auth/JWT, RBAC, Admin users/catalog/classes/homerooms (`AUTO`/`MANUAL` sync), Feed, Calendar, Notifications, Audit Events, Data Requests. |
| **Document (`lumi-mvp-document`)** | Live `200 OK`: Library, `/documents/policy`, LibreOffice PDF preview giữ nguyên định dạng gốc, Cloud Tasks delayed auto-followup (không cần cron), ClamAV auto-refresh 3 ngày/lần, Personal Notes & Document Bookmarks (migrations `0003`–`0004`). |
| **AI & RAG (`lumi-mvp-ai`)** | Live `200 OK`: Vision OCR `google/gemini-3.8-flash` (`1600px`, mô tả hình học), Tutor Socratic (`STEP_BY_STEP` & `QUICK_QA`, khóa tiết lộ đáp án ở câu hỏi phụ trong phiên step, khóa đúng tài liệu đích theo tên đề/trang 1), đổi tên nhanh (`PUT`) & xóa hội thoại (`DELETE`), Exam Studio. |
| **Learning (`lumi-mvp-learning`)** | Live `200 OK`: Activities, Assessments (khóa Tutor D6), Assignments, Practices, Grading Queue, Question Bank, Class/Student/School Analytics & Recommendations. |
| **Notification (`lumi-mvp-notification`)** | Live trên Cloud Run cùng `event_inbox` & worker. |
| **Web / BFF (`apps/web`)** | Live trên Vercel Production (`https://lumiforbrightfuture.io.vn`): `npm run check` đạt **`381/381` unit tests**, trang Landing `/gioi-thieu`, font `Be Vietnam Pro`, bộ linh thú Lumi tương tác (PR #55), đồng bộ dữ liệu real-time không cần F5, KaTeX `$1$`, UI đổi tên & xóa hội thoại. |
