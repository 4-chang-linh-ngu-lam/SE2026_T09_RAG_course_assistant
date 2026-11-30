# Phase 4 — Báo cáo tích hợp hệ thống

**Baseline:** `097dc17`  
**Trạng thái:** **PARTIAL — chưa đủ bằng chứng nghiệm thu toàn hệ thống**  
**Phạm vi cập nhật:** Phase 4A Gateway/BFF cộng Phase 4B frontend Document, Notification và đối chiếu hợp đồng Learning/AI/RAG. Không sửa Business Rules hoặc Learning server policy.

## Tóm tắt triển khai

- Thêm Nginx Gateway profile `gateway`; Gateway chỉ chuyển traffic vào Next.js BFF, không route trực tiếp tới service private. HTTPS chưa bật vì chưa có domain/certificate được xác minh.
- BFF phân tuyến exact method/path theo public routers hiện có của Document, Learning và Notification; Authorization, cookie, Origin và correlation metadata được forward. Core vẫn xử lý Core routes. Các path không nằm trong allowlist, `/internal`, path traversal và encoded separators bị từ chối.
- Upload multipart được chuyển nguyên bytes thay vì decode thành text; giới hạn Gateway 52 MiB bao gồm multipart overhead cho Document limit 50 MB. Download chuyển các header an toàn cần thiết và response status nguyên trạng.
- Compose truyền URL nội bộ cho BFF. Notification live decoder đã căn chỉnh DTO thực tế (`event_type/title/body/read_at`) và có regression test; delete/preferences UI chưa có adapter hoàn chỉnh. `apps/web/src/lib/data/integrations.ts` phản ánh phần còn thiếu; không gắn fake data.
- Nối live Document workspace: thư viện owner, detail, version/job status, share/revoke grant, upload tệp multipart, retry khi job mới nhất là `FAILED`, và tải xuống phiên bản hiện được phép. Student route chỉ tải `active_rag_version`; backend tiếp tục quyết định quyền.
- Notification có list/unread/read/read-all/delete, deep-link qua route guard, cùng refresh mỗi 30 giây khi tab hiện hành và khi quay lại focus. Preferences UI chưa nối.
- Learning UI chưa được nối vì public API hiện tại không cung cấp đầy đủ DTO/operations mà frontend ports yêu cầu; các gap cụ thể được ghi trong blocker matrix bên dưới. Không tạo fake attempt, grade hoặc history.

## Integration contract matrix

| Producer → Consumer | HTTP contract / schema | Authentication | Timeout / lỗi | Trạng thái |
|---|---|---|---|---|
| Browser → Next BFF → Core | `/api/v1/*` theo Core operation allowlist; JSON DTO/Core envelope | User access JWT + HttpOnly refresh cookie; BFF enforce Origin với mutation | BFF 15 giây; upstream 3xx bị chặn, outage trả 503 | **PARTIAL** — Core adapter hiện hữu; chưa chạy E2E |
| Browser → Next BFF → Document | `/documents`, metadata, versions/download, grants, classroom docs, ingestion jobs/retry; DTO theo `services/document/contracts/openapi.json` | User bearer JWT; Document kiểm tra Core resource authorization | BFF/client 120 giây cho upload/download, 15 giây mặc định; Gateway 52 MiB | **PARTIAL** — live UI flows nối; runtime chưa verify; structured reader/notes/bookmarks thiếu contract |
| Browser → Next BFF → Learning | Question, assessment, assignment, attempt, grade, practice session và classroom analytics routes | User bearer JWT; Learning xác minh identity và quyền lớp qua Core | BFF 15 giây | **BLOCKED** — route có, nhưng live UI DTO không khớp; thiếu list/reconciliation read models |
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
| Question Bank/assessment/assignment/attempt/autosave/submit/grading/publication | **BLOCKED** — xem Learning contract blocker matrix |
| Practice/history/feedback | **BLOCKED** — list/discovery, per-answer feedback, practice history endpoints thiếu |
| Notification list/unread/mark-read/read-all/delete/deep links | **IMPLEMENTED LOCALLY** — service DTO mapping và UI path; runtime chưa E2E |
| Notification preferences | **PARTIAL** — service API có, frontend preference port/UI chưa nối |
| AI Tutor grounded QA/citations/D6/no-source | **BLOCKED** — không có public AI HTTP contract/runtime; UI giữ unavailable |

## AI/RAG và D6

Fetch/review read-only xác nhận `origin/feat/rag-ai-core-web` tại `4d71c93` hiện có FastAPI app, Tutor/Quiz/Indexing/health routers và `services/ai/API_CONTRACT.md`; branch này không được merge theo yêu cầu. Wire contract của branch đó vẫn không khớp integration branch: AI dùng `X-Service-Key` cho Document/Learning internal calls, Core `HS256` shared secret/introspection assumptions, Document `GET /internal/v1/classes/{id}/documents/active-grants` + configured locate path/canonical API, và Learning `GET` active-assessment + `POST` quiz-export. Current Document dùng Service JWT và các path/schema DOC-SVC hiện tại; current Learning D6 là `POST /internal/v1/assessment-policy/check` với Service JWT `aud=learning`, scope `learning:assessment-policy:check`, caller `ai`. Chưa có chuyển đổi/waiver được chấp thuận nên không gọi adapter đó và không nới quyền.

Remote AI Tutor có HTTP SSE và remote Quiz có durable draft jobs, nhưng không thể triển khai vào branch này như integration chạy được khi source service chưa có và dependency trust/path chưa tương thích. DOC-RV-409 durable reconciliation hold vẫn giữ; upstream chưa có reconciliation response tương thích nên operator intervention là cần thiết và hold không tự release. Learning D6 endpoint hiện có code local; AI-side authenticated caller và fail-closed runtime trước/trong/sau response chưa được xác minh. Không fake grounded answer/citation hay policy allow.

## Learning contract blockers

| Frontend workflow | Existing public backend routes | Blocker ngăn adapter an toàn |
|---|---|---|
| Assessment list/detail/editor | `POST /classrooms/{id}/assessments`, `POST /assessments/{id}/publish`, Question list/create/version | Thiếu `GET /classrooms/{id}/assessments`, draft read/update/review/approval endpoints; UI yêu cầu persisted settings, question review state và revision |
| Assignment list/editor | `GET/POST /classrooms/{id}/assignments`, `GET /assignments/{id}`, publish/close | DTO list/detail chỉ có id, classroom, version id, dates/limits/status; thiếu assessment title/settings/recipient snapshot. Editor port yêu cầu các trường chưa lưu/được trả về |
| Student start/resume/autosave/submit | Start assignment attempt, `GET /attempts/{id}`, answer `PUT`, submit `POST` | Attempt read thiếu `server_now`, assessment/assignment metadata, attempt number/version receipt fields; không có read endpoint để tìm own active/latest attempt trước khi tạo attempt mới |
| Lecturer grading/review/publication | `POST /attempts/{id}/grade`, `GET /attempts/{id}/result`, `POST /attempts/{id}/publish-result` | Không có list submitted attempts/grading queue; grade API chỉ nhận item scores/reason và không trả per-item feedback/revision DTO mà UI đòi hỏi |
| Practice/feedback/history | `POST /classrooms/{id}/practice-sessions` và generic attempt APIs | Thiếu student question/topic discovery, practice list, per-answer feedback, history và progress endpoints |

Các thiếu hụt trên được xác nhận tại `services/learning/src/learning_service/api.py` so với `AssessmentPort`/`AssignmentPort`/`PracticeAuthoringPort`. Adapter không thể biến assignment id thành assessment id hoặc tự suy ra thông tin thiếu mà không làm sai policy/attempt state. Cần bổ sung/đóng băng các public DTO/read endpoints theo Learning design trước khi nối các UI này; không sửa Business Rules.

## Analytics và Notification còn lại

- Learning cung cấp aggregate endpoint `/classrooms/{classroom_id}/analytics`; BFF routing đã nối. Nó chưa thay thế student history, topic weaknesses, progress, insufficient-data và at-risk requirements đầy đủ; frontend adapter chưa dùng endpoint.
- Notification inbox/worker và Core/Learning outbox có local Phase 3 implementation. Document ingestion success/failure producer chưa được thêm vì Notification chưa nhận event type/recipient schema cho Document; `learning.assignment_due_soon` reminder timing chưa được tự đặt.
- Notification delivery, preferences và PostgreSQL atomicity chưa có cross-service runtime evidence trong lượt này.

## Test evidence

- `apps/web`: `npm run check` **PASS** — boundary check, TypeScript typecheck, **275/275 tests**.
- Targeted adapter/Gateway regressions (`live-document-adapter`, `live-core`, `integration-boundary`, `stage2-transitions`): **42/42 PASS**; trong đó `integration-boundary` là 21/21 và Document live adapter là 4/4.
- `docker compose --profile gateway --profile document --profile learning --profile notification config -q` **PASS**.
- `git diff --check` **PASS**.
- Ruff **NOT RUN** (không có thay đổi Python; executable `ruff` không có trên PATH). OpenAPI/PostgreSQL/Alembic/Docker build/worker restart/cross-service E2E chưa chạy; SERVER-01 chưa xác minh. Nginx binary config validation **NOT RUN**.

## MVP vertical slices

| Workflow | Kết quả |
|---|---|
| A — Classroom & grounded QA | **BLOCKED** — AI HTTP contract/runtime, source validation, indexing, malware scanner và end-to-end authorization chưa xác minh |
| B — Practice | **BLOCKED** — thiếu practice discovery/feedback/history APIs và frontend model contract |
| C — Official assessment | **BLOCKED** — thiếu assessment listing/draft read, own-attempt reconciliation DTO và grading queue/detail contracts; runtime chưa kiểm tra |
| D — Notification | **PARTIAL** — browser list/read/delete/polling wired; Phase 3 delivery runtime chưa kiểm tra |
| E — Authorization & revocation | **PARTIAL** — backend fail-closed tests tồn tại; cross-service revocation runtime chưa chạy |

## Remaining blockers / Phase 5 readiness

- **BLOCKED:** SERVER-01 host/fingerprint/access verification; PostgreSQL integration, migrations on PostgreSQL, restart/recovery, Docker builds, cross-service E2E và real AI/RAG runtime.
- **BLOCKED:** Python 3.12 verification (local environment chưa được xác nhận là Python 3.12), key trust/rotation và production HTTPS/domain/certificate.
- **PARTIAL:** Document structured reader/notes/bookmarks; Learning frontend workflows blocked by API/DTO gaps; Notification preferences UI; event producers từ Document; analytics mở rộng.
- **BLOCKED:** AI/RAG HTTP contracts, grounded response/source revalidation, D6 checks trước xử lý/trước trả response.
- **SKIPPED:** load test 358 users, backup/restore và Production readiness (thuộc Phase 5; không truy cập Production).

**Kết luận:** Có thể tiếp tục Phase 5 runtime acceptance preparation, nhưng không thể tuyên bố MVP vertical slices hoặc system acceptance PASS. Phase 3 giữ trạng thái **LOCAL IMPLEMENTATION ACCEPTED WITH REMAINING GATES**; trạng thái này không thay thế runtime gates.
