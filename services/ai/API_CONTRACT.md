# Hợp đồng AI · Giai đoạn 1

> **Tài liệu kiến trúc đồng bộ:** xem thêm [docs/architect/microservices-v1/ai/API_CONTRACT.md](../../docs/architect/microservices-v1/ai/API_CONTRACT.md), [DESIGN.md](../../docs/architect/microservices-v1/ai/DESIGN.md) và [FOLDER_STRUCTURE.md](../../docs/architect/microservices-v1/ai/FOLDER_STRUCTURE.md).

## HTTP

| Method / path | Kết quả |
|---|---|
| `GET /health/live` | `200`, `{"status":"live"}`. |
| `GET /health/ready` | `200` với `status: "ready"`, `db: "connected"`, `scheduler` gồm `busy`, `slots`, `waiting`, `wait_p95_seconds`, và `llama` là `"disabled"`, `"connected"` hoặc `"configured"`. Với provider OpenAI-compatible, AI gọi `GET /models`. Danh mục hợp lệ trả `"connected"`, provider trả 404/405 cho endpoint này thì báo `"configured"`. Lỗi xác thực, kết nối hoặc danh mục sai trả 503. `503 SERVICE_UNAVAILABLE` khi thiếu migration DB hoặc llama-server đã bật trả lỗi, timeout hay chưa sẵn sàng. Mode `disabled` dùng để khởi động khung service. |

`X-Correlation-ID` là UUID trên mọi phản hồi HTTP. Service cấp UUID mới nếu header vào thiếu hoặc sai định dạng. Lỗi từ handler có dạng `{"error":{"code":"…","message":"…","correlation_id":"…"}}`, với thông báo tiếng Việt, không đính kèm đầu vào lỗi hay nội dung upstream.

## Kiểm tra phụ thuộc

- **Core.** AI không tự giải mã user token. AI gọi CORE-10 `POST /internal/v1/auth/introspect` bằng Service JWT RS256 (`aud=core`, scope `core:auth:introspect`, caller `ai`) và CORE-04 `POST /internal/v1/authorization/check` (`aud=core`, scope `core:check_access`, action `AI_QUERY`). Phiên bị thu hồi, token không hoạt động hoặc Core không xác minh được đều fail closed. Các teacher-only TutorConfig/public Quiz flows chưa được Core cấp phép cho `AI_QUERY`, nên không mở quyền teacher qua legacy X-Service-Key.
- **Document.** `GET /internal/v1/classrooms/{classroom_id}/rag-scope` dùng Service JWT (`aud=document`, scope `document:rag_scope:read`, caller `ai`). Mỗi citation/job source được revalidate qua `POST /internal/v1/rag-scope/validate` (`document:rag_scope:validate`). File download chỉ chạy trong ingestion job qua `GET /internal/v1/versions/{version_id}/file`, JWT scope `document:file:read` và `X-Ingestion-Job-ID`; AI kiểm tra checksum. Recovery corpus gửi yêu cầu re-ingest exact active version qua Document-owned jobs (`document:index:rebuild` / `document:index:rebuild:status`); Document vẫn cấp job-scoped file access và cập nhật `index_ref` sau khi AI publish. Endpoint recovery mới cần owner/runtime acceptance. Không có canonical JSON endpoint; rebuild không phụ thuộc canonical route.
- Corpus incompatibility có durable AI recovery identity; AI gọi Document-owned reindex request/status adapter bằng key mới tách khỏi terminal ingestion key. Document chỉ tạo job nếu document/version vẫn ACTIVE, đang là active RAG version, có active grant và expected `index_ref` chưa đổi; file vẫn được worker lấy bằng job-scoped contract hiện có. Document cập nhật `index_ref` sau khi AI publish. Đây là integration proposal mới cần Document/AI owner acceptance và PostgreSQL restart/concurrency evidence.
- **Learning.** D6 là POST `/internal/v1/assessment-policy/check` với `{user_id,classroom_id,action:"AI_TUTOR"}` và JWT (`aud=learning`, scope `learning:assessment-policy:check`, caller `ai`). Chỉ `policy=ALLOW` mới chạy; BLOCK chặn và dependency/protocol failure là unavailable. Durable generation/grading dùng `POST /internal/v1/question-generation-jobs` / `/internal/v1/grading-jobs`, poll GET theo `ai_job_id`, với caller `learning` và submit/status scopes tương ứng. Câu hỏi AI là draft cần teacher review; grade AI là suggestion có `teacher_confirmation_required=true`; AI không xuất bản điểm.

## API Tutor

Các đường dẫn sau bắt đầu bằng `/api/v1` và dùng Bearer từ Core.

| Method / path | Request và kết quả |
|---|---|
| `POST /classes/{class_id}/tutor/conversations` | `{title,default_mode?}` → `201 {id}`. Mode mặc định là `QUICK_QA`, mode còn lại là `STEP_BY_STEP`. Cần quyền hỏi AI và kết quả kiểm tra D6. |
| `GET /classes/{class_id}/tutor/conversations` | `200` danh sách hội thoại của chính học sinh theo lớp, mới nhất trước. `limit` mặc định 50, tối đa 100. |
| `GET /tutor/conversations/{conversation_id}/messages` | `200` tối đa `limit` tin nhắn gần nhất theo thứ tự thời gian. Che claim và nguồn đã mất quyền. StepSession chỉ lưu phía server. |
| `POST /tutor/conversations/{conversation_id}/messages` | `{operation?,mode?,text?,retry_of_message_id?}` → `200 text/event-stream`. `ASK` mặc định, giới hạn 2000 ký tự ở QUICK_QA và 600 ở STEP_BY_STEP. `CHECK` nhận tối đa 500 ký tự. `HINT` và `REVEAL` dùng phiên STEP_BY_STEP hiện tại, body để trống trường `text`. `REVEAL` cần TutorConfig cho phép. Hội thoại nhiều lượt tự động gọi `qa.condense` và `qa.route` với lịch sử đã che quote từ nguồn bị thu hồi; gửi `retry_of_message_id` (chỉ hợp lệ với `operation: "ASK"`) trỏ tới tin nhắn `USER` trước đó trong cùng hội thoại để tạo lại phản hồi không trùng lặp tin nhắn hỏi. Mode mặc định lấy từ hội thoại. |
| `POST /tutor/conversations/{conversation_id}/messages/{message_id}/stop` | `200 {stopped}`. Giá trị `true` nghĩa là vừa chuyển tin nhắn đang chạy sang STOPPED. |
| `GET /classes/{class_id}/tutor/config` | `200` cho giáo viên được phân công. Trả trường của TutorConfig và `version`; bản mặc định có `version: null`. |
| `PUT /classes/{class_id}/tutor/config` | `{allow_general_knowledge,hint_reveal_after,allow_solution_reveal,guidance_level,max_answer_words,expected_version}` → `200` cấu hình đã lưu. Gửi `expected_version: null` khi tạo lần đầu. Phiên bản cũ trả `409`. |

SSE dùng `event: start` với `{"message_id":"…" }` và `event: message` với DTO tin nhắn ở trạng thái COMPLETED, STOPPED hoặc FAILED (với `rendered.step.state` gồm `PLANNED`, `HINT`, `IN_PROGRESS`, `SOLVED`, `REVEALED`). Khi câu trả lời chưa đủ căn cứ để tổng hợp trực tiếp nhưng truy hồi tìm thấy vị trí liên quan đã qua kiểm chứng đa nhánh và dịch vụ `locate` xác thực được `document_id` cùng `page`/`slide >= 1`, `rendered.status == "insufficient_evidence"` có thể kèm tối đa 1 claim con trỏ mang câu chữ từ chối và tối đa 2 trích dẫn trên các trang khác nhau. `StepSession` v2 (`qa-step-plan-2` + `qa.step_turn`) giữ nguyên định dạng SSE và `rendered.step` bên ngoài, lưu trạng thái v2 trong `plan` phía server để tương thích ngược hoàn toàn với phiên v1. Lỗi quyền, D6, dữ liệu hoặc phụ thuộc khi tiếp nhận trả ErrorEnvelope trước HTTP 200. Sau sự kiện start, kết quả được kiểm tra phiên, quyền và grant lại trước khi lưu và phát. Stop ghi STOPPED có điều kiện và báo hủy cho producer; lệnh llama.cpp đang chạy có thể tiếp tục đến khi trả về hoặc hết timeout. Tin nhắn `STREAMING` mồ côi quá `AI_STALE_OPERATION_SECONDS` được phục hồi về `FAILED` khi khởi động dịch vụ hoặc trong chu kỳ worker nền.

## API Quiz

Public AI Quiz routes trong PR #52 không được đăng ký trong API app vì chúng có wire contract export trực tiếp sang Learning không được chấp nhận. Learning là caller duy nhất của durable question-generation job API bên dưới; AI dùng quiz generation engine nội bộ để sinh drafts, còn Learning thực hiện xác nhận nguồn, lưu Question Bank versions và bắt buộc teacher review. Các RAG quiz algorithms và unit tests vẫn được giữ.

| Method / path | Request và kết quả |
|---|---|
| `POST /proposals` | `{scope,total,purpose?,subject?,language?,options?}` → `200` ma trận đề xuất P1 gồm `section,type,level,count`. |
| `GET /jobs` | `limit` (1..50, mặc định 20) → `200` danh sách các job của lớp, mới nhất trước. |
| `POST /jobs` | Cùng payload với proposal, thay `total` bằng `matrix` → `202 {id,status:"QUEUED"}`. Job cũng được hàng đợi nền `ai-worker` nhận xử lý lại sau khởi động hoặc lỗi tạm thời. |
| `GET /jobs/{job_id}` | `200` với trạng thái, tiến độ và mã lỗi công khai nếu có. |
| `GET /jobs/{job_id}/items` | `200` danh sách draft. `item` được đặt thành `null` khi nguồn không còn quyền. |
| `POST /items/{draft_id}/review` | `{decision,reason?,edited_item?}` → `200 {status}`. Quyết định gồm `accept`, `edit`, `reject`, `regenerate`. |
| `POST /items/{draft_id}/regenerate` | Sinh lại ngay lập tức đúng một slot draft đang ở trạng thái `REGENERATE` (sau khi review `regenerate`; trạng thái khác trả `409`) theo ưu tiên P1, xóa `reviewer_id`/`review_reason` và cập nhật metadata slot. |
| `POST /items/{draft_id}/export` | `200` receipt Learning cho draft đã duyệt. Nếu Learning lỗi, trả `503`, draft giữ EXPORT_PENDING để API hoặc `ai-worker` retry với cùng khóa `Idempotency-Key`. |

`scope` là mảng `{document_version_id,section_paths?}`; bỏ `section_paths` để dùng cả phiên bản. `purpose` nhận PRACTICE hoặc ASSESSMENT_DRAFT. Các loại item gồm `single_choice`, `multiple_choice`, `true_false_4`, `short_answer`. Mức nhận `biet`, `hieu`, `van_dung`. Tổng số câu mỗi đề tối đa 100. Worker nền `python -m app.background_worker` thu hồi job `RUNNING` treo, chạy lại job `QUEUED` và retry `EXPORT_PENDING`. Job gặp lỗi phụ thuộc 503 hoặc model bận được xếp lại hàng đợi một lần và dùng các slot đã lưu. Nếu lỗi lặp lại, job chuyển FAILED. Mỗi lượt chạy có mã riêng để chỉ worker hiện tại được ghi tiến độ, lưu draft và kết thúc job. Lượt Tutor và job quiz đang xử lý cập nhật nhịp hoạt động trong DB. Khi thử xuất lại, worker kiểm tra phân công hiện hành của giáo viên đã duyệt qua Core và quyền nguồn qua Document. Mất quyền chuyển draft sang `BLOCKED`, lỗi xác minh tạm thời giữ `EXPORT_PENDING`.

## API nội bộ của AI

| Method / path | Request và kết quả |
|---|---|
| `POST /internal/v1/ingestion-jobs` | Caller `document`, `aud=ai`, `scope=ai:ingestion:submit`, `Idempotency-Key == local_job_id`. Response `202 {job_id,local_job_id,document_id,version_id,status,index_ref,index_ready,error_code}`. Same key+payload returns the same remote identity; payload conflict returns `409`. |
| `GET /internal/v1/ingestion-jobs/{job_id}?local_job_id=` | Caller `document`, `aud=ai`, `scope=ai:ingestion:status`. Returns the persisted job identity and state. AI worker fetches only the exact job-scoped Document file, checks SHA-256, runs IDP with publish gate, then atomically publishes an index and job `SUCCEEDED`. Stale leases requeue the same job identity; the source is never indexed on checksum or publish-gate failure. |
| `POST /internal/v1/question-generation-jobs` | Caller `learning`, `aud=ai`, `scope=ai:question-generation:submit`, idempotency key equals local `job_id`; response `202 {ai_job_id}`. AI uses its existing quiz-generation pipeline and returns teacher-review drafts. Request validation accepts only `SINGLE_CHOICE`, `MULTIPLE_CHOICE`, `TRUE_FALSE` and `biet|hieu|van_dung`; unsupported type/difficulty is rejected with HTTP 422 before durable enqueue. `SHORT_ESSAY` generation remains unavailable; manual Learning authoring/grading is unaffected. |
| `GET /internal/v1/question-generation-jobs/{ai_job_id}` | Caller `learning`, `aud=ai`, `scope=ai:question-generation:status`; `200 {ai_job_id,status,result,error_code}`. |
| `POST /internal/v1/grading-jobs` | Caller `learning`, `aud=ai`, `scope=ai:grading:submit`, idempotency key equals local `job_id`; response `202 {ai_job_id}`. Essay grading returns only suggestions requiring teacher confirmation. |
| `GET /internal/v1/grading-jobs/{ai_job_id}` | Caller `learning`, `aud=ai`, `scope=ai:grading:status`; `200 {ai_job_id,status,result,error_code}`. |
| `/internal/v1/explain-mistake`, `/internal/v1/assignment/grade-hint` | Caller `learning`, `aud=ai`, `scope=ai:grading:submit`; advisory only, no Learning write or grade publication. |
| `POST /internal/v1/classes/{class_id}/tutor/topic-summary` | Caller `learning`, `aud=ai`, `scope=ai:analytics:export`. Requires explicit Learning trust/issuance configuration; analytics integration remains partial until accepted owner policy and runtime tests. |

Các route dành cho Learning nhận `school_id` và `class_id` dạng UUID, xác thực qua
Service JWT và từ chối trường ngoài hợp đồng, kể cả `student_id`. Learning loại bỏ thông tin
định danh học sinh khỏi nội dung gửi đi, kiểm tra quyền
người dùng và chỉ gọi giải thích sau khi học sinh đã nộp câu trả lời Practice. `grade_level`
nhận số nguyên từ 6 đến 12 hoặc `null`. Mỗi phần tử của `pinned_evidence` tham chiếu `source_id` và
`source_spans` dùng offset trên toàn văn bản chuẩn hóa, dạng `[{start,end,source_id?,page?}]` hoặc cặp `[start,end]` cho từng span. Pin có thể kèm `document_id` và
`document_version_id`. Offset tính theo ký tự trong văn bản chuẩn hóa, với `end` là cận loại
trừ. AI kiểm tra grant của lớp và dùng đúng các đoạn đã ghim trong corpus đã công bố.
Nếu llama bị tắt, hàng đợi bận, tạo nội dung lỗi hoặc nguồn ghim không dùng được, AI trả
`{explanation: approved_explanation hoặc null, evidence: [], fallback: true}`. Route gợi ý chấm
bài chỉ trả hướng dẫn đối chiếu bài nộp và giới hạn của ghi chú.

Các route có OpenAPI tại `/docs`. Core/Document/Learning adapters đều ký Service JWT qua package chia sẻ; không bật trust chỉ nhờ biến môi trường trống, cần provision issuer/kid/public keys cho từng môi trường. Tutor cần CORE-10 + CORE-04 AI_QUERY, D6 ALLOW và current Document rag-scope validation trước khi ghi kết quả. AI ingestion jobs được lưu trong AI database; worker lấy file theo ingestion job ID, xác minh checksum, parse Canonical bằng IDP với publish gate, kiểm tra corpus compatibility và publish index/job success cùng transaction. Learning question/essay jobs được lưu theo local job UUID và idempotency key; quiz drafts/grade suggestions không được công bố bởi AI. Teacher Config remains fail-closed vì Core CORE-04 hiện chưa cấp action teacher cho caller AI. Page-level citation locator/canonical fetch chưa có Document route nên không được gọi; nếu index/canonical fallback không sẵn, request trả unavailable.

## Dữ liệu thuộc AI

| Bảng | Ràng buộc |
|---|---|
| `ai.tutor_configs` | Một bản ghi mỗi lớp, giữ trường và người cập nhật. Kiểm tra phiên bản khi ghi, trả xung đột nếu bản ghi đã đổi. |
| `ai.conversations`, `ai.messages` | Hội thoại thuộc người dùng, lớp và trường. Retry chỉ trỏ tới message trong cùng hội thoại. StepSession lưu phía server. DTO lịch sử kiểm tra nguồn hiện hành và che claim/quote/location khi nguồn mất quyền. Admin hoặc giáo viên không được đọc chat riêng tư của người khác. |
| `ai.generation_provenance` | Hash SHA-256, định danh task, seed, số lần thử, trạng thái, mã và số liệu thời gian/token. Giá trị đi qua bộ lọc mã cố định; không giữ nguyên văn prompt, response hoặc quote. |
| `ai.indexed_document_versions` | Giai đoạn 1 dùng một nguồn văn bản chuẩn hóa cho một document version. Mở thử corpus bằng retriever và so SHA-256 của nguồn trước khi đổi con trỏ DB. So sánh với generation trước để ngăn build cũ ghi đè. Lỗi build giữ bản READY trước đó. Cache chỉ giữ đối tượng retriever, quyền tài liệu lấy trực tiếp từ Document. |
| `ai.quiz_jobs`, `ai.quiz_item_drafts` | Hàng đợi lưu trạng thái, tiến độ, cache fact và draft. P1 dùng cho đề xuất đồng bộ, P2 cho entry point xử lý job. Review dùng trạng thái của engine. Export giữ EXPORT_PENDING để retry với cùng idempotency key rồi chuyển EXPORTED sau receipt. |

Toàn bộ khóa ngoại nằm trong schema `ai`. Alembic dùng `ai.alembic_version` và chỉ so sánh schema `ai`. Thống kê chủ đề chỉ nhận định danh chủ đề đã chuẩn hóa và số học sinh phân biệt trong một lớp/trường, ẩn ô dưới 5 và các ô có thể làm lộ nhóm giao nhỏ. Chưa công bố tổng lớp hoặc bộ lọc tùy ý.
