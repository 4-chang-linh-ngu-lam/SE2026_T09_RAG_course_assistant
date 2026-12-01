# Báo cáo final integration và runtime acceptance

**Ngày:** 2026-12-01
**Branch:** `integration/team-consolidation`
**Merge checkpoint:** `66188b4340384d5fc57fade8e79e9f9a8e58090c`
**Trạng thái:** LOCAL IMPLEMENTATION VERIFIED — RUNTIME ACCEPTANCE PARTIAL/BLOCKED.
**Khuyến nghị:** **NOT READY FOR MAIN MERGE**.

## 1. Git và bảo toàn contribution

Không merge lại PR #50/#51/#52. Baseline `58d3a2fbd953a826fd516aa15db902df073d3b98` và merge commits gốc `cee6841`, `5e7ff12`, `53709d7` vẫn là ancestors. Không pull `main`. Candidate ở worktree riêng; worktree gốc, `docs/problem/` và `stitch-rag-consistency.zip` được giữ nguyên. SHA-256 của ZIP tại worktree gốc vẫn là `2E2018B8F7107E01066A666DBB4A633211D579A342A5066C80822A74F32DB64C`.

Giữ AI/RAG source contribution từ PR #51 và thuật toán hiện có; không tạo pipeline RAG default thứ hai. Giữ Landing contribution PR #50. Tutor UI/citation grouping/split viewer/reasoning UI của PR #52 được tích hợp chọn lọc vào BFF `/api/v1`; các parallel proxy families không tương thích không được dùng. Core/Document/Learning/Notification ownership baseline và Practice P1 protection được giữ. Merge history/authorship không bị rewrite.

## 2. Contract changes đã hoàn tất trong candidate

### Identity, authorization và BFF

- AI dùng shared `lumi_service_auth` với RS256 Service JWT, trusted issuer/kid, audience, scopes và caller checks. Không dùng Core HS256 secret hoặc `X-Service-Key` cho route mới.
- AI kiểm user session qua CORE-10; class action qua CORE-04 `AI_QUERY`; từ chối và dependency failure fail closed. Teacher Tutor config không mở khi Core action chưa cho phép.
- BFF có exact service allowlist, chuyển user bearer và không chuyển refresh cookie/service key. Tutor streaming errors giữ trạng thái unavailable/unknown thay vì fallback sang mock.

### Document ↔ AI và class PDF preview

- AI ingestion dùng durable submit/status, idempotency, remote identity, job-scoped file, size/content/checksum verification, fenced worker, recovery và bounded retry. Index chỉ publish sau khi source/index checks qua; source scope được revalidate trước/sau xử lý và trước citation.
- HTTP 409 chưa xác minh remote execution được giữ trong durable reconciliation hold, không đổi identity/key, không tự retry sau backoff và không đánh dấu FAILED. Chưa có upstream reconciliation API; operator intervention required, không giả success.
- Bổ sung `GET /api/v1/classrooms/{cid}/documents/{id}/versions/{vid}/preview`: User JWT, Core `DOCUMENT_READ` đúng lớp, grant active đúng document/lớp, document ACTIVE và exact active RAG version. Grant được đọc lại sau Core check. Chỉ PDF STORED được stream; response `no-store`, có document/version identity và SHA-256, không lộ storage key. BFF và Tutor/client dùng đúng version. Các format khác vẫn PARTIAL vì chưa có accepted structured extraction DTO; notes/bookmarks/canonical page locator cũng chưa được chốt.
- AI source identity dùng version UUID/index ref; AI từ chối phục vụ nếu Document active `index_ref` không khớp. Citation location không bịa page/title.

### Learning ↔ AI, Core và Notification

- Learning sở hữu durable question-generation/grading jobs, D6 policy check, idempotency, status và source revalidation. Câu hỏi AI là draft cần teacher review; essay grade là suggestion cần teacher confirmation; AI không ghi official grade.
- SQLite datetime/idempotency mismatch được xử lý bằng UTC normalization cho assignment schedule và DB datetime comparison. Retry cùng key giữ cùng deadline; policy deadline không đổi. PostgreSQL timezone behavior vẫn phải kiểm runtime.
- Core Notification không còn gọi trực tiếp `ClassroomRepository`; recipient resolution đi qua Classroom public interface. Outbox/inbox/worker baseline được giữ. PostgreSQL atomicity và cross-service delivery chưa được xác minh.

### RAG dependency packaging và dependency audit

- AI runtime extra nay khai báo các dependency có upper bound mà IDP thực sự dùng: PyMuPDF, Pillow, pdfplumber, OpenCV và pypandoc-binary. RAG runtime compatibility test kiểm đúng AI deployment manifest.
- `npm audit --audit-level=low`: 0 vulnerabilities sau cập nhật cùng major (Next 15.5.29, PostCSS 8.5.34, Sharp 0.35.6); không dùng `--force`.

## 3. AI owner status và capability còn mở

- Remote `feat/rag-ai-core-web` hiện vẫn ở `4d71c93a9dcc9f86531eefc586e1fbcebc34f228`; chưa có xác nhận của AI owner về contract mới trong lượt này. Candidate local triển khai/test contract Service JWT, ingestion, Learning jobs và reconciliation hold; remote branch chưa phản ánh các thay đổi đó.
- Chưa có AI owner confirmation cho exact scopes/callers, durable ingestion DTO/poll/reconciliation semantics và Learning job DTO/error contract. Cần owner review/acceptance trước system acceptance; đây không phải bằng chứng runtime.
- Learning question mapping hỗ trợ những kiểu engine/schema hiện có. Free-form difficulty chưa có mapping accepted sang `biet|hieu|van_dung`; SHORT_ESSAY chưa được engine generation hỗ trợ. Job kết thúc explicit FAILED, không tạo câu hỏi giả. Không tự đặt mapping.
- Legacy AI public quiz/export API không thuộc ownership contract hiện hành nên không được mount; regression tests cũ cho public path đã được chuyển thành test kiểm tra route vắng mặt, stale-job recovery và mapping Learning-owned worker. Quiz generation engine vẫn được gọi từ durable Learning job worker; RAG generation suite giữ coverage thuật toán.
- Analytics mở rộng còn PARTIAL: Learning Design/FRS nêu cohort denominator, điểm/lượt, topic mastery và “đủ dữ liệu” nhưng policy rounding/threshold chưa chốt. Không tự thêm threshold hoặc recommendation. AI analytics export chưa khả dụng nếu thiếu scope/policy được cấp.
- Teacher `AI_QUERY`/Tutor config chưa có Core policy mapping; fail closed.

## 4. Full local verification

Python 3.12 được dùng trong isolated worktree venv. Các test DB PostgreSQL không có URL cấu hình và tự skip; không có Production access.

| Suite/check | Kết quả thực chạy |
|---|---:|
| Core full suite | 395 passed, 176 skipped (PostgreSQL-dependent) |
| Document full suite, gồm PDF preview/OpenAPI/security/recovery adapter | 169 passed, 13 skipped (PostgreSQL-dependent) |
| Learning full suite, gồm D6/UTC idempotency/read models/generation validation | 78 passed |
| Notification full suite | 16 passed |
| AI full suite, gồm durable corpus recovery | 113 passed, 9 skipped (PostgreSQL-dependent) |
| RAG full suite | 332 passed trong hai lần chạy liên tiếp; một FutureWarning từ `fitz` mỗi lần |
| Shared Service JWT external-consumer package test | 1 passed sau khi bootstrap pip + setuptools trong venv riêng |
| Frontend `npm run check` | 292 passed; boundary/typecheck/tests đạt |
| Frontend `npm run build` | PASS; compile, typecheck, prerender và release scan đạt |
| Ruff trên changed service source/tests | PASS |
| OpenAPI snapshot/3.1 validator + AI migration graph | PASS; graph `0001` → `0006` tuyến tính |
| Root/AI Docker Compose `config --quiet` | PASS |
| `npm audit --audit-level=low` | 0 vulnerabilities |
| `git diff --check` | PASS |

Package test shared auth ban đầu fail vì isolated venv thiếu pip/setuptools; sau khi cài pip và setuptools chỉ trong `.venv`, test wheel + external-consumer install đạt. Không thay đổi system Python.

## 5. Runtime, E2E và performance gates

- Testing SSH host key ED25519 được đối chiếu với Windows `known_hosts` và fingerprint người dùng xác nhận; mọi kết nối dùng `StrictHostKeyChecking=yes`. Không bypass host-key verification.
- Server là Ubuntu 24.04.2 trong container/WSL2, 20 CPU nhìn thấy, 23 GiB RAM; cgroup không đặt giới hạn `cpu.max`/`memory.max`. Overlay mount 929 GiB; hai block device 1 TiB chưa xác minh persistent qua vòng đời thuê. GPU nhìn thấy: GTX 1660 SUPER 6 GiB và RTX 2060 6 GiB, driver 621.40. Python 3.12.3, PostgreSQL 16, internet HTTPS hoạt động.
- Docker CLI, Docker daemon, systemd và Docker Compose không có trong container. PostgreSQL được chạy native trên loopback; không truy cập host infrastructure ngoài container.
- Core PostgreSQL full suite ở checkout `15bc819`: **568 passed, 3 failed, 2 errors**. Hai failures cũ gọi Notification public routes qua Core; tests được cập nhật để xác minh route vắng mặt và chuyển inbox API coverage về Notification Service. Failure mang tên “outbox rollback” thực ra nằm ở assertion cuối: test dùng legacy Core notification worker rồi đòi Notification row trong Core DB. Các rollback assertions trước đó đạt; test mới xác minh mutation+outbox rollback cùng nhau, event recipient snapshot được commit sau retry, và replay không duplicate. Năm targeted Core PostgreSQL tests trên local PG18 đạt **5/5**; full Core suite local dừng ở 63% khi RAM khả dụng xuống 0,3 GiB.
- Document PostgreSQL suite tại checkout `3c95aca`: **177 passed, 5 failed**. Schema compare xác định migration `0001` thiếu `DocumentGrant.created_at`/`updated_at` và `DocumentVersion.updated_at`; revision `0002` bổ sung các TIMESTAMPTZ có default `now()`, không sửa revision cũ. Sửa test DB admin URL/password rendering, permission error assertion và fixture env contamination. Full Document suite trên local PostgreSQL **18.3** đạt **183 passed**, gồm credential/ACL, provisioning, schema parity và backfill hàng tồn tại. Đây là PG18 diagnostic evidence, không thay thế PostgreSQL 16 gate.
- AI PostgreSQL suite **10 passed** tại checkout `4bc6786`; AI subtree không đổi sau checkout đó. Current exact HEAD chưa chạy lại trên PostgreSQL 16. Các unit/SQLite test không thay thế gate này.
- Cross-service E2E đầy đủ chưa chạy. Không có Docker; native stack chưa được provision. Real inference chưa chạy: `LLAMA_MODE` mặc định `disabled`, pinned local model/SHA hoặc provider quota chưa được xác minh. Không gọi AI API và không dùng mock làm bằng chứng inference.
- Load test chưa chạy: SYS-T05/S-AC21 yêu cầu workload/SLO được chốt; không tự dùng provisional workload như acceptance. Backup/restore, restart/fault injection, real notification delivery, 358-user metrics và persistent-volume recovery đều **NOT RUN/BLOCKED**.
- Không ghi nhận production acceptance. Core outbox transaction test đã đạt targeted local PG18; Core full suite/PG16 vẫn còn gate. Document migration drift đã được sửa và full local PG18 suite đạt; PG16/runtime owner gates vẫn mở.

## 6. Acceptance matrix

| Area | Trạng thái | Ghi chú |
|---|---|---|
| Core Service JWT/CORE-10/CORE-04 adapters | LOCAL PASS | Testing fingerprint được xác minh; key rotation/consumer rollout còn gate |
| Core PostgreSQL/outbox atomicity | PARTIAL — TARGETED PG18 PASS | Rollback, recipient snapshot, event persistence/replay dedupe và Core Notification ownership tests đạt targeted; full Core suite bị dừng do RAM, PG16 full suite chưa xác minh |
| Document schema/persistence | LOCAL PG18 PASS / PG16 GATE OPEN | Migration 0002 bổ sung `DocumentGrant.created_at/updated_at` và `DocumentVersion.updated_at`; full Document suite 183 pass trên PG18.3, chưa có PG16 runtime verification |
| Document ingestion/source validation/reconciliation hold | LOCAL PASS / RUNTIME BLOCKED | AI owner acceptance, concurrency/restart và PostgreSQL 16 durability còn mở |
| Document class preview | PARTIAL | PDF exact active version đã implement/test; structured preview format khác chưa có accepted DTO |
| Learning jobs/D6/grading ownership | LOCAL PASS / CAPABILITY PARTIAL | Difficulty/SHORT_ESSAY mapping chưa chốt |
| Notification delivery/outbox atomicity | PARTIAL — Phase 3 gate | Core không mount public Notification routes; equivalent Notification API privacy/read tests ở Notification Service. Cross-service PostgreSQL persistence/delivery E2E chưa chạy |
| Analytics mở rộng | PARTIAL — Phase 4 scope | Threshold/cohort/recommendation policy còn mở |
| Tutor/BFF/Frontend | LOCAL PASS | Live PDF preview nối qua BFF; real AI/RAG và owner TutorConfig policy chưa nghiệm thu |
| PostgreSQL/runtime/E2E/performance | BLOCKED / PARTIAL | Native PostgreSQL đã chạy; failures ở Core/Document nêu trên, Docker/E2E/backup/load còn NOT RUN |
| Phase 5 | NOT READY FOR MAIN MERGE | Core outbox, Document migration runtime, E2E, real inference, reliability và load gates chưa đạt |

## 7. Git closeout

Implementation source checkpoint trước lượt final acceptance là `cd8b9c58a95075cd5f87a24e8a7533c2e5a52a2f`; remediation/test/migration/report commits được push fast-forward, không rewrite original history/authorship. Current code/test HEAD trước report-only closeout: `240d224d26c7ab43b11f362a684448420b5ed7f4`; local branch ahead 2 commits chưa push tại thời điểm ghi dòng này. Không push `main`, không mở/đóng PR, không merge và không deploy.

## 8. Phase 5 targeted remediation — 2026-12-01

| Finding | Trạng thái | Thay đổi/evidence |
|---|---|---|
| INT-RV01 — Citation version identity | CLOSED locally | `source_id` (version UUID theo AI contract) được giữ thành `CitationItem.sourceVersionId`, gồm conversation history và preview target. Viewer gửi đúng immutable version; không fallback sang current version. Thiếu/sai UUID hiển thị unavailable. Frontend regression bao gồm V1 active, V2 active, missing/malformed identity và history; Document preview tiếp tục kiểm tra active version/grant. |
| INT-RV02 — Durable corpus recovery | PARTIAL — source implemented, runtime/owner acceptance open | AI có bảng `index_recovery_jobs`, migration 0006, dedupe key, lease/run fencing, retry/poll/restart recovery và chỉ báo success khi local corpus/index_ref tương thích. Corpus missing/incompatible tự xếp durable recovery. Document-owned `POST/GET /internal/v1/versions/{version_id}/index-rebuilds` tạo ingestion job mới với identity riêng; job dùng lại Document worker/job-scoped file read, revalidate active version/grant và cập nhật index_ref qua Document `finish`. Canonical JSON endpoint không được gọi. Local AI/Document tests đạt; PostgreSQL concurrency/restart và cross-owner contract approval chưa chạy/nhận. |
| INT-RV03 — Learning generation | VALIDATION CLOSED; capability PARTIAL | Learning public DTO và AI internal DTO chỉ nhận `SINGLE_CHOICE`, `MULTIPLE_CHOICE`, `TRUE_FALSE` với difficulty `biet|hieu|van_dung`; unsupported input, gồm `SHORT_ESSAY`, bị reject trước durable enqueue. Manual SHORT_ESSAY authoring/grading giữ nguyên. Mapping audit: `SINGLE_CHOICE → single_choice`, `MULTIPLE_CHOICE → multiple_choice`, `TRUE_FALSE → true_false_4` đều implemented trong AI quiz blueprint adapter. `SHORT_ESSAY` chưa có AI representation được chấp thuận; generation requirement/decision còn cần Learning/AI owner chốt. Ba difficulty `biet`, `hieu`, `van_dung` được Learning DTO và AI worker dùng trực tiếp; alias khác chưa có mapping được chấp thuận. |
| INT-RV04 — Corpus cache/test | CLOSED locally | Production writer dùng atomic replacement (`atomic_write_bytes`). Regression đổi bước rewrite cuối sang `atomic_write_text`, phản ánh đúng writer contract và tránh test phụ thuộc vào Windows timestamp collision khi ghi đè in-place. Hai full RAG runs liên tiếp đạt 332/332. Cache code không đổi. |

Targeted tests Python 3.12: AI recovery/ingestion/Document client **20 passed**; Document internal API/auth/contracts/worker **56 passed**; Learning generation contract **8 passed**. Frontend `npm run check` **292 passed**. `npm run build`, `npm audit --audit-level=low` và Ruff đều đạt ở candidate. PostgreSQL-dependent tests vẫn skip do không có URL/server; Docker daemon không chạy. INT-RV02 vẫn PARTIAL, không được coi là runtime-closed trước PostgreSQL concurrency/restart evidence và AI/Document owner acceptance.

## 9. Phase 5 autonomous server execution — 2026-12-01

Baseline trước server `15bc819`; latest local code/test candidate trước báo cáo `240d224d26c7ab43b11f362a684448420b5ed7f4`, branch `integration/team-consolidation`. Original merge commits vẫn là ancestors. Không sửa worktree gốc, `docs/problem/` hoặc `stitch-rag-consistency.zip`.

Fingerprint trong Windows `known_hosts` khớp SHA-256 người dùng xác nhận. Server preflight thật: Ubuntu 24.04.2 trong container/WSL2; 20 CPU, 23 GiB RAM, cgroup không giới hạn CPU/RAM; overlay 929 GiB, persistent storage chưa xác minh; GTX 1660 SUPER 6 GiB + RTX 2060 6 GiB, driver 621.40; Python 3.12.3, PostgreSQL 16, HTTPS internet hoạt động. Docker CLI/daemon, Compose và systemd không có. Đã chuyển sang native PostgreSQL; DBs/roles test Core, Document, AI riêng và Document destructive guard giới hạn 127.0.0.1.

Rental start theo thông tin người dùng: 10:25:33 GMT+7. Tại lần kiểm tra cuối 13:31 GMT+7, elapsed khoảng 3 giờ 6 phút. Nếu provider làm tròn từng giờ, ước tính 4 giờ × 1.750 + 30 = **7.030 VND**; billing console chưa xác minh nên đây là estimate, không phải số tiền invoice. Mức 5 giờ là 8.780 VND; mốc 15:25:33 GMT+7 sẽ vượt budget nếu tính sang giờ thứ sáu. Sau nhiều lần SSH timeout, không còn test nào chạy; đã thông báo **SERVER ENVIRONMENT BLOCKED — SAFE TO RELEASE RENTAL**. Tóm tắt và test counts được ghi ở đây; raw logs còn trên container và không đồng bộ được sau timeout. Không có artifact nguồn cần thiết nào chỉ tồn tại trên server.

Kết quả PostgreSQL được phân biệt theo checkout: Core full suite 568 pass/3 fail/2 error ở `15bc819`; sau cập nhật ownership/outbox assertions, targeted Core local PG18 5/5 pass. Document server suite 177 pass/5 fail ở `3c95aca`; sau migration/test remediation, local PG18 suite 183/183 pass. AI PG suite 10/10 pass ở `4bc6786`; AI subtree không đổi sau checkout đó. Không xem các kết quả này là full PG16 PASS của candidate `240d224`. SSH timeout ngăn việc chạy lại Core full hoặc PG16 exact-candidate tests trên server.

Acceptance gates ở current candidate: Core transactional outbox regression **PASS trên local PG18 targeted**, nhưng full Core suite/PG16 chưa đạt; Document migration `0002` và full suite **PASS trên local PG18**, PG16 runtime verification chưa có; AI PostgreSQL suite 10/10 đã chạy ở checkout trước đó, exact current HEAD/PG16 chưa rerun. Cross-service E2E, real AI/RAG, Notification delivery, backup/restore, worker fault/restart và 358-user load **NOT RUN**. Docker runtime **BLOCKED**. `LLAMA_MODE` mặc định `disabled`; model/provider/quota chưa được xác minh, không gọi API. SYS-T05/S-AC21 workload/SLO chưa được chốt.

**Final verdict: NOT READY FOR MAIN MERGE.** Current code/test HEAD trước report-only closeout là `240d224d26c7ab43b11f362a684448420b5ed7f4`; report commit follows. No PR, merge or deployment.

## 10. Phase 5 acceptance matrix

| Criterion | Status | Evidence / remaining gate |
|---|---|---|
| SERVER-01 SSH identity | PASS | ED25519 key in Windows `known_hosts` matched user-confirmed SHA-256; all SSH commands used strict checking. |
| Testing resources | PARTIAL | Ubuntu 24.04.2 container/WSL2, 20 CPU, 23 GiB RAM, GPUs and overlay observed; persistence across restart not verified. |
| Native PostgreSQL 16 | PASS — setup | Loopback cluster accepted connections; isolated Core/Document/AI DB roles and Document safety guards were verified. |
| Core PostgreSQL suite | PARTIAL | 568 passed, 3 failed, 2 errors at `15bc819`; failures were stale Core Notification route/delivery assertions. Updated atomicity/ownership tests pass 5/5 targeted on local PG18; full Core suite stopped at 63% for RAM. |
| Document PostgreSQL suite | LOCAL PG18 PASS / PG16 NOT RUN | 183 passed on isolated PostgreSQL 18.3, including migration `0002`, metadata parity, database identity/ACL and existing-row timestamp backfill. |
| AI PostgreSQL suite | PARTIAL | 10 passed at `4bc6786`; current candidate was not re-run after integration-test updates. |
| Docker images/runtime | BLOCKED | Docker, Compose and systemd are unavailable in the server container. |
| Cross-service E2E | NOT RUN | No full native service stack; no end-to-end authentication, document, learning or notification flow. |
| Real AI/RAG inference | NOT RUN | No real provider call; `LLAMA_MODE` defaults to `disabled`, pinned model/provider quota not verified. |
| Notification delivery / outbox atomicity | PARTIAL | Core transactional outbox rollback/commit/replay verified targeted on PG18; cross-service Notification delivery remains untested. |
| Worker restart/fencing/recovery | PARTIAL | Local tests and prior AI PostgreSQL coverage exist; current-candidate PostgreSQL restart/concurrency/fault evidence is absent. |
| Backup/restore | NOT RUN | No backup/restore exercise or data-integrity evidence. |
| Load/SLO 358 users | BLOCKED | SYS-T05/S-AC21 workload/SLO remain unapproved; no load run. |
| AI/Document owner acceptance | BLOCKED | No owner confirmation for proposed recovery contract. |
| Final recommendation | **NOT READY FOR MAIN MERGE** | Full Core/PG16, cross-service E2E, real inference, Notification delivery, reliability and load gates remain open. |

Raw pytest logs remained on the rented container and could not be transferred after SSH timeouts. Test summaries and failure names are recorded above; raw-log transfer remains **PARTIAL**. No test/benchmark process was active at the last reachable check. The temporary local PostgreSQL 18 cluster was stopped and its test-only directory/credentials removed. No application data or source fix exists only on the server.

## 11. PostgreSQL remediation findings and Technical Lead decisions

| Finding | Root cause / remediation | Evidence / remaining status |
|---|---|---|
| P5-RV01 Notification ownership | Core did not mount `/api/v1/notifications`; old Core tests exercised the legacy inbox worker/API after public ownership moved to Notification. Updated Core tests to assert the route is absent and verify the Core outbox producer; Notification's own API tests cover recipient-only read/pagination behavior. | Local PG18 targeted ownership/journey tests **5 passed**; Notification public API tests **2 passed**. Cross-service Notification delivery is still not verified. |
| P5-RV02 Transactional outbox rollback | Failure was the stale post-retry assertion requiring a Notification row in Core's DB. The transaction-failure assertions already verified import user, roster, membership, preview and outbox rollback. The regression now checks no new outbox row on failure, one correctly scoped event after retry, and no duplicate on replay. | Targeted local PostgreSQL 18 test **1 passed**; no runtime defect identified. Full Core suite/PG16 still remains an acceptance gate. |
| P5-RV03 Document migration | `Base` provides audit timestamps, but migration `0001` omitted `DocumentGrant.created_at/updated_at` and `DocumentVersion.updated_at`. Added `0002` with timezone-aware, non-null `now()` defaults; added an existing-row backfill test. Test DB URL rendering and DBAPI-vs-SQLAlchemy test connection usage were also corrected. | Local PostgreSQL 18 full Document suite **183 passed**, including upgrade, metadata parity, ACL, provisioning and existing-row timestamp backfill. PG16 server verification did not run. |
| P5-RV04 Remaining Core errors | Full suite's `test_crash_after_insert...` and classroom scope roster case emitted errors, but both pass in isolation. | Five targeted Core PG18 rollback/ownership/error tests **5 passed**. Full-suite order interaction root cause remains **UNKNOWN** because the Core full run was stopped for RAM pressure and raw logs could not be transferred. |
| P5-RV05 Local PostgreSQL | Local PostgreSQL 16 is unavailable. PostgreSQL 18.3 binaries were present; Docker daemon is unavailable and WSL exposes only `docker-desktop`. | Used a temporary loopback-only PG18.3 cluster with constrained connections/memory for targeted Core/full Document tests. PG16 was not installed because local free RAM fell to 0.2 GiB; no PG16 PASS is claimed. Cluster, test DB credentials and data were removed after stopping it. |

### Decisions requested from Technical Lead

| Decision | Proposed/known values from current design | Approval needed |
|---|---|---|
| SYS-T05 / S-AC21 load acceptance | 358 CCU and provisional mix: classroom/feed 35%, Document 20%, practice/assignment 25%, AI Tutor 15%, Notification 5%; provisional p95 CRUD ≤500 ms, auth ≤200 ms, analytics ≤2 s, AI timeout 60 s, 5xx <1%. Think time, ramp, duration, arrival model, sample count and client-vs-server latency are not set. | Approve exact workload, ramp/duration, metric boundaries and thresholds before any load run is counted. |
| Real AI/RAG configuration | `LLAMA_MODE=disabled` by default. Local mode requires pinned repo/revision/variant, model SHA, llama-server artifact, context/output limits and GPU profile. Provider mode requires base URL/model and a secret-managed key. | Select local/provider mode and exact model; for a paid provider approve quota, cost cap, rate limits and timeout. No paid API call was made. |
| Recovery contract | AI durable recovery calls Document-owned re-ingestion operations with scoped authorization and reconciliation. | AI and Document owners still need to accept DTOs/scopes, retry/reconciliation semantics and acceptance tests. |

Do not mark any of these acceptance decisions as PASS until approved and verified.
