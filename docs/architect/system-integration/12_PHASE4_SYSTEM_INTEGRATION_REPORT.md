# Phase 4 — Báo cáo tích hợp hệ thống

**Baseline:** `1b14b63`
**Phase 4C review baseline:** `ae452ab94f8fced3769900b861a7310ea13dcbf8`
**Cập nhật:** Phase 4C — Learning read models và UI vertical slices
**Trạng thái:** **PARTIAL — local slices đã nối; còn runtime gates và external integrations**
**Phạm vi cập nhật:** Phase 4A Gateway/BFF, Phase 4B Document/Notification frontend và Phase 4C Learning backend/frontend. Không sửa Business Rules hoặc Learning server policy.

## Tóm tắt triển khai

- Thêm Nginx Gateway profile `gateway`; Gateway chỉ chuyển traffic vào Next.js BFF, không route trực tiếp tới service private. HTTPS chưa bật vì chưa có domain/certificate được xác minh.
- BFF phân tuyến exact method/path theo public routers hiện có của Document, Learning và Notification; Authorization, cookie, Origin và correlation metadata được forward. Core vẫn xử lý Core routes. Các path không nằm trong allowlist, `/internal`, path traversal và encoded separators bị từ chối.
- Upload multipart được chuyển nguyên bytes thay vì decode thành text; giới hạn Gateway 52 MiB bao gồm multipart overhead cho Document limit 50 MB. Download chuyển các header an toàn cần thiết và response status nguyên trạng.
- Compose truyền URL nội bộ cho BFF. Notification live decoder đã căn chỉnh DTO thực tế (`event_type/title/body/read_at`) và có regression test; delete/preferences UI chưa có adapter hoàn chỉnh. `apps/web/src/lib/data/integrations.ts` phản ánh phần còn thiếu; không gắn fake data.
- Nối live Document workspace: thư viện owner, detail, version/job status, share/revoke grant, upload tệp multipart, retry khi job mới nhất là `FAILED`, và tải xuống phiên bản hiện được phép. Student route chỉ tải `active_rag_version`; backend tiếp tục quyết định quyền.
- Notification có list/unread/read/read-all/delete, deep-link qua route guard, cùng refresh mỗi 30 giây khi tab hiện hành và khi quay lại focus. Preferences UI chưa nối.
- Learning public read models và UI adapters đã được bổ sung cho Question Bank, assessment draft/review/version, assignment publish/list/detail, official attempt history/start/resume/autosave/submit, grading/publication, practice/feedback/history và analytics cá nhân. Các read model truy vấn persisted Learning data và áp quyền Core hiện hành; live adapter không fallback mock.
- Assignment publish ghi assignment và Notification outbox event trong cùng transaction; replay yêu cầu cùng Idempotency-Key và payload. Migration `0002_attempt_submission_reason` bổ sung các cột revision/receipt/idempotency tối thiểu; PostgreSQL upgrade vẫn là runtime gate.

## Integration contract matrix

| Producer → Consumer | HTTP contract / schema | Authentication | Timeout / lỗi | Trạng thái |
|---|---|---|---|---|
| Browser → Next BFF → Core | `/api/v1/*` theo Core operation allowlist; JSON DTO/Core envelope | User access JWT + HttpOnly refresh cookie; BFF enforce Origin với mutation | BFF 15 giây; upstream 3xx bị chặn, outage trả 503 | **PARTIAL** — Core adapter hiện hữu; chưa chạy E2E |
| Browser → Next BFF → Document | `/documents`, metadata, versions/download, grants, classroom docs, ingestion jobs/retry; DTO theo `services/document/contracts/openapi.json` | User bearer JWT; Document kiểm tra Core resource authorization | BFF/client 120 giây cho upload/download, 15 giây mặc định; Gateway 52 MiB | **PARTIAL** — live UI flows nối; runtime chưa verify; structured reader/notes/bookmarks thiếu contract |
| Browser → Next BFF → Learning | Question, assessment, assignment, attempt, grade, practice session và classroom analytics routes | User bearer JWT; Learning xác minh identity và quyền lớp qua Core | BFF 15 giây | **PARTIAL** — Phase 4C DTO/read models và workflows đã nối; chưa có runtime/PostgreSQL evidence |
| Browser → Next BFF → Notification | list/unread-count/mark/read-all/delete/preferences | User bearer JWT; Notification sở hữu recipient authorization | BFF 15 giây; `204` và lỗi upstream được chuyển tiếp | **PARTIAL** — list/read/delete UI nối; preferences và runtime chưa verify |
| Core/Learning outbox → Notification | Producer outbox dùng internal event ingestion, event identity giữ idempotency; schema trong Core/Learning notification clients và Notification internal API | Service JWT audience/scope theo từng producer | Producer timeout cấu hình; lỗi giữ event để retry | **PARTIAL** — local Phase 3 evidence; chưa kiểm chứng PostgreSQL/cross-service |
| Document worker → AI/RAG | Current Document expects AI ingestion/status endpoints under configured AI API URL, Service JWT audience/scopes | Current Document signer issues Service JWT | `DOCUMENT_AI_TIMEOUT_SECONDS`; HTTP 409 uses durable reconciliation hold | **BLOCKED** — current branch has no `services/ai`; remote AI branch does not implement matching ingestion/status contract |
| AI → Core/Document/Learning | Remote AI contract has Tutor/Quiz/Indexing; Document active-grants/locate/canonical; Learning active-assessment/quiz-export | Remote AI uses `CORE_JWT_SECRET` plus `X-Service-Key`; current services use RS256 user/service JWT, Document `core:check_access`, Learning POST D6 Service JWT | Configured remote AI dependency timeout; no compatible local runtime | **BLOCKED** — remote branch contract/auth paths mismatch current branch; do not merge or downgrade auth |
| Learning → AI | Current Learning AI generation/grading jobs (Testing mock); remote AI exposes class-scoped Quiz jobs and draft export | Current Learning Service JWT; remote AI expects `X-Service-Key` for internal calls | Learning timeout/backoff configured; cross-service execution unverified | **BLOCKED** — no wire-compatible generation/grading/source-validation contract |

**Ghi chú:** Matrix chỉ xác nhận route và hợp đồng có trong code hiện tại; không coi cấu hình timeout là evidence của kết nối runtime. Không gọi trực tiếp database service khác.

Core/Learning producer gửi `POST /internal/v1/events` tới Notification bằng Service JWT `aud=notification`, `scope=notification:events:write`; timeout lấy từ service config, lỗi giữ trong outbox để retry. Document chưa có durable Notification producer; Notification chưa nhận Document ingestion event type/recipient contract.

## Gateway routing matrix

| Public path | Owner | Enforcement |
|---|---|---|
| `/`, frontend pages | Next.js | Gateway chuyển tiếp; frontend auth guard không thay backend authorization |
| Core routes, ví dụ `/classes/{id}/posts`, `/classes/{id}/members` | Core qua BFF | Core operation allowlist; service authorization tại Core |
| `/documents/*`, `/classrooms/{id}/documents`, `/documents/{id}/versions/*` | Document qua BFF | Exact BFF method/path allowlist; Document auth/resource checks |
| `/classrooms/{id}/questions`, assessments, assignments, practice-sessions, analytics; `/attempts/*`, `/grades/*` | Learning qua BFF | Exact BFF method/path allowlist; Learning auth/resource checks |
| `/notifications/*`, `/notification-preferences` | Notification qua BFF | Notification path match được ưu tiên hơn legacy Core operation map |
| `/internal/*`, `/_internal/*`, unknown service paths | Không public | Gateway/BFF reject; không có route trực tiếp tới private service |

Gateway/BFF giữ Authorization, cookie, Origin và `X-Correlation-ID`; không forward service keys. HTTP Gateway hiện chỉ bind loopback trong Compose. Direct service ports cũng bind loopback cho local development. Production TLS, host exposure và key provisioning là runtime gates.

## Frontend workflow coverage

| Workflow | Trạng thái |
|---|---|
| Authentication, current user, logout/refresh, Core classroom/feed/admin | **PARTIAL** — adapter Core hiện hữu; backend E2E chưa chạy |
| Lecturer document library/upload/version/status/share/revoke | **IMPLEMENTED LOCALLY** — Document DTO adapter and existing UI wired; runtime chưa E2E |
| Student classroom documents/authorized download | **IMPLEMENTED LOCALLY** — download dùng `active_rag_version`; structured reader còn blocked |
| Retry confirmed FAILED ingestion | **IMPLEMENTED LOCALLY** — chỉ gửi khi job persisted mới nhất là `FAILED`; `PROCESSING` reconciliation hold không được retry |
| Question Bank → Assessment → Assignment → Publish | **IMPLEMENTED LOCALLY** — backend read/write APIs, version snapshot, review/approval và idempotent assignment publish; PostgreSQL/runtime chưa verify |
| Student assignment → attempt/resume/autosave/submit → published result | **IMPLEMENTED LOCALLY** — adapter dùng server deadline/receipt và chỉ đọc own attempts; backend/runtime chưa verify |
| Lecturer submissions → grading detail/history → grade publish | **IMPLEMENTED LOCALLY** — backend authorization `GRADE_MANAGE`; unpublished grades giữ kín; targeted Learning tests chạy Python 3.12, PostgreSQL/runtime chưa verified |
| Practice → answer feedback → own history/result | **IMPLEMENTED LOCALLY** — catalog không lộ keys/rubrics; own-attempt feedback/history qua Learning APIs; runtime chưa E2E |
| Notification list/unread/mark-read/read-all/delete/deep links | **IMPLEMENTED LOCALLY** — service DTO mapping và UI path; runtime chưa E2E |
| Notification preferences | **PARTIAL** — service API có, frontend preference port/UI chưa nối |
| AI Tutor grounded QA/citations/D6/no-source | **BLOCKED** — không có public AI HTTP contract/runtime; UI giữ unavailable |

## AI/RAG và D6

Fetch/review read-only xác nhận `origin/feat/rag-ai-core-web` tại `4d71c93` hiện có FastAPI app, Tutor/Quiz/Indexing/health routers và `services/ai/API_CONTRACT.md`; branch này không được merge theo yêu cầu. Wire contract của branch đó vẫn không khớp integration branch: AI dùng `X-Service-Key` cho Document/Learning internal calls, Core `HS256` shared secret/introspection assumptions, Document `GET /internal/v1/classes/{id}/documents/active-grants` + configured locate path/canonical API, và Learning `GET` active-assessment + `POST` quiz-export. Current Document dùng Service JWT và các path/schema DOC-SVC hiện tại; current Learning D6 là `POST /internal/v1/assessment-policy/check` với Service JWT `aud=learning`, scope `learning:assessment-policy:check`, caller `ai`. Chưa có chuyển đổi/waiver được chấp thuận nên không gọi adapter đó và không nới quyền.

Remote AI Tutor có HTTP SSE và remote Quiz có durable draft jobs, nhưng không thể triển khai vào branch này như integration chạy được khi source service chưa có và dependency trust/path chưa tương thích. DOC-RV-409 durable reconciliation hold vẫn giữ; upstream chưa có reconciliation response tương thích nên operator intervention là cần thiết và hold không tự release. Learning D6 endpoint hiện có code local; AI-side authenticated caller và fail-closed runtime trước/trong/sau response chưa được xác minh. Không fake grounded answer/citation hay policy allow.

### Contract mismatch matrix và AI handoff

| Existing AI contract | Hợp đồng cần dùng | Mismatch / owner | Required change và acceptance |
|---|---|---|---|
| AI → Document: `GET /internal/v1/classes/{id}/documents/active-grants?school_id=...`, configured locate và `/canonical`; auth `X-Service-Key` | Current Document: `GET /internal/v1/classrooms/{classroom_id}/rag-scope` trả `{classroom_id, documents:[{document_id,version_id,index_ref}]}`; `POST /internal/v1/rag-scope/validate` nhận `{classroom_id,documents:[...]}`; lấy file qua `GET /internal/v1/versions/{version_id}/file` + `X-Ingestion-Job-ID` | AI team, Document owner, TL phải chốt API nguồn chuẩn và DTO; AI active-grants/locate/canonical không wire-compatible với Document rag-scope/validate/file | JWT AI→Document: `aud=document`, caller `ai`, scopes `document:rag_scope:read`, `document:rag_scope:validate`, `document:file:read`. Chốt schema/locators và lỗi revoked/unready; test cross-class/revoke trước retrieval và revalidate trước response |
| Document → AI ingestion/status: current Document gửi `POST /internal/v1/ingestion-jobs` JSON `{local_job_id,document_id,version_id,file_url,file_headers}`, `Idempotency-Key`; poll `GET /internal/v1/ingestion-jobs/{remote_job_id}?local_job_id=...`; response chặt `{job_id,local_job_id,document_id,version_id,status,index_ref,index_ready,error_code}` | AI cần đúng submit/status hoặc contract được hai bên chấp thuận, xác nhận cùng job/version, stable idempotency và remote execution identity | AI team chưa cung cấp matching ingestion/status/reconciliation; Document owner giữ 409 ở durable hold, operator intervention required | JWT Document→AI: `aud=ai`, scopes `ai:ingestion:submit`/`ai:ingestion:status`. Không tạo execution/key mới; không auto-release; chỉ release sau remote state đã xác minh. Chốt semantics của 409, status và reconciliation; test duplicate, unknown outcome, restart/fencing/reconcile |
| AI → Learning: `GET` active-assessment và `POST` quiz-export; auth `X-Service-Key` | Current Learning D6: `POST /internal/v1/assessment-policy/check`, JSON `{user_id,classroom_id,action:"AI_TUTOR"}`, trả `{policy,reason}`; caller JWT scope `learning:assessment-policy:check`, `aud=learning`. Learning question-generation/grading jobs có DTO khác | AI team đổi method/auth/schema; Learning owner và TL chốt DTO export/jobs riêng; không ánh xạ `quiz-export` tùy tiện vào job API | Core absence/invalid JWT, active restricted attempt hoặc policy không rõ phải fail closed theo accepted D6; test active/inactive/time bounds/dependency failure và source checks |
| AI → Core dùng HS256 shared secret/`X-Service-Key` assumption | Current Core/service-auth dùng Service JWT được ký/xác minh theo issuer, audience, scope và trusted key; Core nội bộ có contract authorization/introspection riêng | AI team, Core owner và TL phải quyết định claim/audience/scope/trust provisioning; không downgrade sang shared secret | Chốt key issuer/rotation/caller identity và authorization path; acceptance negative tests cho sai issuer/audience/scope/expired/revoked key |
| AI Tutor/Quiz/Indexing routes được triển khai trên remote branch | Gateway public Tutor route và frontend client chưa có wire-compatible contract | AI + Core + Document + Learning owners cần đóng băng DTO/auth/failure semantics | End-to-end test source authorization, D6, citations/source validation, timeout/cancellation và no mock fallback ngoài Testing |

**Handoff và quyết định còn mở:** AI owner + Core/Document/Learning owners + TL cần thống nhất canonical auth (Service JWT issuer/audience/scopes/trust, thay `X-Service-Key`/Core HS256), DTO/route nguồn của Document (active grants/locate/canonical so với rag-scope/validate/file), Learning D6 method/body/result và API quiz-export/jobs, cùng ingestion/status/reconciliation semantics và Gateway Tutor contract. Chưa có quyết định/waiver hay acceptance sign-off; AI/RAG tiếp tục **BLOCKED**. Acceptance cần contract tests cho sai JWT/scope, classroom isolation, revoke trước/trong response, timeout/unknown outcome, D6 active attempt và durable 409 reconciliation, không fallback mock ngoài Testing.

## Learning contract status

### Finding P1 — practice feedback lộ đáp án khi autosave chưa đầy đủ

- **Root cause:** gate P1 đầu tiên yêu cầu mỗi TRUE_FALSE response entry hợp lệ nhưng không yêu cầu statement ID set bằng toàn bộ IDs trong immutable question snapshot. Một map partial vì thế mở toàn bộ `answer_key`. Luồng `PUT /answers/{item_id}` cũng trả grading/explanation cho mọi practice save mà không dùng completeness gate.
- **Fix:** response state tách `valid` và `complete`; correctness chỉ tính sau cả hai. TRUE_FALSE complete khi map có đúng toàn bộ snapshot statement IDs và mọi value là boolean. Unknown/missing IDs, null và sai kiểu không mở feedback/key. `save_answer` luôn trả save acknowledgement; với response Practice valid+complete, response còn có conditional feedback như D3 yêu cầu; response partial/invalid vẫn được persist nhưng chỉ trả acknowledgement. `_public_content` tiếp tục loại explanation/answer key và các trường đáp án gián tiếp khỏi nội dung công khai.
- **Lifecycle:** `IN_PROGRESS` cho feedback sau khi câu trả lời valid + complete; `SUBMITTED` khóa ghi mới theo T5 nhưng giữ feedback/key đã mở cho response đầy đủ. Response partial/invalid không mở lại sau submit. Response sai nhưng đầy đủ vẫn nhận feedback; correctness không phải điều kiện disclosure theo Practice `AFTER_ANSWER`.
- **Definitions:** `valid` means shape/types/IDs match the persisted question schema; `complete` means every required answer component is present; `correct` is evaluated separately by the existing exact-match grader. Only valid + complete responses reach grading/feedback, whether their result is correct or incorrect.
- **Question type audit:** Single Choice cần một option ID hợp lệ; Multiple Choice cần list option IDs hiện hữu, không rỗng theo UI `isAnswerComplete`; scorer hiện so sánh selection dưới dạng set nên bản sửa giữ nguyên semantics này. TRUE_FALSE dùng map theo statement ID và cần exact coverage; map không biểu diễn duplicate IDs sau JSON parse, còn question authoring từ chối duplicate statement IDs. `SHORT_ESSAY` được phép trong schema câu hỏi nhưng bị loại khỏi Practice catalog, không có answer key và không có instant objective feedback. Service không có question type `SHORT_ANSWER`. Không đổi grading policy hay chặn autosave partial.
- **SQLite diagnostic:** `Assignment.opens_at/due_at` và attempt timestamps là `DateTime(timezone=True)`; PostgreSQL dialect tạo `TIMESTAMP WITH TIME ZONE`. SQLite roundtrip loại tzinfo: idempotency replay so sánh aware request với naive persisted timestamp thành unequal/409; so sánh deadline aware-vs-naive phát sinh `TypeError`. Đây là runtime/test-dialect khác biệt cần xác minh trên PostgreSQL Testing; không giả định vô hại và không sửa deadline behavior trong finding này.
- **Evidence:** `test_practice_feedback_policy.py` covers no row, empty/partial/unknown/null/wrong-type TRUE_FALSE, complete incorrect/correct, both submitted states, conditional save feedback, autosave acknowledgement without feedback, multiple/single choice and peer denial. Test evidence phía dưới ghi kết quả Python 3.12. Không mở rộng policy release của official assessment.

| Frontend workflow | Existing public backend routes | Implementation status / remaining constraint |
|---|---|---|
| Assessment list/detail/editor | Assessment list/detail, draft read/update/review/approval/version | **Implemented locally** — policy allowlist; answer keys/rubrics chỉ trong scope quản lý; runtime chưa verified |
| Assignment list/detail/publish | Classroom assignment list/detail và atomic publish | **Implemented locally** — published version snapshot, idempotency replay và outbox event cùng transaction |
| Student attempt list/start/resume/autosave/submit | Own attempt list, start, attempt read, answer save, submit | **Implemented locally** — actor-scoped records, server time/deadline/receipt; PostgreSQL concurrency còn gate |
| Lecturer submissions/grading/publication | Submissions, grading detail/history, grade, publish-result | **Implemented locally** — `GRADE_MANAGE`; student không đọc queue/grade chưa công bố |
| Practice/feedback/history | Practice catalog/start/own history/feedback/result | **Implemented locally, P1 fixed** — chủ attempt chỉ nhận feedback/`correct_answer` khi response item valid + complete; TRUE_FALSE yêu cầu exact statement IDs. Save endpoint trả feedback có điều kiện cho response đầy đủ (live adapter sử dụng DTO này); partial autosave vẫn lưu và chỉ nhận acknowledgement; authoring API unavailable |

Các routes nêu trên đã được bổ sung trong Phase 4C theo accepted Learning design và persistence model. Practice authoring vẫn unavailable vì chưa có accepted authoring contract; adapter không giả lập thành công.

## Analytics và Notification còn lại

- Student analytics dùng own published assessment và submitted practice evidence, giới hạn 100 evidence rows, topic từ persisted metadata; kết luận hiện là `INSUFFICIENT_DATA`, không suy diễn điểm yếu/recommendations. Lecturer aggregate chưa có accepted roster/cohort snapshot semantics.
- Analytics mở rộng (weak-topic threshold/recommendation policy và lecturer cohort aggregates) là phạm vi **Phase 4 chưa hoàn tất**; cần accepted policy/cohort semantics, hiện không có PASS.
- Notification inbox/worker và Core/Learning outbox có local Phase 3 implementation. Document ingestion success/failure producer chưa được thêm vì Notification chưa nhận event type/recipient schema cho Document; `learning.assignment_due_soon` reminder timing chưa được tự đặt.
- Notification delivery/transactional atomicity là **Phase 3 gate còn mở**; Preferences UI và PostgreSQL/cross-service delivery runtime cũng chưa verify. Phase 4 UI evidence không đóng gate Phase 3.

## Test evidence

- `apps/web`: `npm run check` **PASS** — boundary check, TypeScript typecheck, **282/282 tests**.
- Targeted new Learning/UI and boundary regressions: **28/28 PASS** (live assessment 4, practice 2, analytics 1, integration boundary 21).
- Learning Python 3.12 targeted regressions/OpenAPI/question validation: **38 passed** with `pytest services/learning/tests/test_practice_feedback_policy.py services/learning/tests/test_openapi_contract.py services/learning/tests/test_assessment_logic.py -q`; includes complete/incomplete TRUE_FALSE, conditional save-feedback contract, autosave behavior, duplicate snapshot ID rejection, all supported question-type audit and ownership denial.
- Broader legacy `test_read_models.py` is not clean: baseline imports nonexistent `assessment_submissions`; during a diagnostic-only correction of that stale test import and its SQLite UUID fixture, 5 tests passed and assignment idempotency replay failed because SQLite returns naive `due_at` while the request is timezone-aware. These unrelated test edits were not retained.
- SQLite datetime probe: persisted timezone-aware value reloads with `tzinfo=None`; same-instant equality with aware request is false and aware deadline ordering raises `TypeError`. SQLAlchemy model/dialect reports `timezone=True` / `TIMESTAMP WITH TIME ZONE`; PostgreSQL Testing endpoint/access is not verified, so PostgreSQL behavior remains a runtime gate.
- Ruff check (with only the existing `TRY203` excluded) passed for changed Learning API and targeted test files; Ruff format check passed for all changed test files. Default Ruff on `api.py` still reports the existing `TRY203` at assessment draft save (`except HTTPException: raise`), outside this finding.
- PostgreSQL Testing verification of datetime/idempotency/deadline semantics, migrations, worker restart, cross-service E2E and SERVER-01 remain unverified. Nginx binary config validation **NOT RUN**.
- `docker compose config -q` **PASS**; `git diff --check` **PASS**. OpenAPI contract test passed in the 37-test targeted Python run; PostgreSQL migration/integration, worker restart, cross-service E2E and SERVER-01 remain unverified. Nginx binary config validation **NOT RUN**.

## MVP vertical slices

| Workflow | Kết quả |
|---|---|
| A — Classroom & grounded QA | **BLOCKED** — AI HTTP transport và Document source validation là handoff còn mở trong Phase 4; upstream auth/routes/schema chưa tương thích |
| B — Practice | **IMPLEMENTED LOCALLY** — practice session, feedback, history UI/API có targeted frontend evidence; Learning backend/runtime chưa verify |
| C — Official assessment | **IMPLEMENTED LOCALLY** — Question Bank/Assessment/Assignment/Attempt/Grading slices có targeted frontend evidence; PostgreSQL/API runtime gates còn mở |
| D — Notification | **PARTIAL** — Phase 3 delivery/transactional atomicity gate còn mở; browser UI được nối nhưng không thay thế runtime acceptance |
| E — Authorization & revocation | **PARTIAL** — local Core authorization paths/tests; cross-service runtime, PostgreSQL và revoke-during-response chưa xác minh |

## Remaining blockers / Phase 5 readiness

- **BLOCKED:** SERVER-01 host/fingerprint/access verification; PostgreSQL integration, migrations on PostgreSQL, restart/recovery, Docker builds, cross-service E2E và real AI/RAG runtime.
- **PARTIAL:** Python 3.12 local targeted tests đã chạy; Testing server/service runtime, key trust/rotation và production HTTPS/domain/certificate chưa verified.
- **PHASE 4 OPEN HANDOFFS:** AI HTTP transport và Document source validation chưa có contract alignment/acceptance; analytics mở rộng chưa hoàn tất; Practice authoring contract/UI chưa có.
- **PHASE 3 OPEN GATE:** Notification delivery/transactional atomicity chưa có runtime evidence hoặc final acceptance.
- **RUNTIME ACCEPTANCE GATES:** PostgreSQL migration/integration/atomicity, Python 3.12 verification, Testing server access/fingerprint, Docker worker restart and cross-service E2E chưa xác minh.
- **BLOCKED:** AI/RAG HTTP contracts, grounded response/source revalidation, D6 checks trước xử lý/trước trả response.
- **SKIPPED:** load test 358 users, backup/restore và Production readiness (thuộc Phase 5; không truy cập Production).

**Kết luận:** Learning vertical slices có local evidence nhưng Phase 4 chưa đạt system exit gates do AI/Document handoffs và analytics còn mở; backend targeted tests đã chạy trên Python 3.12. Phase 5 chỉ được dùng cho chuẩn bị runtime acceptance trong khi Phase 4 còn thiếu exit evidence; không ghi nhận Phase 4/5 acceptance hoặc Learning/system acceptance là PASS. Phase 3 Notification delivery/atomicity gate vẫn mở, không được đóng thay bởi Phase 4 UI evidence.
