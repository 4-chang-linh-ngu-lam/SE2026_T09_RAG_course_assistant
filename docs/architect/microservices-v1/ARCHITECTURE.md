# Kiến trúc Microservices v1

**Trạng thái:** CẬP NHẬT ĐỒNG BỘ 4/5 SERVICES (`Core`, `Document`, `AI`, `Learning` ĐÃ TRIỂN KHAI; `Learner Intelligence` PROPOSED; đã đồng bộ code quyết định nghiệp vụ 2026-12-13 & P0-1..P0-7) · **Ngày:** 2026-12-13

## 1. Cấu trúc và stack
**Một Monorepo**, năm Microservices. Next.js Web (`apps/web`) gọi các API có phiên bản qua BFF proxy tách miền (`/api/v1/*` định tuyến theo operation cho Core/Document, `/api/ai/v1/*` cho AI, `/api/learning/v1/*` cho Learning). Bốn backend service đang chạy đều dùng Python 3.12, FastAPI, PostgreSQL 16 (SQLAlchemy 2 / Alembic cô lập schema `core`, `document`, `ai`, `learning`), Docker Compose (`compose.yaml` + `compose.full.yaml`).

```mermaid
flowchart LR
  U[Student / Lecturer / Admin] --> W[Next.js Web :3000]
  W -->|/api/v1 Core ops| C[Core :8000]
  W -->|/api/v1 Doc ops| D[Document :8001]
  W -->|/api/ai/v1 SSE & JSON| A[AI host :8002 / :8001]
  W -->|/api/learning/v1 JSON & upload| L[Learning :8003]
  W -. deferred G5 .-> I[Learner Intelligence PROPOSED]
  C --> DB[(PostgreSQL 16: core / document / ai / learning)]
  D -. auth introspect & access check .-> C
  A -. users/me & class access .-> C
  A -. active-grants & locate .-> D
  A -. D6 lock & quiz export .-> L
  L -. users/me, access, deadlines, notifications .-> C
  L -. active-grants .-> D
  L -. explain-mistake & grade-hint .-> A
```

## 2. Ownership
| Service | Schema / Lưu trữ | Sở hữu dữ liệu | Tài liệu |
|---|---|---|---|
| Core | Schema `core` + worker | User, Role, Session, School, AcademicYear, HomeroomClass/Roster, SubjectClass, TeachingAssignment, Membership, Feed, Comment, Calendar, Notification, Core audit/admin | [DESIGN](core/DESIGN.md) · [API](core/API_CONTRACT.md) |
| Document | Schema `document` + `document_data` + worker | Library, File, DocumentVersion (IDP 5 định dạng), ClassDocumentGrant, notes/bookmarks gắn nguồn, canonical artifacts, outbox | [DESIGN](document/DESIGN.md) · [API](document/API_CONTRACT.md) |
| AI | Schema `ai` + index root + worker | TutorConfig, Conversation, Message, StepSession, GenerationProvenance, QuizJob, QuizItemDraft, IndexedDocumentVersion | [DESIGN](ai/DESIGN.md) · [API](ai/API_CONTRACT.md) |
| Learning | Schema `learning` + `learning_blobs` + worker | QuestionBank (`question_items`), Activity/Version (Practice, Assessment, Assignment), Attempt, Submission, Grade/Revision, Appeal, ScoringAdjustment, deadline chính thức | [DESIGN](learning/DESIGN.md) · [API](learning/API_CONTRACT.md) |
| Learner Intelligence | *Chưa triển khai (G5)* | Evidence, MasterySnapshot, Recommendation, báo cáo tổng hợp PDF/Excel | [TASK-020](../../../tasks/TASK-020-learner-intelligence-service.md) |

**Deadline:** Learning là nguồn chính thức, Core Calendar chỉ hiển thị bản chiếu; thay đổi deadline phải thông báo (L3). **Notes/bookmarks:** Document sở hữu, giữ ghi chú tự viết và che nguồn bị thu hồi (H6/L6/O2).

## 3. Giao tiếp và dữ liệu
- Core PostgreSQL schema `core`; các service dùng schema/credential riêng nếu dùng cùng PostgreSQL instance. Không foreign key hoặc SQL trực tiếp xuyên service.
- REST/HTTP JSON có version, OpenAPI, mã lỗi, correlation ID, pagination. Internal access-check bắt buộc service authentication, scope và kiểm tra quyền hiện hành.
- Event liên service cho dữ liệu dẫn xuất; transactional outbox ở nguồn cho sự kiện quan trọng, consumer idempotent và xử lý retry/out-of-order.
- Khi Core không xác minh được membership hoặc Document không xác minh được grant, thao tác nhạy cảm **fail closed**.
- Không log token, mật khẩu, chat riêng tư hay nguyên văn tài liệu. Admin can thiệp có audit, không mặc định có quyền đọc chat.
- Docker Compose là môi trường triển khai ban đầu, không mặc nhiên bảo đảm HA/zero downtime. CI GitHub Actions, health check và test unit/integration/contract cho từng service.

## 4. Luồng chính
1. Admin cấp Student và tạo roster lớp hành chính → Core đồng bộ ghi danh AUTO hoặc quản lý MANUAL → thông báo; không có join code trong MVP.
2. Lecturer chia sẻ tài liệu ở Document → xử lý phiên bản → AI chỉ truy hồi nguồn có grant hiện hành và lớp có quyền.
3. AI Tutor gắn lớp, trích dẫn nguồn tin cậy hoặc nói rõ thiếu căn cứ; mặc định tắt kiến thức chung (`GD-02`, nếu giáo viên bật thì cho phép trả lời độc lập có gắn nhãn ngoài tài liệu lớp); `QUICK_QA` bài tập chỉ hướng dẫn, `STEP_BY_STEP` chỉ mở lời giải sau N lần thử hợp lệ (`GD-06`); archived không hỏi AI mới.
4. Learning lưu đề/attempt/grade/deadline, AI không quyết định điểm chính thức; hỗ trợ 5 loại câu hỏi D2 (gồm `true_false_4` THPT 2025 và `short_essay` tách `model_answer`/`grading_rubric`); phát event sửa điểm cho Learner Intelligence.
5. Learner Intelligence chỉ kết luận có bằng chứng; ẩn thống kê AI Tutor nhóm nhỏ theo O6.

## 5. Phạm vi thiết kế & Hiện trạng từng service
- **Core (`services/core`):** [DESIGN](core/DESIGN.md), [API](core/API_CONTRACT.md), [FOLDER_STRUCTURE](core/FOLDER_STRUCTURE.md) — đã triển khai đầy đủ G1–G2 và bổ sung `manage_class_documents`, `POST /internal/v1/auth/introspect`, `PUT /internal/v1/calendar/learning-deadlines`, `POST /internal/v1/notifications/learning-events`.
- **Document (`services/document`):** [ADR-002](ADR-002-document-service.md), [DESIGN](document/DESIGN.md), [API](document/API_CONTRACT.md), [EVENT_CONTRACT](document/EVENT_CONTRACT.md), [FOLDER_STRUCTURE](document/FOLDER_STRUCTURE.md) — đã triển khai P0/P1 (uploads, IDP worker 5 định dạng, `/accept`, grants, reader/notes/bookmarks, `active-grants`, `/canonical`, outbox).
- **AI (`services/ai` + `services/rag`):** [DESIGN](ai/DESIGN.md), [API](ai/API_CONTRACT.md), [FOLDER_STRUCTURE](ai/FOLDER_STRUCTURE.md), [RAG engine DESIGN](rag/DESIGN.md) — đã triển khai Tutor 2 chế độ, TutorConfig, Quiz proposals/jobs/export, D6/explain/grade-hint, worker phục hồi treo/retry export, `HttpDocumentClient` tương thích `ActiveGrantsResponse`. Document worker relay outbox sang AI (`document.version.published` → `POST /index/build`, trả `202` và ai-worker build; thu hồi/xóa → `grant-invalidation`); phiên bản đang được cấp quyền mà AI chưa có dòng index được AI tự xếp hàng build. Còn mở benchmark `QAS-06` trên GGUF thật.
- **Learning (`services/learning`):** [DESIGN](learning/DESIGN.md), [API](learning/API_CONTRACT.md), [EVENT_CONTRACT](learning/EVENT_CONTRACT.md), [FOLDER_STRUCTURE](learning/FOLDER_STRUCTURE.md) — đã triển khai L0–L4 (Practice, Assessment, Assignment, Grading/Appeals/`M4`), đồng bộ deadline/notification sang Core, `HttpDocumentClient` đọc `ActiveGrantsResponse` từ Document, và `HttpAiClient` cho giải thích/gợi ý chấm; còn mở chạy PG16 đầy đủ trên DB live và benchmark `QAS-05`.
- **Learner Intelligence:** [TASK-020](../../../tasks/TASK-020-learner-intelligence-service.md) — vẫn ở giai đoạn `G5` (`PENDING / DEFERRED`).

### Phụ thuộc vận hành giữa các service
| Phụ thuộc | Khi bên được gọi lỗi hoặc chậm |
|---|---|
| AI Tutor & Practice → Learning `assessment-lock` (D6, LD-06) | Fail closed đã chốt 2026-12-13: Learning không trả lời thì AI trả `503` (không mở Tutor khi chưa xác minh được không có bài kiểm tra chính thức). **Đã đồng bộ code 2026-12-13:** khóa toàn bộ trợ giúp AI tích hợp (lượt Tutor mới, đọc lịch sử chat cũ `GET /messages`, Practice `check`/`explain-mistake`) và trả kèm mã `ASSESSMENT_LOCK_ACTIVE` + `active_assessment_id`/`active_assessment_title` để UI báo rõ bài thi đang khóa cho học sinh. |
| Learning → AI `explain-mistake` / `assignment/grade-hint` | Hạn chót lồng nhau: Web `30 s` > Learning `LEARNING_AI_TIMEOUT_SECONDS` (`25 s`) > AI `AI_INTERNAL_DEADLINE_SECONDS` (`20 s`). Quá hạn: giải thích quay về lời giải thích đã duyệt; gợi ý chấm trả `503`. **Phạm vi MVP `grade-hint` chốt 2026-12-13 (`D5`/`F1`):** chỉ đọc đề bài + `submission_note` (hiển thị giới hạn trên UI); đọc tệp PDF/ảnh thuộc hậu MVP. |
| Document worker → AI `index/build`, `grant-invalidation` | AI trả ngay (`202`/`204`); timeout `AI_CLIENT_TIMEOUT_SECONDS` (`15 s`), lỗi thì sự kiện ở lại outbox và retry có backoff. Worker chưa cấu hình AI giữ nguyên các sự kiện dành cho AI (`OUTBOX_CONSUMER_UNCONFIGURED`) đến khi có worker cấu hình AI. |
| AI → Document `locate` | Gửi `projection_version`; lệch phiên bản chiếu thì Document trả `409` và trích dẫn không có số trang, không gắn sai trang. |

Test hợp đồng chạy thật: `services/learning/tests/test_cross_service_wire.py` (Learning ↔ AI ↔ Core, nạp app thật trong cùng tiến trình) và cặp `services/document/tests/test_ai_contract.py` ↔ `services/ai/tests/test_document_contract.py` (payload mẫu do bên phát sở hữu, mỗi bên kiểm bằng model của mình).

[Business Rules](../BUSINESS_RULES.md) · [ADR-001](ADR-001.md) · [ADR-002](ADR-002-document-service.md) · [Roadmap](IMPLEMENTATION_ROADMAP.md).

## Điều chỉnh miền sản phẩm Lumi
Phạm vi MVP: lớp chính khóa THCS/THPT (khối 6–12). `Student`/`Lecturer` trong sơ đồ là tên role kỹ thuật; UI dùng “Học sinh”/“Giáo viên”. Nhà trường nhận báo cáo thông qua Admin, không có tài khoản riêng. Kiến trúc năm service và ownership không thay đổi.

- **Core:** lớp môn học gắn môn, khối, năm học, lớp hành chính (nếu có); ghi danh AUTO/MANUAL do Admin quản lý, không dùng mã tham gia lớp; học sinh không tự rời lớp chính khóa. Classroom Admin/access, Social và Notification có triển khai; tích hợp Learning và mapping School legacy còn pending. Notification worker là process riêng dùng cùng image/schema Core, không phải microservice thứ sáu.
- **Document:** tài liệu và quyền chia sẻ tiếp tục theo lớp môn học; có thể lọc theo khối/môn qua metadata Core, không suy diễn quyền truy cập từ metadata.
- **AI:** hướng dẫn theo khối lớp, tách biệt hướng dẫn bài tập khỏi cờ xem lời giải (`GD-06`), kiến thức chung có nhãn phân biệt (`GD-02`), khóa toàn diện trong kiểm tra chính thức (`D6`); truy hồi và trích dẫn vẫn theo quyền hiện hành; endpoint `topic-summary` cũ (`F3`/`K5` risk) đã tắt mặc định sau `AI_LEGACY_TOPIC_SUMMARY_ENABLED=false` (`404`, `P0-6`).
- **Learning:** Practice/Assessment/Assignment giữ phân biệt điểm; hỗ trợ 5 loại câu hỏi `D2` (`model_answer` vs `grading_rubric` cho `short_essay`), Practice tự đối chiếu `short_essay` và lưu lần check đầu cho analytics (`D3`/`E3`/`J2`); giáo viên chính có thể tự công bố Assessment kèm audit (`LD-09`) nhưng sửa điểm đã công bố giữ `SELF_APPROVAL_FORBIDDEN` (lớp 1 GV chuyển Admin ngoại lệ `I6`); giáo viên phối hợp được chấm bài theo phân công.
- **Learner Intelligence:** phân tích theo bằng chứng, diễn đạt hỗ trợ học tập, tránh nhãn bất lợi đối với học sinh.

Việc triển khai yêu cầu cập nhật Core Design/API, migration và contract test; không xem ghi chú này là bằng chứng chức năng đã chạy.


## Tác động liên service (DECIDED nghiệp vụ; chi tiết event/API PROPOSED)
- Core sở hữu school/homeroom/subject class/roster, teaching assignment, enrollment mode, identity, transfer/archive; phát sự kiện versioned/idempotent khi membership/teacher assignment thay đổi.
- Document kiểm tra quyền nguồn hiện hành, kể cả khi Student có quyền đọc ghi chú hoặc hội thoại lịch sử; nguồn bị thu hồi không mở lại qua citation/bookmark.
- AI tách quyền đọc chat riêng tư của chủ chat, chia sẻ chủ động, và quyền hỏi RAG mới theo lớp ACTIVE + document grant; Admin/Lecturer không đọc chat mặc định.
- Learning giữ submissions/grades/appeals và trạng thái attempt khi chuyển lớp; giáo viên chính phê duyệt thao tác nhạy cảm, đồng giáo viên chỉ chấm theo phân công.
- Learner Intelligence tiêu thụ bằng chứng đã sửa/được xác nhận, không xóa lịch sử khi chuyển lớp; analytics nhóm nhỏ bảo vệ riêng tư.
- school_id là chuẩn bị multi-school, **không** có UI/role quản trị đa trường MVP; tenant boundary phải được kiểm tra backend.
