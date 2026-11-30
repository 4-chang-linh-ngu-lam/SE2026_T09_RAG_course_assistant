# Phase 4 — Báo cáo tích hợp hệ thống

**Baseline:** `1b14b63`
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
| Lecturer submissions → grading detail/history → grade publish | **IMPLEMENTED LOCALLY** — backend authorization `GRADE_MANAGE`; unpublished grades giữ kín; backend tests chưa chạy tại local do Python runtime/dependencies |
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
| AI → Document `GET /internal/v1/classes/{id}/documents/active-grants?school_id=...`, locate/canonical; `X-Service-Key` | Document Service JWT + endpoint/path/schema hiện hành; scope RAG phải theo classroom grant | AI team đổi caller auth/path; Document owner xác nhận narrow active-source/file-validation contract | Service JWT audience/scope được verify; revoked/unready/cross-class source bị chặn trước retrieval và revalidate trước response; test timeout/401/403/revocation |
| Document → AI indexing/status theo cấu hình; current worker giữ `AIIdempotencyConflict` ở durable reconciliation hold | AI durable ingestion contract tương thích DOC-SVC, giữ idempotency/execution identity và trả trạng thái để reconcile | AI team chưa có matching ingestion/status; Document owner giữ hold và cần operator intervention | Không tạo execution mới; chỉ release sau reconciliation đã xác minh; test 409, restart, retry/fencing, state reconciliation |
| AI → Learning `GET` active-assessment và `POST` quiz-export bằng `X-Service-Key` | Learning `POST /internal/v1/assessment-policy/check`, JWT `aud=learning`, scope `learning:assessment-policy:check`, caller `ai`; question-generation/grading jobs cần contract riêng | AI team đổi D6 method/auth/schema; Learning owner cung cấp job/export contract khi được accepted | D6 thiếu auth, active attempt hoặc Core unavailable phải `BLOCK`; kiểm tra ngay từ database/server time; test no active/restricted/expired/active và dependency failures |
| AI → Core dùng HS256 shared secret/service-key assumptions | Core identity/service interfaces và shared Service JWT đang dùng | AI team align signer/trust; Core owner provision trust/rotation | Verify issuer/audience/scope/key rotation; không shared secret bypass; negative auth tests |
| AI Tutor/Quiz/Indexing routes được triển khai trên remote branch | Gateway public Tutor route và frontend client chưa có wire-compatible contract | AI + Core + Document + Learning owners cần đóng băng DTO/auth/failure semantics | End-to-end test source authorization, D6, citations/source validation, timeout/cancellation và no mock fallback ngoài Testing |

**Handoff cho AI owner:** Dùng RS256 Service JWT theo consumer audience/scope đã provision; bỏ `X-Service-Key`/HS256. Chuyển D6 sang Learning `POST /internal/v1/assessment-policy/check` với `{user_id, classroom_id, action:"AI_TUTOR"}` và fail closed khi không xác minh. Chốt cùng Document owner API kiểm tra active class grants và locate/file retrieval, gồm schema version/file id, scope và lỗi revoked/unready. Với ingestion, hỗ trợ stable idempotency + remote execution identity và reconciliation query; HTTP 409 phải giữ identity ở hold và chỉ release bằng kết quả reconciliation thật. Bổ sung contract tests cho auth, classroom isolation, revoke trước/trong response, timeout, unknown execution outcome, D6 active attempt và không fallback mock trong non-Testing.

## Learning contract status

| Frontend workflow | Existing public backend routes | Blocker ngăn adapter an toàn |
|---|---|---|
| Assessment list/detail/editor | Assessment list/detail, draft read/update/review/approval/version | **Implemented locally** — policy allowlist; answer keys/rubrics chỉ trong scope quản lý; runtime chưa verified |
| Assignment list/detail/publish | Classroom assignment list/detail và atomic publish | **Implemented locally** — published version snapshot, idempotency replay và outbox event cùng transaction |
| Student attempt list/start/resume/autosave/submit | Own attempt list, start, attempt read, answer save, submit | **Implemented locally** — actor-scoped records, server time/deadline/receipt; PostgreSQL concurrency còn gate |
| Lecturer submissions/grading/publication | Submissions, grading detail/history, grade, publish-result | **Implemented locally** — `GRADE_MANAGE`; student không đọc queue/grade chưa công bố |
| Practice/feedback/history | Practice catalog/start/own history/feedback/result | **Implemented locally** — catalog strips keys/rubrics, feedback owner-scoped; authoring API unavailable |

Các routes nêu trên đã được bổ sung trong Phase 4C theo accepted Learning design và persistence model. Practice authoring vẫn unavailable vì chưa có accepted authoring contract; adapter không giả lập thành công.

## Analytics và Notification còn lại

- Student analytics dùng own published assessment và submitted practice evidence, giới hạn 100 evidence rows, topic từ persisted metadata; kết luận hiện là `INSUFFICIENT_DATA`, không suy diễn điểm yếu/recommendations. Lecturer aggregate chưa có accepted roster/cohort snapshot semantics.
- Analytics mở rộng (weak-topic threshold/recommendation policy và lecturer cohort aggregates) chuyển **Phase 4**; không coi là hoàn tất hoặc PASS.
- Notification inbox/worker và Core/Learning outbox có local Phase 3 implementation. Document ingestion success/failure producer chưa được thêm vì Notification chưa nhận event type/recipient schema cho Document; `learning.assignment_due_soon` reminder timing chưa được tự đặt.
- Notification delivery, preferences và PostgreSQL atomicity chưa có cross-service runtime evidence trong lượt này.

## Test evidence

- `apps/web`: `npm run check` **PASS** — boundary check, TypeScript typecheck, **282/282 tests**.
- Targeted new Learning/UI and boundary regressions: **28/28 PASS** (live assessment 4, practice 2, analytics 1, integration boundary 21).
- Learning backend regression files were added (`test_read_models.py`, `test_openapi_contract.py`) but **NOT RUN**: local Python is 3.10/3.11 while project requires >=3.12; test dependencies/package are unavailable. Attempted collection under Python 3.10 failed (`datetime.UTC` unavailable and Learning package not installed); this is not test evidence.
- Python syntax compilation **PASS** for six changed Learning source/test/migration files using installed Python 3.11; it does not establish runtime compatibility or test success.
- Ruff **NOT RUN**: no Ruff executable and no supported Python 3.12 environment/tool runner found. Do not treat lint as PASS.
- `docker compose config -q` **PASS**; `git diff --check` **PASS**. Public OpenAPI static contract test exists but could not execute. PostgreSQL migration/integration, worker restart, cross-service E2E and SERVER-01 remain unverified. Nginx binary config validation **NOT RUN**.

## MVP vertical slices

| Workflow | Kết quả |
|---|---|
| A — Classroom & grounded QA | **BLOCKED** — AI HTTP transport và Document source validation chuyển Phase 4; upstream contract/auth chưa tương thích |
| B — Practice | **IMPLEMENTED LOCALLY** — practice session, feedback, history UI/API có targeted frontend evidence; Learning backend/runtime chưa verify |
| C — Official assessment | **IMPLEMENTED LOCALLY** — Question Bank/Assessment/Assignment/Attempt/Grading slices có targeted frontend evidence; PostgreSQL/API runtime gates còn mở |
| D — Notification | **PARTIAL** — delivery/atomicity acceptance chuyển Phase 3; browser UI được nối nhưng runtime chưa verify |
| E — Authorization & revocation | **PARTIAL** — local Core authorization paths/tests; cross-service runtime, PostgreSQL và revoke-during-response chưa xác minh |

## Remaining blockers / Phase 5 readiness

- **BLOCKED:** SERVER-01 host/fingerprint/access verification; PostgreSQL integration, migrations on PostgreSQL, restart/recovery, Docker builds, cross-service E2E và real AI/RAG runtime.
- **BLOCKED:** Python 3.12 verification (local environment chưa được xác nhận là Python 3.12), key trust/rotation và production HTTPS/domain/certificate.
- **PARTIAL:** AI HTTP transport và Document source validation chuyển Phase 4; Notification delivery chuyển Phase 3; analytics mở rộng chuyển Phase 4; Practice authoring contract/UI chưa có.
- **RUNTIME ACCEPTANCE GATES:** PostgreSQL migration/integration/atomicity, Python 3.12 verification, Testing server access/fingerprint, Docker worker restart and cross-service E2E chưa xác minh.
- **BLOCKED:** AI/RAG HTTP contracts, grounded response/source revalidation, D6 checks trước xử lý/trước trả response.
- **SKIPPED:** load test 358 users, backup/restore và Production readiness (thuộc Phase 5; không truy cập Production).

**Kết luận:** Learning vertical slices đã được triển khai locally và frontend regression checks pass, nhưng backend tests/Ruff chưa chạy trong supported Python environment. Có thể chuyển sang Phase 5 runtime acceptance preparation; không được tuyên bố Learning backend, MVP hoặc system acceptance PASS trước khi runtime gates được xác minh. Phase 3 Notification delivery gates giữ nguyên trạng thái; không được đóng thay bởi Phase 4 UI evidence.
