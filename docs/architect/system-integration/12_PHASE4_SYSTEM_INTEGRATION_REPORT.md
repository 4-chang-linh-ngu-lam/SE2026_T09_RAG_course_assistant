# Phase 4 — Báo cáo tích hợp hệ thống

**Baseline:** `11a153c`  
**Trạng thái:** **PARTIAL — chưa đủ bằng chứng nghiệm thu toàn hệ thống**  
**Phạm vi lượt này:** Gateway và Next BFF service routing; đối chiếu các hợp đồng public hiện có. Không sửa Business Rules hoặc implementation Learning/AI/RAG.

## Tóm tắt triển khai

- Thêm Nginx Gateway profile `gateway`; Gateway chỉ chuyển traffic vào Next.js BFF, không route trực tiếp tới service private. HTTPS chưa bật vì chưa có domain/certificate được xác minh.
- BFF phân tuyến exact method/path theo public routers hiện có của Document, Learning và Notification; Authorization, cookie, Origin và correlation metadata được forward. Core vẫn xử lý Core routes. Các path không nằm trong allowlist, `/internal`, path traversal và encoded separators bị từ chối.
- Upload multipart được chuyển nguyên bytes thay vì decode thành text; giới hạn Gateway 52 MiB bao gồm multipart overhead cho Document limit 50 MB. Download chuyển các header an toàn cần thiết và response status nguyên trạng.
- Compose truyền URL nội bộ cho BFF. Notification live decoder đã căn chỉnh DTO thực tế (`event_type/title/body/read_at`) và có regression test; delete/preferences UI chưa có adapter hoàn chỉnh. `apps/web/src/lib/data/integrations.ts` phản ánh phần còn thiếu; không gắn fake data.

## Integration contract matrix

| Producer → Consumer | HTTP contract / schema | Authentication | Timeout / lỗi | Trạng thái |
|---|---|---|---|---|
| Browser → Next BFF → Core | `/api/v1/*` theo Core operation allowlist hiện có; JSON DTO và Core error envelope | User access JWT + HttpOnly refresh cookie; BFF enforce web Origin với mutation | BFF 15 giây; upstream 3xx bị chặn, outage trả 503 | **PARTIAL** — Core flows hiện hữu; chưa chạy E2E |
| Browser → Next BFF → Document | `/api/v1/documents`, versions, grants, `/classrooms/{id}/documents`, ingestion jobs; DTO theo `services/document/contracts/openapi.json` | User bearer JWT; Document tự xác minh user và Core resource authorization | BFF 15 giây; status/error từ Document giữ nguyên; upload limit 52 MiB | **PARTIAL** — routing có; live Document UI adapter chưa nối |
| Browser → Next BFF → Learning | Question, assessment, assignment, attempt, grade, practice session và classroom analytics public routes trong Learning `api.py` | User bearer JWT; Learning xác minh identity và quyền lớp qua Core | BFF 15 giây; status/error từ Learning giữ nguyên | **PARTIAL** — routing có; live Learning UI adapter chưa nối |
| Browser → Next BFF → Notification | `/notifications`, unread-count, mark/read-all, delete, preferences | User bearer JWT; Notification sở hữu recipient authorization | BFF 15 giây; `204` và lỗi upstream được chuyển tiếp | **PARTIAL** — route được ưu tiên hơn route Core cũ; adapter chưa được kiểm thử với Notification runtime |
| Core/Learning outbox → Notification | Producer outbox dùng internal event ingestion, event identity giữ idempotency; schema trong Core/Learning notification clients và Notification internal API | Service JWT audience/scope theo từng producer | Producer timeout cấu hình; lỗi giữ event để retry | **PARTIAL** — local Phase 3 evidence; chưa kiểm chứng PostgreSQL/cross-service |
| Document worker → AI/RAG | DOC internal ingestion/status/file/RAG-scope và source validation interfaces | Service JWT theo audience/scope cấu hình | Document timeout/backoff cấu hình; HTTP 409 dùng durable reconciliation hold | **BLOCKED** — AI HTTP implementation/contract compatibility chưa được xác nhận trong Phase 4 |
| AI → Core/Document/Learning | Core AI_QUERY, Document source scope/revalidation, Learning `/internal/v1/assessment-policy/check` | Service JWT; Learning yêu cầu `learning:assessment-policy:check`, caller `ai` | Fail closed khi authorization/policy dependency lỗi | **BLOCKED** — chưa có AI HTTP service endpoint thực thi; không có fake answer/citation |
| Learning → AI | Question-generation/grading HTTP jobs | Learning Service JWT và idempotency theo contract dự kiến | Timeout/retry chưa thể kiểm chứng với upstream thật | **PARTIAL/BLOCKED** — explicit Testing mock; AI transport và Document source validation hoãn Phase 4/Phase 5 runtime |

**Ghi chú:** Matrix chỉ xác nhận route và hợp đồng có trong code hiện tại; không coi cấu hình timeout là evidence của kết nối runtime. Không gọi trực tiếp database service khác.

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
| Document library/upload/version/grant/download/status/retry | **PARTIAL** — BFF routing hỗ trợ APIs; `DataAdapter.document` vẫn unavailable; notes/bookmarks chưa có contract |
| Question Bank/assessment/assignment/attempt/autosave/submit/grading/publication | **PARTIAL** — server routes có; `DataAdapter` Learning/Assignment/Assessment vẫn unavailable |
| Practice/history/feedback | **PARTIAL** — server có `practice-sessions`; frontend workflow contract lệch khả năng hiện có |
| Notification list/unread/mark-read/read-all | **PARTIAL** — BFF và DTO mapping có; local tests pass, Notification runtime chưa chạy |
| Notification delete/preferences | **PARTIAL** — service routes có nhưng frontend port/UI chưa expose đủ thao tác |
| AI Tutor grounded QA/citations/D6/no-source | **BLOCKED** — không có public AI HTTP contract/runtime; UI giữ unavailable |

## AI/RAG và D6

AI/RAG API readiness report hiện hành không xác nhận một HTTP application endpoint dùng được cho QA/indexing. Các thay đổi trên không tạo API giả, không merge branch thành viên và không thay retrieval/generation algorithms. DOC-RV-409 durable reconciliation hold vẫn giữ theo implementation Phase 2; upstream chưa có reconciliation response nên operator intervention là cần thiết và hold không tự release. Learning D6 policy endpoint đang có local code; AI-side authenticated caller và fail-closed runtime flow chưa kiểm chứng. AI HTTP transport và Document source validation là **PARTIAL/BLOCKED**, chuyển Phase 4/5 runtime theo integration plan.

## Analytics và Notification còn lại

- Learning cung cấp aggregate endpoint `/classrooms/{classroom_id}/analytics`; BFF routing đã nối. Nó chưa thay thế student history, topic weaknesses, progress, insufficient-data và at-risk requirements đầy đủ; frontend adapter chưa dùng endpoint.
- Notification inbox/worker và Core/Learning outbox có local Phase 3 implementation. Document ingestion success/failure producer chưa được thêm vì contract/event semantics và recipient resolution cần xác nhận; `learning.assignment_due_soon` reminder timing chưa được tự đặt.
- Notification delivery, preferences và PostgreSQL atomicity chưa có cross-service runtime evidence trong lượt này.

## Test evidence

- `apps/web`: `npm run check` **PASS** — boundary check, TypeScript typecheck, **270/270 tests**.
- BFF regressions: targeted `tests/integration-boundary.test.ts` **21/21 PASS**, gồm Gateway internal/encoded-path checks, Document/Learning/Notification route ownership, multipart bytes/download headers; live Notification DTO mapping có regression test. Notification không còn rơi về Core path.
- `docker compose --profile gateway --profile document --profile learning --profile notification config -q` **PASS**.
- `git diff --check` **PASS**.
- Ruff **NOT RUN** (không có thay đổi Python; executable `ruff`/`uv` không có trên PATH). OpenAPI/PostgreSQL/Alembic/Docker build/worker restart/cross-service E2E chưa chạy; SERVER-01 chưa xác minh. Nginx binary config validation **NOT RUN**.

## MVP vertical slices

| Workflow | Kết quả |
|---|---|
| A — Classroom & grounded QA | **BLOCKED** — AI HTTP contract/runtime, source validation, indexing, malware scanner và end-to-end authorization chưa xác minh |
| B — Practice | **PARTIAL** — route + local frontend state tests; service runtime + complete UI adapter chưa verify |
| C — Official assessment | **PARTIAL** — Learning implementation và local tests tồn tại; BFF route có; không chạy PostgreSQL/runtime end-to-end |
| D — Notification | **PARTIAL** — Phase 3 local targeted evidence; Phase 4 browser/runtime/cross-service delivery chưa kiểm tra |
| E — Authorization & revocation | **PARTIAL** — backend fail-closed tests tồn tại; cross-service revocation runtime chưa chạy |

## Remaining blockers / Phase 5 readiness

- **BLOCKED:** SERVER-01 host/fingerprint/access verification; PostgreSQL integration, migrations on PostgreSQL, restart/recovery, Docker builds, cross-service E2E và real AI/RAG runtime.
- **BLOCKED:** Python 3.12 verification (local environment chưa được xác nhận là Python 3.12), key trust/rotation và production HTTPS/domain/certificate.
- **PARTIAL:** frontend Document/Learning adapters và complete Notification UI integration; event producers từ Document; analytics mở rộng.
- **BLOCKED:** AI/RAG HTTP contracts, grounded response/source revalidation, D6 checks trước xử lý/trước trả response.
- **SKIPPED:** load test 358 users, backup/restore và Production readiness (thuộc Phase 5; không truy cập Production).

**Kết luận:** Có thể tiếp tục Phase 5 runtime acceptance preparation, nhưng không thể tuyên bố MVP vertical slices hoặc system acceptance PASS. Phase 3 giữ trạng thái **LOCAL IMPLEMENTATION ACCEPTED WITH REMAINING GATES**; trạng thái này không thay thế runtime gates.
