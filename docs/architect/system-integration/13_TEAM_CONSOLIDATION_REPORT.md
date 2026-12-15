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

### Earlier TL decision-options snapshot (superseded by Section 14)

| Decision ID | Vấn đề | Phương án A | Phương án B | Phương án C | Recommended option (chưa phê duyệt) | Lý do | Ảnh hưởng MVP | Chi phí | Acceptance criteria |
|---|---|---|---|---|---|---|---|---|---|
| TL-AC-01 | Workload 358 CCU | Mix đề xuất: classroom/feed 35%, Document 20%, practice/assignment 25%, Tutor 15%, Notification 5% | Chỉ CRUD/classroom, loại AI | TL cung cấp mix đo từ telemetry/dataset | A làm baseline có điều kiện, giữ Tutor tách riêng và không đồng nhất CCU với inference concurrency. | C có độ tin cậy cao nhất nếu có dữ liệu thực; B không đại diện tải tích hợp. | A bao phủ các service MVP. | Chi phí generator tăng theo số VU; real AI có quota riêng. | SYS-T05, S-AC21, S-AC22; chốt mix, think time, arrival model và tỉ lệ lỗi trước khi tính acceptance. |
| TL-AC-02 | Performance SLO | Giữ provisional p95 CRUD ≤500 ms, auth ≤200 ms, analytics ≤2 s, AI timeout 60 s, HTTP 5xx <1% | Thay bằng ngưỡng TL/QA cung cấp | Chỉ ghi số đo, chưa kết luận đạt SLO | A để chuẩn bị harness, nhưng không coi là acceptance khi chưa được duyệt. | A theo tài liệu hiện tại; B cần owner/workload; C tránh false PASS. | Chỉ A/B có ngưỡng nghiệm thu; C chưa thể quyết định đạt. | Không tăng chi phí đáng kể ngoài thời gian đo. | SYS-T05, S-AC21/S-AC22; chốt percentile, client/server boundary, error denominator, warmup và exclusions. |
| TL-AC-03 | Thời lượng load test | 10 phút warmup + 30 phút steady state | 5 phút warmup + 15 phút smoke | Thời lượng dài do TL/QA chỉ định | A cho acceptance chính; B chỉ dùng kiểm tra harness, không chứng minh sustained capacity. | A phát hiện drift/backlog; B không đủ đánh giá ổn định. | B chỉ chứng minh smoke; A/C có thể hỗ trợ sustained capacity. | A tăng chi phí thuê máy so với B. | SYS-T05, S-AC21/S-AC22; chốt ramp profile, sample sufficiency, cool-down và tiêu chí dừng sớm. |
| TL-AC-04 | AI provider/model | Local model đã pin commit/variant/SHA và inference server | Provider OpenAI-compatible được TL chọn | Giữ AI disabled, chỉ chạy non-AI integration | C cho lượt chuẩn bị miễn phí; chọn A/B sau khi xác nhận model/endpoint và owner. | A tránh phí request; B cần quota; C giữ fail-closed. | C không nghiệm thu Tutor/generation real. | A cần GPU/model storage; B có thể phát sinh phí; hiện chưa gọi paid API. | S-AC11/S-AC13/S-AC15; ghi model/version/SHA, timeout, deterministic evidence policy, health và real-inference trace. |
| TL-AC-05 | Embedding/reranking configuration | BGE-M3 ONNX 1024 chiều, identity pin và reranker ONNX với artifact pin | Dense/embedding-only, không rerank | Cấu hình do AI owner xác nhận cho corpus | Cần AI owner xác nhận; A là candidate để tái lập corpus tương thích, không tự áp vào runtime. | C tránh index incompatibility; B đổi retrieval behavior. | C giữ khả năng so sánh đúng corpus. | A cần CPU/RAM và dung lượng model cao hơn; B rẻ/nhanh hơn. | S-AC11/S-AC12; record model/tokenizer SHA, pooling, chunking version, reranker SHA, index identity và citation evaluation. |
| TL-AC-06 | AI API quota/cost cap | 0 paid quota, local-only | Quota/cap do TL điền và approve | Provider key không giới hạn chi phí | A cho lượt local; nếu chọn B phải đặt cap, rate limit và alert trước request đầu. | C không giới hạn chi phí nên không khuyến nghị. | A/B có cost guard; C tăng rủi ro vận hành. | A không phát sinh API cost; B bounded cost; C không có cap. | S-AC11/S-AC13/S-AC15; evidence tổng request/token/cost, quota exhaustion handling và no-mock-success. |
| TL-AC-07 | Corpus recovery owner acceptance | AI gọi Document-owned rebuild contract trong candidate | Document owner định nghĩa contract thay thế | Giữ recovery disabled và operator intervention | C đến khi AI + Document owners chấp thuận DTO, scopes, idempotency/reconciliation và test. | A chưa được owner/runtime xác minh; B có thể yêu cầu sửa source; C fail-closed. | C giảm tự phục hồi nhưng tránh kích hoạt contract chưa được chấp thuận. | Chủ yếu engineering/test time; A/B thêm chi phí tích hợp. | S-AC10/S-AC12/S-AC17/S-AC22; restart, lease expiry/fencing, dedupe, revoked/superseded source, checksum, exact index_ref và PG16 persistence. |
| TL-AC-08 | SHORT_ESSAY generation | Giữ manual authoring/grading | AI tạo draft cần teacher review | AI generation + rubric/grade automation | A đến khi Learning/AI owner chấp thuận semantics và rubric. | A giữ authority hiện tại; B/C cần quyết định về semantics. | A bảo toàn MVP; B mở rộng capability; C đổi grading risk/scope. | A không thêm API/model cost; B/C cần engineering và AI usage. | S-AC13 và Learning MVP FRS/Business Rules; chốt provenance, rubric, teacher approval, grade authority và regression. |
| TL-AC-09 | Difficulty mapping | Chỉ nhận `biet`, `hieu`, `van_dung` | Owner duyệt alias mapping tường minh | Reject input ngoài enum accepted | A+C như implementation hiện tại; không tự map alias. | Giữ nghĩa nhất quán giữa Learning và AI. | Mapping mới có thể đổi capability MVP. | Thấp, chủ yếu owner review và test. | S-AC13; request/schema, persisted draft value, generated question và tests phải chứng minh mapping ổn định hoặc reject trước enqueue. |

Đây là bảng phương án tại checkpoint cũ; trạng thái “chưa phê duyệt” đã được thay bằng quyết định TL-AC-01..09 ở Section 14. Technical Lead acceptance không thay cho owner acceptance, implementation, static verification, runtime verification hoặc acceptance PASS.

## 12. Chuẩn bị local cho lượt Testing tiếp theo

### Core PostgreSQL test isolation (P5-RV04)

Hai lỗi order-only được chạy lại độc lập và theo nhóm tuần tự trong process mới trên database loopback riêng: `test_crash_after_insert_rolls_back_then_replay_dedups` và `test_cached_classroom_mutation_cannot_cross_changed_school_scope[roster]` đều pass riêng; targeted nhóm Core đạt 5/5 trên PostgreSQL 18.3. Full Core run local dừng ở 63% khi RAM khả dụng còn khoảng 0,3 GiB; đây **không** phải single-process full-suite PASS và không đủ raw log để truy nguyên thứ tự test làm lỗi.

Fixture review: các nhóm PostgreSQL tạo engine/database ở fixture module/function scope; fixture teardown đóng session/connection và gọi `engine.dispose()`; transaction fixtures rollback outer transaction/savepoint. Một số migration/integration tests tạo database riêng rồi dispose cả engine child/admin. Không phát hiện background worker toàn cục trong hai case order-only. Vì không có trace/raw log đầy đủ, chưa kết luận được còn connection/session leak, transaction contamination, global app state hay memory retention. Lần sau chạy đúng thứ tự collect của `pytest --collect-only`, tuần tự theo file/nhóm có process isolation và timeout; thu JUnit + RSS trước/sau mỗi nhóm. Chỉ ghi segmented PASS cho nhóm thật sự hoàn tất; không suy ra full-suite PASS.

### PostgreSQL verification và test invocations

Local không có PostgreSQL 16; PostgreSQL 18.3 isolated là diagnostic only. PG18 full Document 183/183 và targeted Core 5/5 đã chạy; PG16 chưa xác minh. Docker daemon unavailable trên local; PG16 install không thử vì RAM khả dụng thấp tới khoảng 0,2 GiB. Local PG18 cluster/test data/credentials đã dừng và xóa. Lần thuê sau chạy tuần tự, mỗi service DB riêng, pool/concurrency giới hạn; không chạy song song suites:

```sh
# Core: chạy targeted PostgreSQL first, rồi phân nhóm theo collect order; không gọi full suite một lượt khi RAM thấp.
(cd services/core && python -m pytest tests/notification/test_postgres.py tests/identity/test_router.py -q -W error -p no:cacheprovider)
# Document: toàn bộ PostgreSQL schema/migration integration.
(cd services/document && python -m pytest tests/integration/test_postgres_schema.py -q -W error -p no:cacheprovider)
# AI: durable jobs, migrations, leases/fencing và HTTP contracts.
(cd services/ai && python -m pytest tests/test_postgres.py -q -W error -p no:cacheprovider)
```

Trên checkout trước, AI PostgreSQL 10 tests pass; không phải exact current HEAD evidence. Core có local PG18 targeted 5 pass nhưng full-suite interaction chưa rõ; Document local PG18 183 pass nhưng PG16 chưa chạy. Không tính skip thành PASS.

### Runtime E2E readiness at the prior local-preparation checkpoint

Các scenario component-level có thể gọi trực tiếp, độc lập: Core auth/classroom (`services/core/tests/security/test_http_journey.py`, classroom authorization); Document upload/preview/revocation (`services/document/tests/test_public_api.py`, `test_ingestion_worker.py`); AI Tutor/recovery (`services/ai/tests/test_postgres.py`, `test_index_recovery.py`); Learning assignment/practice/D6 (`services/learning/tests/test_assessment_logic.py`, `test_practice_feedback_policy.py`, `test_d6_policy.py`); Notification delivery/dedup (`services/notification/tests/test_worker.py`, `test_public_api.py`); database backup/restore chưa có executable acceptance scenario. Mỗi lệnh chạy bằng `python -m pytest <paths> -q -W error -p no:cacheprovider` từ service tương ứng; PostgreSQL cases cần `TEST_DATABASE_URL`/service-specific disposable URL.

Đây là test suites theo service, không phải cross-service runtime E2E scripts. Chưa tạo wrapper giả làm E2E: Compose hiện không định nghĩa AI service; không có full-stack seed/identity contract và key/trust bundle đã cấp; AI default disabled; malware scanner và AI upstream chưa sẵn sàng. Runtime automation còn **BLOCKED** đến khi owners cung cấp các dependency/keys và scenario credentials an toàn. Các bước sau đó phải thêm timeout, structured JUnit/JSON results, per-scenario cleanup và health gate trước khi kết quả được tính acceptance. Backup/restore vẫn cần riêng SYS-T06.

### Verification local của lượt chuẩn bị

Python 3.12.16 / pytest 8.4.2 / Ruff 0.17.6. Ruff trên Core, Document, AI, Learning và Notification source/tests: **PASS**. Static Alembic heads: Core `0014`, Document `0002`, AI `0006_index_recovery_jobs`, Learning `0002_attempt_submission_reason`, Notification `0001_notification_schema`, không phát hiện nhiều head. Targeted selection chạy tuần tự: Core 13 passed/5 PostgreSQL skipped; Document 20 passed; AI recovery 8 passed; Learning D6/practice 37 passed; Notification worker/API 8 passed. Tổng **86 passed, 5 skipped**; skip Core là do không có PostgreSQL URL trong lượt này, không tính PASS. `git diff --check`: PASS. Không có source thay đổi trong lượt chuẩn bị; không chạy lại full suites. Alembic head check là graph validation, không thay migration-upgrade acceptance trên PostgreSQL 16.

### One-command Testing bootstrap at the prior local-preparation checkpoint — readiness BLOCKED

Compose đã có PostgreSQL 16 image, migration jobs và Core/Document/Learning/Notification/Web/Gateway profiles; có health checks, separate databases/roles (Document/Notification/Learning) và named volumes. Provisioning cần file env ngoài Git, per-service private key file + trusted-key JSON, audience/scope/caller alignment, AI endpoint/model decision và test-only users/data. Compose không build/chạy AI; không được dùng `DOCUMENT_AI_MODE=mock` làm inference acceptance. Lệnh Compose phù hợp sau khi chuẩn bị `.env.testing` và key mounts là `docker compose --env-file .env.testing --profile document --profile learning --profile notification --profile gateway up --build --wait`; đây mới provision service stack hiện có, chưa phải full AI/E2E bootstrap. Không chạy local vì daemon unavailable và không tạo/cam kết secrets.

Đây là trạng thái tại checkpoint chuẩn bị local trước đó. Section 13 dưới đây supersede trạng thái bootstrap/Compose/E2E script bằng implementation và verification mới nhất.

### Tài nguyên thuê tối thiểu và ước lượng (ước tính, không phải measured acceptance)

| Tài nguyên | Minimum đề xuất | Bằng chứng đo được / giới hạn |
|---|---|---|
| CPU | 8 vCPU cho chạy suite tuần tự; 12+ vCPU nếu chạy stack + inference | Server trước nhìn thấy 20 CPU; allocation thực không được provider xác nhận. |
| RAM | 16 GiB; ưu tiên 24 GiB | Local 7,7 GiB bị full Core run làm RAM khả dụng giảm còn 0,3 GiB; server trước nhìn thấy 23 GiB. |
| Storage | 100 GiB SSD trống cho images, DB, test artifacts; 200 GiB nếu pin model local | Server trước overlay 929 GiB, persistent lifetime chưa xác minh; actual usage/model download chưa đo. |
| GPU | Không bắt buộc cho PostgreSQL/service tests; chỉ cần nếu AI owner chọn local GPU inference, VRAM theo model đã pin (khuyến nghị tối thiểu 8 GiB, phải xác minh model) | Server trước có GTX 1660 SUPER 6 GiB và RTX 2060 6 GiB riêng biệt; chưa chạy inference acceptance. |
| Runtime privilege | Docker Engine + Compose v2 và quyền thao tác trong isolated Testing host/container; không privileged-container escape | Server trước không có Docker/Compose/systemd; native PG16 đã chạy được. |
| Database | PostgreSQL 16, loopback/private bind, disposable databases/roles riêng cho Core/Document/AI/Learning/Notification | Server trước chạy PostgreSQL 16; local chỉ PostgreSQL 18.3. |
| Thời gian | Setup 30–45 phút; targeted PG + recovery 60–90 phút; E2E/backup 60–90 phút; load 30–60 phút sau khi workload được duyệt. Tổng dự trù 3–4 giờ, không gồm model download hoặc lỗi hạ tầng. | Ước tính theo suites tuần tự và lần thuê trước; billing hourly ceiling cần tính 4 giờ ≈ 7.030 VND gồm 30 VND fee ở rate 1.750 VND/giờ; xác minh billing trước khi thuê. |

Không bắt đầu load test trước khi TL chốt TL-AC-01..03; không tải model hoặc gọi paid API trước TL-AC-04..06. Ưu tiên PG16, Core memory/order diagnosis, Document/AI PostgreSQL, rồi functional runtime. Nếu Docker/AI upstream không đạt preflight trong 10–15 phút, chuyển sang native DB và đóng các gates không thể kiểm chứng; không kéo dài phiên thuê.

## 13. Phase 5 deployment readiness — local implementation

### Implementation completed locally

- Root `compose.yaml` có service AI API, AI worker, AI migration và AI database provisioning trên PostgreSQL 16, dưới profile `ai`; dùng root build context và `services/ai/Dockerfile`. Các service AI dùng DB riêng `lumi_ai`; Core dùng DB/role riêng, các service khác giữ provisioning/API boundaries hiện có. AI index có named volume; Document file storage giữ volume hiện hữu.
- AI Docker image cài `packages/service-auth` và `[rag]` Python extra, copy RAG library vào `/srv/rag`; `PYTHONPATH` được sửa thành `/srv` để `import rag` khớp layout. Compose wiring dùng `http://core`, `document`, `learning`, `notification`, `ai` trên internal bridge. Next BFF nhận `AI_API_URL`; Nginx tiếp tục route về Web/BFF và chặn internal paths.
- PostgreSQL, Core, Web, Learning, Notification và Gateway host bindings chỉ dùng `127.0.0.1`; Document và AI không publish host ports. Compose config kiểm tra tất cả bindings vẫn ở loopback. AI/Document/Learning/Notification có DB/migration/worker dependencies và health checks; Web/Gateway có health probes. Compose DB/init scripts không mount Production credentials.
- `tasks/testing/provision_service_jwt.py` tạo RSA-2048 RS256 key riêng cho Core/Document/Learning/Notification/AI, key ID từ public-key fingerprint, 12 caller-service trust edges với 26 scope bindings theo issuer/subject/audience/caller và env file riêng. Private-key files 0600, public directory/files readable, private file owner gắn theo UID container khi chạy root trên Linux. Core user-session HS256 key được tạo riêng; không sinh hoặc truyền `X-Service-Key`/`INTERNAL_SERVICE_SECRET`. Toàn bộ output nằm trong `.testing/`, được ignore. `compose.testing.yaml` bổ sung key/model mounts cho Testing; Compose development mặc định không phụ thuộc file key Testing.
- `tasks/testing/bootstrap_testing.py` có preflight Ubuntu 24.04/Python 3.12/root/Docker Engine + Compose, CPU/RAM/cgroup/disk/GPU checks, config validation, build tuần tự, `up --wait`, seed synthetic Core fixture và runtime smoke. Mọi lệnh có timeout; structured log đặt dưới `.testing/bootstrap.jsonl`; lỗi dừng bootstrap và giữ synthetic volumes để điều tra. `--cleanup` dừng/xóa containers; `--cleanup --remove-volumes` xóa volumes mang project `lumi-testing`.
- `tasks/testing/e2e_smoke.py` chạy Gateway health, Core login qua BFF, classroom list và Document internal endpoint không JWT phải từ chối. Script phát rõ BLOCKED/NOT RUN cho Document upload/indexing, Tutor citation, revocation, Learning grading, notification delivery, dependency fault và corpus recovery; không tính mock là runtime evidence.
- `tasks/testing/run_core_segmented.py` thu actual pytest collect order, rồi chạy từng test module trong process mới, theo đúng thứ tự module; ghi JSON count/RSS/elapsed/JUnit, có timeout và RSS cutoff. Kết quả chỉ được báo segmented, không tuyên bố single-process full-suite PASS.

### Lệnh dùng trên Testing host đã đủ tài nguyên

```sh
python3.12 -m tasks.testing.bootstrap_testing
python3.12 tasks/testing/e2e_smoke.py --env-file .testing/testing.env
# Sau khi export TEST_DATABASE_URL trỏ vào disposable PostgreSQL 16:
python3.12 -m tasks.testing.run_core_segmented
python3.12 -m tasks.testing.bootstrap_testing --cleanup
# Chỉ khi xác nhận xóa synthetic Testing data: thêm --remove-volumes.
```

E2E command chạy trong bootstrap tự động; lệnh standalone giúp chạy lại sau khi stack đã healthy. Bootstrap tạo profile Testing và không có đường deploy Production. Secret từ `.testing/testing.env` không được đưa vào arguments/log output. GPU không bắt buộc cho DB/service suites; AI image dùng CPU ONNX runtime, còn local GPU LLM server/provider phải được quyết định và pin riêng trước khi cấu hình.

### Verification thực hiện trong lượt này

| Kiểm tra | Kết quả |
|---|---|
| Python script syntax (`py_compile`) | PASS — provisioning, bootstrap, smoke E2E, segmented Core runner và tests |
| Service JWT provisioning/contract tests | **29 passed** — RSA key separation, generated user/service keys, 12 caller-service edges/26 scoped operations, rejection scope binding và generated full Compose config |
| PostgreSQL 16 database-provisioning smoke | **1 passed** — temporary 512 MiB container, `--network none`, không publish port/volume; tạo/retry Core + AI roles/databases, xác minh Core role non-superuser và bị từ chối kết nối chéo AI DB; container tự xóa sau test |
| Ruff | PASS trên toàn bộ changed Python scripts/tests |
| `docker compose config --quiet` | PASS trên Compose mặc định; provisioning test chạy `config --format json` cho mọi profile với generated Testing environment và xác minh service graph/loopback-only published ports |
| Shell syntax | PASS — `bash -n tasks/testing/provision_database.sh` |
| Migration graph | PASS — static Alembic heads của năm services được kiểm tra tại mục verification lượt này; không thay migration execution trên PostgreSQL 16 |
| `git diff --check` | PASS |
| Docker build, migrations, health/runtime E2E | NOT RUN — Docker Engine hiện kết nối được ở local Windows, nhưng runtime báo Linux Desktop với 16 CPU và khoảng 3.7 GiB RAM; dưới ngưỡng 16 GiB available và không phải Ubuntu 24.04. Không build/start để tránh OOM. |

Local smoke E2E không chạy vì không có full Testing stack/config secrets; không thuê server, không SSH và không gọi AI API trả phí. PostgreSQL 16 smoke chỉ chứng minh logic DB provisioning trong container giới hạn, không phải migration/service integration suite. Python 3.12 JWT tests là implementation evidence; Compose JSON validation là static evidence, không phải Docker build/full-stack acceptance.

### Runtime readiness matrix

| Criterion | Status | Reason |
|---|---|---|
| Full-stack Compose model | IMPLEMENTED / STATIC PASS | AI service/migration/worker/DB profile có trong root Compose; mọi profile resolve config, worker dependencies/health checks và loopback-only ports được kiểm tra. Docker image build chưa chạy. |
| Service JWT provisioner | IMPLEMENTED / STATIC + UNIT PASS | RS256 keys/trust maps/env generation pass 28 tests; actual container UID mount/read test chưa chạy. |
| One-command bootstrap | IMPLEMENTED / STATIC PASS | Preflight, key/database configuration, serial image build, migrations, readiness, seed, smoke and cleanup flows có executable entrypoint; runtime execution NOT RUN. |
| E2E login/classroom/JWT negative smoke | IMPLEMENTED / NOT RUN | Script chỉ được chạy khi full stack healthy. |
| Document upload → indexing / Tutor citation | BLOCKED | Malware scanner chưa được provision; AI provider/model, embedding/reranker identity chưa được owner approve/cấu hình. |
| Grant revocation / Learning grading / Notification delivery / recovery | NOT RUN | Cần synthetic source/class/teacher fixtures, service-to-service runtime, recovery owner acceptance và worker persistence test. |
| Core segmented suite | IMPLEMENTED / NOT RUN | Runner chuẩn bị xong; phải chạy trên Testing PG16 với memory đủ. Hai lỗi order-only trước đây vẫn UNKNOWN; không bỏ tests hoặc suy rộng segmented PASS. |
| PostgreSQL 16 / worker restart / backup restore / load | NOT RUN | Chỉ chạy khi Testing host đủ tài nguyên; SLO/workload/time chưa được TL duyệt. |

Runtime verdict tiếp tục **NOT READY FOR MAIN MERGE**. Cập nhật này không approve TL-AC-01..09. Không tạo acceptance PASS từ Compose validation, unit tests hoặc health scripts chưa chạy.

## 14. Phase 5 — accepted Technical Lead decisions & current local implementation (2026-12-01)

### TL-AC-01..09 — quyết định được chấp thuận

| ID / trạng thái | Nội dung và phương án được chấp thuận | Lý do | Ảnh hưởng MVP | Chi phí | Acceptance criteria |
|---|---|---|---|---|---|
| TL-AC-01 — ACCEPTED A | 358 CCU synthetic workload: classroom/feed 35%, Document 20%, Practice/assignment 25%, Tutor 15%, Notification 5%. CCU không phải inference concurrency; profile phải khai báo virtual users, journey, think time, arrival, request/read/write distribution, dataset, inference concurrency và provider limits. Không phải production telemetry. | Bao phủ workflow theo vai trò/service và không loại AI khỏi integrated mix. | Định nghĩa integrated workload; chưa chứng minh đã đạt tải. | Load thời gian máy; inference có API budget riêng. | SYS-T05, S-AC21, S-AC22; giữ các journey và mix nguyên vẹn, báo riêng real inference concurrency/provider limits. |
| TL-AC-02 — ACCEPTED A | Gateway/BFF end-to-end SLO: CRUD p95 ≤500 ms; authentication p95 ≤200 ms; analytics p95 ≤2 s; AI request timeout 60 s; HTTP 5xx <1%. Đo riêng client/service/provider latency, timeout, 4xx/5xx/429 và failed business operations. Timeout 60 s không phải AI p95 SLO. | Làm rõ ranh giới đo, không bỏ request lỗi khỏi denominator. | Chuẩn nghiệm thu hiệu năng cho public workflow. | Chi phí đo/runtime; không phát sinh provider cost ngoài inference thật. | SYS-T05, S-AC21/S-AC22; report đủ latency/error breakdown và không loại failed requests. |
| TL-AC-03 — ACCEPTED A | Progressive ramp; 10 phút warmup, 30 phút steady state tại 358 CCU, controlled cooldown. Chạy smoke trước; dừng khi có mất dữ liệu, lỗi security, OOM hoặc saturation nghiêm trọng. | Smoke ngắn không đại diện sustained capacity. | Đòi hỏi runtime bền vững, không chỉ burst. | Thời gian máy theo load profile. | SYS-T05, S-AC21/S-AC22; có warmup, steady-state, cooldown, abort criteria và sample đầy đủ. |
| TL-AC-04 — ACCEPTED B | OpenRouter, exact model `openai/gpt-5.5`; không đổi model, không provider/model fallback. | Đúng provider/model được chọn; request fail nếu Flex không phục vụ. | Tutor/generation real-inference acceptance chỉ khi key/provider được cấu hình và cost safety được xác minh. | Bị giới hạn bởi TL-AC-06. | S-AC11/S-AC13/S-AC15; exact model/provider, structured-output capability, usage/cost trace, no fallback và real-inference evidence. |
| TL-AC-05 — ACCEPTED DECISION C | Giữ embedding/reranking hiện tại đến khi AI owner xác nhận exact model IDs/artifact checksums, tokenizer, dimensions, pooling, normalization, chunking, reranker và index identity. | Không làm lệch corpus hoặc citation behavior do thay retrieval artifacts. | Corpus/index migration và RAG acceptance chờ owner xác nhận. | Không phát sinh download/model-change cost lúc này; runtime verification còn cần máy/dữ liệu. | S-AC11/S-AC12; ghi runtime identities và compatibility; không thay đổi config khi chưa có owner acceptance. |
| TL-AC-06 — ACCEPTED B | Tổng API budget 80.000 VND, không tự nạp credits/top-up. Phân bổ gợi ý giữ nguyên: smoke 5k, Tutor 20k, generation/essay 15k, RAG eval 15k, inference concurrency 15k, reserve 10k. | Hard cap theo quyết định TL, tách khỏi chi phí Testing host. | Cho phép bounded real-provider checks khi account billing an toàn. | Tối đa 80.000 VND; không được vượt cap. | S-AC11/S-AC13/S-AC15; reservation trước concurrent request, retry/unknown accounting, provider-reported usage, budget exhaustion và no top-up. |
| TL-AC-07 — CONDITIONALLY ACCEPTED A | Document-owned recovery architecture được chấp nhận có điều kiện. Cần AI/Document owner acceptance, PostgreSQL 16 runtime, durability, fencing, authorization và security verification. | Giữ ownership ở Document, tránh pipeline recovery thứ hai. | Recovery activation vẫn gated; operator intervention nếu state chưa xác minh. | Engineering/test time; recovery không tạo paid AI charge trừ khi inference được gọi. | S-AC10/S-AC12/S-AC17/S-AC22; restart, lease/fencing, dedupe, checksum, exact index_ref, revocation/supersession và PG16 evidence. |
| TL-AC-08 — ACCEPTED B | AI được sinh SHORT_ESSAY drafts; teacher review/approval bắt buộc; AI không publish câu hỏi hoặc quyết định điểm chính thức; manual authoring/grading phải tiếp tục hoạt động. | Giữ teacher authority, chỉ mở draft assistance. | Mở rộng AI question generation; không đổi manual grading/release rules. | Engineering và API budget thuộc TL-AC-06. | S-AC13/Learning MVP; exact `SHORT_ESSAY` type, source validation, schema/rubric semantics, provenance, teacher authorization, no auto-publication, MCQ/TF và manual essay regressions. **Owner acceptance cho AI DTO/rubric semantics còn pending; capability chưa bật.** |
| TL-AC-09 — ACCEPTED A+C | Difficulty chỉ `biet`, `hieu`, `van_dung`; reject mọi giá trị ngoài enum, không alias/default mapping. | Giữ nghĩa nhất quán từ request tới draft. | Unsupported mapping bị từ chối trước durable enqueue; không đổi manual capabilities. | Chi phí thấp, chủ yếu migration/test/owner review. | S-AC13; API, AI prompt/result và persisted question version cùng giữ đúng accepted enum hoặc reject. |

Các trạng thái không đồng nghĩa: **TECHNICAL LEAD ACCEPTED** là quyết định về phạm vi/behavior; **OWNER ACCEPTANCE PENDING** là contract/domain chưa được service owner chấp thuận; **IMPLEMENTED** là source có behavior; **STATIC VERIFIED**/test evidence chỉ bao phủ phần đã chạy; **RUNTIME VERIFIED** cần runtime thật; **ACCEPTANCE PASS** chỉ dành cho criterion có evidence đạt. Không có runtime criterion nào được nâng lên PASS trong lượt local này.

### OpenRouter model/pricing và chi phí

OpenRouter catalog hiện xác nhận exact model `openai/gpt-5.5`, context 1,050,000 token (922,000 prompt/128,000 completion), hỗ trợ `structured_outputs`/`response_format`; endpoint được pin là `openai/flex` với giá $2.50/M prompt, $15/M completion, cache-read $0.25/M. Endpoint có giá khác (OpenAI/Azure standard $5/$30; OpenAI Fast $12.50/$75); request pin provider và `allow_fallbacks=false`, đồng thời gửi `max_price` $2.50/$15. App giới hạn prompt 16,384 token, completion 768 token, timeout 60 giây, concurrency toàn cục 1 và retry có reservation riêng. Giá/model/endpoint có thể thay đổi; readiness kiểm tra catalog khi chạy. Nguồn: [GPT-5.5 endpoint list](https://openrouter.ai/api/v1/models/openai/gpt-5.5/endpoints), [GPT-5.5 details/pricing](https://openrouter.ai/openai/gpt-5.5-20260423/api), [provider routing](https://learn.openrouter.ai/courses/control-routing/provider-selection).

Endpoint/model metadata không cung cấp quota RPM/TPM của upstream provider; OpenRouter ghi paid-model limits là provider-specific. Runtime Testing guard hiện giới hạn 1 request/phút (tối đa 17,152 reserved input+completion tokens/phút theo app ceilings), concurrency 1. Provider-specific quota của account chưa được xác minh, là runtime gate trước khi tăng tốc độ test. Nguồn: [OpenRouter billing/rate-limit notes](https://openrouter.ai/pricing).

Key validation đã trả HTTP 200, usage 0, `limit=null`/không có key-level spend cap và key không phải management key. OpenRouter yêu cầu management key để đọc credit balance; auto-recharge state cũng không được cung cấp cho key hiện tại. Vì vậy **không gửi paid inference**; không ghi nhận API spend, real inference và RAG quality acceptance là **NOT RUN/BLOCKED**. Local budget gate là guard ở Lumi AI runtime, không thay thế provider-side spend limit và không kiểm soát việc key bị dùng ngoài service. OpenRouter hiện ghi nhận minimum credit purchase $5 và minimum fee $0.80; thiếu credit sẽ không được xử lý bằng top-up theo yêu cầu. Cần xác minh account auto-recharge tắt trước smoke có tính phí. Khuyến nghị rotate key sau khi hoàn thành vì key đã được chia sẻ trong hội thoại; key không được ghi vào repo/report. Nguồn: [current-key endpoint](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key), [credits endpoint (management key required)](https://openrouter.ai/docs/api/api-reference/credits/get-credits), [billing terms](https://openrouter.ai/terms/).

Local durable spend ledger có hard cap **$2.50**, dùng cùng file path bind-mounted cho AI API, worker và provider smoke; reservations dùng SQLite transaction lock, tối đa 1 concurrent request và 1 request/phút, cost/token/reasoning accounting, 50/75/90% alerts, unknown usage giữ reservation + halt và cần operator reconciliation. RPM/concurrency/cap được lưu bền vững; đổi cấu hình sai khác thì fail closed. Không dùng thời gian chờ để tự release. `HTTP 429`, timeout, 5xx, transport/response parse hoặc thiếu cost bị giữ ở trạng thái unknown; không retry khi chi phí của attempt trước chưa biết. Chỉ known pre-execution 4xx có thể release reservation; mọi attempt vẫn tính vào RPM. OpenRouter `usage.cost` được ghi vào provenance cùng token/provider metadata (migration AI `0007`). Theo SBV reference-rate sell ceiling 26,969 VND/USD ngày 2026-12-01, cộng 10% FX margin, cap inference $2.50 tương đương khoảng **74,165 VND**; không bao gồm mua credits vì không được top-up. OpenRouter minimum credit purchase $5 tự nó vượt budget 80.000 VND trước platform fee (Standard fee 5.5%, tối thiểu $0.80). Nếu account thiếu prepaid credits thì không gọi API và không top-up. Balance/auto-recharge không thể xác minh bằng key hiện có. Nguồn: [OpenRouter pricing and credit fees](https://openrouter.ai/pricing), [billing terms](https://openrouter.ai/terms/), [SBV reference-rate report](https://en.vietnamplus.vn/reference-exchange-rate-up-3-vnd-on-december-1-post356321.vnp).

### Implementation trong lượt này

- OpenRouter transport dùng credential trong ignored `.testing/openrouter.key`, exact model/provider pin, structured JSON response và timeout; budget ledger dùng chung AI API/worker/smoke trên persistent Testing path. Overall cap $2.50; `safe-smoke` giữ 1 concurrent/1 RPM nhưng không reserve nếu thiếu quota/billing confirmation; `bounded-real` cấu hình local/provider quota rõ ràng. Không gọi provider inference.
- Migration AI `0007_openrouter_cost_accounting` thêm `provider_name`, `cost_usd`, reasoning token; provenance giữ cost/token từ usage response. Provider readiness kiểm tra đúng model, exact Flex endpoint, price ceiling, structured output và context/output support.
- Learning migration `0003_question_difficulty` thêm trường nullable vào immutable `QuestionVersion` cùng check constraint; AI result mang difficulty request vào Learning draft; manual question không đặt difficulty vẫn hợp lệ. Frontend editor/wire/API read giữ `SHORT_ESSAY` đúng tên, không dịch thành `SHORT_ANSWER`; reference-answer field không gửi cho essay và result mock không phát answer key.
- Difficulty schema/API/AI mapping nhận đúng enum đã duyệt. Learning frontend generation transport đã submit/poll durable job với idempotency và source refs; flow có local tests nhưng DTO/rubric owner acceptance và runtime cross-service chưa đạt.
- SHORT_ESSAY implementation theo TL-AC-08 đã đi qua structured RAG item, durable `QuizJob`/Learning AI job, Learning response validation, `QuestionVersion` rubric/difficulty persistence, frontend DTO/polling/idempotency và teacher review path. `AI_LEARNING_SHORT_ESSAY_ENABLED`, `LEARNING_AI_SHORT_ESSAY_GENERATION_ENABLED` và Web build flag đều mặc định false. Activation cần AI/Learning owners chấp thuận DTO/rubric semantics; chưa bật trong Testing profile. Không thêm score weight/reference-answer semantics.
- Backup/restore và load runners, safe/bounded AI profiles, E2E-01/JWT smoke đã có local implementation. Full cross-service E2E, 358-user/resource fixture producer, real AI, Notification/Recovery flows và backup/restore chưa chạy; script/mock không được tính là runtime evidence.

### Verification exact local candidate

| Kiểm tra | Kết quả thực chạy |
|---|---|
| Python 3.12 targeted: AI budget/jobs/worker/OpenAPI, Learning AI/assessment/OpenAPI, RAG SHORT_ESSAY, JWT provisioning, provider guard, E2E/load harness | **122 passed**; 16 pytest warnings cho marker `unit` chưa đăng ký |
| Frontend `npm run check` | **295 passed**, 0 failed |
| Ruff changed Python files | **PASS** — Ruff 0.17.6 |
| Alembic migration graph | **PASS** — AI `0007_openrouter_cost_accounting`; Learning `0003_question_difficulty`; PostgreSQL upgrade execution **NOT RUN** |
| Compose config | **PASS** — `docker compose -f compose.yaml -f compose.testing.yaml config --quiet`; daemon unavailable nên build/start/health **NOT RUN** |
| OpenRouter real inference | **NOT RUN** — billing auto-recharge/quota chưa xác minh; không phát sinh paid inference |
| PostgreSQL 16, worker restart/fencing, backup/restore, full cross-service E2E, load | **NOT RUN/BLOCKED** — local Docker daemon unavailable; không dùng PostgreSQL 18 thay acceptance |
| `git diff --check` | **PASS** |

Regression evidence trên Windows/Python 3.12 SQLite không thay PostgreSQL 16 integration. Không có inference fixture được tính là real model evidence. Runtime gates giữ nguyên: PG16, Docker Compose runtime, exact AI/Document owner contracts, account auto-topup safety, SHORT_ESSAY owner contract, recovery owner acceptance, Document malware scanner/source revocation, Notification delivery/atomicity, analytics mở rộng, backup/restore và load 358 CCU. Phase 5 verdict: **NOT READY FOR MAIN MERGE**.

Không thuê hoặc truy cập Testing server trong lượt này; rental/server cost phát sinh **0 VND**. Docker daemon local không khởi động được, vì vậy chỉ static Compose validation, không image build/full-stack runtime.

### Owner acceptance package — đã chuẩn bị, chưa được owners ký nhận

| Owner | Contract và implementation hiện có | Evidence local | Checklist cần owner xác nhận |
|---|---|---|---|
| AI | `services/rag/generation/tasks/quiz/items.py` có item type `short_essay` riêng: stem, teacher-editable rubric text, evidence; không có answer key, point weights hay automatic grading. `services/ai/app/modules/learning_jobs/router.py` và `worker.py` dùng Learning-owned durable job + QuizJob item rows; `AI_LEARNING_SHORT_ESSAY_ENABLED=false` mặc định. Embedding/reranker hiện giữ nguyên; OpenRouter/GPT-5.5/Flex pin và spend guard nằm ở `services/ai/app/runtime/openrouter_budget.py`/`rag_runtime.py`. | RAG generation test, AI queue/worker mapping test và budget/config tests là unit/contract evidence; real model/provider inference chưa chạy. | Chấp nhận exact DTO, rubric/reference guidance semantics, prompt/evidence behavior, failure/retry/durable identity, model/provider rate quota, embedding/tokenizer/dimension/pooling/normalization/chunking/reranker/index identity. Xác nhận auto-recharge tắt và prepaid balance đủ trước paid request. |
| Document | Ownership recovery, grant/source checks, exact `index_ref`, job-scoped file fetch, lease/fencing và version transition vẫn ở Document service (`services/document/src/document_service/`). | Source review/service tests trước đó; PG16, worker restart/revocation/supersession E2E và storage restore chưa chạy trong candidate hiện tại. Upload scanner chưa được provision. | Xác nhận recovery DTO/idempotency/reconciliation, revocation trong khi query, superseded-version guard, file authorization/checksum, scanner và restore integrity. |
| Learning | `QuestionGenerationInput` nhận `SHORT_ESSAY` nhưng `LEARNING_AI_SHORT_ESSAY_GENERATION_ENABLED=false` mặc định. Durable job, idempotent submit/poll, AI result validation, teacher review, immutable `QuestionVersion` difficulty/rubric persistence và manual grading giữ nguyên. Frontend live adapter tạo/poll job, replay unknown submit cùng idempotency key, và thêm gợi ý vào draft chờ teacher review. | Learning gate/Testing-mock worker/difficulty persistence tests; frontend TypeScript + live adapter tests. Không phải inference hoặc PostgreSQL evidence. | Xác nhận response DTO, rubric free-form, nguồn/citation requirements, retry/idempotency, teacher/PRIMARY approval, no auto-publish/grade và manual essay regression. Chỉ bật đồng bộ AI/ Learning/Web flags sau acceptance. |

### Final Testing host runbook (chưa chạy)

1. Tạo isolated Ubuntu 24.04 Testing host; clone checkout và xác minh exact SHA trước khi cài đặt. Kiểm tra host key, cgroup/host RAM, disk, Docker Engine/Compose v2 và PostgreSQL image `postgres:16`; không mở Production endpoint.
2. Trên checkout sạch, tạo Service JWT + Testing config. Smoke profile mặc định không cho paid inference vì quota chưa verified:

```sh
python3.12 tasks/testing/provision_service_jwt.py --output-dir .testing --container-owner
python3.12 -m tasks.testing.bootstrap_testing
```

`--ai-profile bounded-real` chỉ được tạo sau khi provider RPM/TPM thực tế đã xác minh và bật `--confirm-provider-quota-verified`. Nếu ledger đang tồn tại, bootstrap chỉ reconcile limit trong profile đã xác minh, không reset `spent_usd`; RESERVED/UNKNOWN giữ nguyên và chặn đổi profile.

3. Khi stack healthy, chạy targeted PostgreSQL suites tuần tự và lưu raw logs/JUnit, ví dụ:

```sh
(cd services/document && python3.12 -m pytest tests/integration/test_postgres_schema.py -q -W error -p no:cacheprovider)
(cd services/ai && python3.12 -m pytest tests/test_postgres.py tests/test_index_recovery.py tests/test_openrouter_budget.py -q -W error -p no:cacheprovider)
(cd services/learning && python3.12 -m pytest tests/test_d6_policy.py tests/test_ai_integration.py -q -W error -p no:cacheprovider)
python3.12 -m tasks.testing.run_core_segmented
```

4. E2E-01 identity/session smoke đã có executable assertions cho BFF login, classroom list, refresh rotation, logout/revocation replay và Document internal JWT rejection:

```sh
python3.12 tasks/testing/e2e_smoke.py --env-file .testing/testing.env
```

Role/classroom isolation cần fixture teacher/student và granted/non-granted class (`E2E_TEACHER_*`, `E2E_STUDENT_*`, `E2E_CLASSROOM_ID`, `E2E_OUTSIDE_CLASSROOM_ID`). E2E-02..09 hiện vẫn BLOCKED/NOT RUN cho tới khi có malware scanner, synthetic service fixtures, owner contract và disposable recovery/restore data.

5. Executable load harness dùng hai profile tách biệt. Nó yêu cầu một ignored `.testing/load-fixture.json` có 358 tài khoản synthetic khác nhau, đủ năm journey, SLO classification, think-time range, exact request body/path, expected status, cleanup và upload files. Chưa có fixture producer trong repo, nên test chưa thể chạy:

```sh
python3.12 tasks/testing/load_test.py --config .testing/load-fixture.json --profile system-capacity --users 358 --ramp-seconds <ramp-seconds>
python3.12 tasks/testing/load_test.py --config .testing/load-fixture.json --profile real-ai --users 358 --ramp-seconds <ramp-seconds>
```

System-capacity yêu cầu controlled AI dependency và được báo `ai_simulation=true`; real-AI yêu cầu provider quota, billing safety, max request/token ceilings và estimate dưới $2.50. AI service ledger tiếp tục là cap cứng cho từng provider call; không coi profile A là real inference.

6. Backup/restore command tạo custom-format dump mỗi PostgreSQL database, restore vào DB tạm riêng rồi so sánh data-only checksum; Document storage archive được restore vào temp directory trong container và so file SHA-256:

```sh
python3.12 tasks/testing/backup_restore.py --output-dir .testing/artifacts/backup-restore-<run-id>
```

Script bắt buộc PostgreSQL 16, Docker Testing stack và empty output directory; chưa chạy thực tế. Paid smoke chỉ sau khi verified quota + disabled auto-recharge:

```sh
python3.12 tasks/testing/openrouter_provider_smoke.py --confirm-auto-topup-disabled
```

Script vẫn dừng nếu Testing env thiếu provider quota verification. Cuối cùng thu artifacts/logs, xác minh nguồn dữ liệu đã backup, rồi mới `python3.12 -m tasks.testing.bootstrap_testing --cleanup`; chỉ thêm `--remove-volumes` sau khi xác nhận xóa synthetic Testing data.

### Readiness quyết định riêng

**READY FOR FINAL TESTING HOST: NO** — bootstrap và một số runner có thể chạy trên host, nhưng fixture producer/teacher-student dataset, E2E-02..09 execution coverage, service-level controlled AI profile và acceptance runtime evidence chưa đủ cho final host campaign. Có thể provision host cho PostgreSQL targeted work nếu muốn, nhưng chưa coi đó là final acceptance session.

**READY FOR MAIN MERGE: NO** — PostgreSQL 16, full system E2E, real inference, recovery/notification delivery, backup/restore, load 358 CCU và owner acceptance còn mở. Unit, mock, static Compose và migration-head checks không được nâng thành runtime PASS.

## 15. Phase 5 final acceptance preparation closeout (2026-12-02)

### OpenRouter ledger và paid-inference guard

Giữ nguyên OpenRouter `openai/gpt-5.5`, route `openai/flex`, hard cap trong Lumi **$2.50** và overall TL cap **80.000 VND**. OpenRouter catalog khi kiểm tra lượt này xác nhận Flex ở **$2.50/M input, $15/M output, $0.25/M cache-read**; standard OpenAI/Azure là $5/$30 và Fast là $12.50/$75. Structured output được hỗ trợ. AI request vẫn pin provider, tắt fallback và gửi max-price. Nguồn chính thức: [OpenRouter GPT-5.5 endpoints](https://openrouter.ai/api/v1/models/openai/gpt-5.5/endpoints), [GPT-5.5 pricing](https://openrouter.ai/openai/gpt-5.5-20260423?view=api).

Ledger chia `safe-smoke` (1 concurrent/1 RPM nhưng chưa đủ điều kiện gửi request) với `bounded-real` (giới hạn app và provider RPM/TPM khai báo tường minh). Mọi reservation đều bị chặn trừ khi quota provider và billing safety cùng xác nhận; fixture real-AI cũng cần bounded estimate. Không tăng giới hạn, top-up hoặc gọi inference trong lượt này. UNKNOWN usage giữ tiền dự phòng và chặn các request tiếp theo; operator command mới chỉ mở hold sau khi đối chiếu provider activity, nhập actual usage hoặc xác nhận no-charge và lưu audit reference. 429/5xx/timeout không được tự retry khi không rõ charge. Mỗi lần submit lặp có reservation riêng để accounting từng provider attempt; ledger không giả vờ rằng provider request đã được dedupe.

Regression tests hiện bao gồm reservation đồng thời/cap, RPM/concurrency, restart/migration, retry sau known pre-execution rejection, duplicate-attempt accounting, unknown usage hold, provider/billing guards, unknown reservation reconciliation, 429 giữ hold và transaction/database failure. Database failure được bọc thành lỗi budget và inference fail closed. Đây là SQLite unit evidence; shared-volume durability và multi-process PostgreSQL/runtime chưa được chứng minh.

### SHORT_ESSAY và E2E

SHORT_ESSAY generation hiện có RAG item/structured output, durable AI job mapping, Learning validation và immutable question version persistence, frontend submit/poll/idempotency, draft/teacher review, không phát answer key/official grade. AI, Learning và Web gates vẫn mặc định tắt; TL-AC-08 được giữ nguyên, nhưng AI/Learning owner acceptance về DTO/rubric semantics vẫn mở. Manual authoring/grading không bị thay đổi. Đây là implementation + targeted unit/contract evidence, chưa phải runtime integration.

`tasks/testing/e2e_smoke.py` thực thi login, classroom list, refresh rotation, unknown-class denial, logout/revocation replay và Document internal JWT rejection; nó chỉ cho phép Testing loopback và lưu JSON evidence có candidate SHA vào `.testing/artifacts`. HTTP fake-server test là harness test, không phải cross-service E2E. E2E-01 role isolation cần teacher/student và lớp trong/ngoài thực tế. E2E-02..09 (Document V1/V2, Tutor/citation, revocation/isolation, Learning approval, assessment/D6/grading, Notification delivery, recovery/fencing/fault, restore) vẫn BLOCKED/NOT RUN vì scanner, service fixtures, nguồn index, owner acceptance và Testing runtime chưa sẵn sàng. Không có full-stack E2E PASS.

### Load harness và Testing host

`tasks/testing/load_test.py` thực thi loopback-only journeys với mix đã duyệt: 35/20/25/15/5, progressive ramp, warmup 10 phút, steady 30 phút, cooldown, think-time, login/refresh/logout với cookie jar riêng từng virtual user, request timeout, upload fixture, read/write accounting, failed request/business-flow metrics, p50/p95/p99, resource samples và abort thresholds. `system-capacity` yêu cầu controlled AI dependency; `real-ai` có budget estimate/quota/billing gates. Harness và offline accounting tests đã có, nhưng fixture producer/provisioner cho 358 user, resource journeys và cleanup chưa hoàn tất; không chạy 358 CCU local. Load acceptance NOT RUN.

Docker daemon được kiểm tra một lần nhưng không kết nối được named pipe Docker Desktop Linux engine. Máy có client/Compose, không có daemon. Windows chỉ thấy PostgreSQL 18 client và service `postgresql-x64-18` đang dừng; không có PostgreSQL 16. Vì vậy không thử thay bằng PG18: Learning migration `0003`, AI `0007`, budget PostgreSQL, Core regressions, recovery/fencing, Docker build/runtime, full service E2E và backup/restore đều NOT RUN/BLOCKED. Không thuê server/SSH hoặc gọi paid inference; chi phí môi trường và API trong lượt này **0 VND**.

### Owner acceptance package

| Owner | Quyết định và implementation hiện tại | Evidence / giới hạn | Acceptance cần ký |
|---|---|---|---|
| AI | Xác nhận exact embedding/reranker/model artifacts, corpus compatibility, OpenRouter Flex contract, SHORT_ESSAY structured result, recovery execution. | `services/rag/generation/`, `services/ai/app/runtime/`, `services/ai/app/modules/learning_jobs/`; targeted tests và default-off gates; không có real inference/PG16. | Artifact identity/checksum/tokenizer/dimension/pooling/normalization/chunk/reranker/index compatibility; DTO/rubric/failure semantics; provider quotas/billing; recovery restart/fencing/source validation. |
| Document | Chấp nhận recovery orchestration, lease/fencing, job-scoped file authorization, checksum/version/index reconciliation, revocation/supersede behavior. | `services/document/src/document_service/`; source/local tests; scanner chưa provision, PG16/restart/source-revocation tests chưa chạy. | Exact DTO/idempotency, no stale activation/publication, class/grant revalidation, checksum, original-file rebuild, worker restart/fencing, scanner and storage restore. |
| Learning | Chấp nhận SHORT_ESSAY draft/rubric/reference semantics, difficulty persistence, teacher review/approval, manual grading compatibility. | `services/learning/src/learning_service/`, frontend live adapter; targeted tests; gates off, no PostgreSQL/full-stack run. | Exact DTO/schema, rubric meaning, provenance/source refs, authorized teacher flow, no auto-publish/official grade, immutable version/difficulty, manual essay/grading regression. |

### Final host run sequence

Trên host Testing Ubuntu 24.04 với Python 3.12, Docker/Compose và PostgreSQL image 16: xác minh host/resources và exact Git SHA; tạo ignored secrets/Service JWT keys bằng `python3.12 tasks/testing/provision_service_jwt.py --output-dir .testing --container-owner`; chạy `python3.12 -m tasks.testing.bootstrap_testing`; xác minh Compose health/migrations; chạy lần lượt Core segmented tests, Learning migration/PG tests, AI migration/budget/PG tests, Document recovery/PG tests; chạy `python3.12 tasks.testing.e2e_smoke.py --env-file .testing/testing.env`; chỉ chạy provider smoke nếu account auto-recharge và quota được xác minh; chạy `python3.12 tasks/testing/backup_restore.py --output-dir .testing/artifacts/backup-restore-<run-id>`; sau khi fixture producer/resources được bổ sung, chạy `python3.12 tasks/testing/load_test.py --config .testing/load-fixture.json --profile system-capacity --users 358 --ramp-seconds <N>` và tách riêng profile real-AI. Cuối cùng sync logs/artifacts, kiểm tra exit codes, rồi cleanup Testing volumes sau khi xác nhận dữ liệu đã lưu. Các lệnh E2E/load hiện không chứng minh scenario còn thiếu nếu fixture chưa có.

Minimum 8 vCPU / 16 GiB RAM / 100 GiB SSD vẫn là estimate cho các suite chạy tuần tự; khuyến nghị 10+ vCPU / 24+ GiB / 150 GiB SSD để build và giữ artifacts. GPU không bắt buộc cho GPT-5.5 qua OpenRouter và chưa xác định là gate của current RAG host workload; local embedding/reranker cần đối chiếu model artifacts và benchmark trước khi yêu cầu GPU. Runtime và thời lượng chưa đo trên host hiện tại.

### Evidence và verdict

| Kiểm tra trên local candidate | Kết quả |
|---|---|
| Python 3.12 targeted: AI budget/jobs/worker/OpenAPI, Learning AI/assessment/OpenAPI, RAG SHORT_ESSAY, JWT provisioning, provider guard, E2E/load harness | **122 passed**; 16 warning về pytest marker `unit` chưa đăng ký |
| Ruff trên toàn bộ Python files đã đổi | **PASS** — Ruff 0.17.6 |
| Frontend `npm run check` | **295 passed**, 0 failed |
| Compose CLI config | **PASS** — `docker compose -f compose.yaml -f compose.testing.yaml config --quiet`; daemon unavailable, image build/start NOT RUN |
| Alembic graph | **PASS** — AI `0007_openrouter_cost_accounting` và Learning `0003_question_difficulty` là heads; không chạy migration lên PostgreSQL |
| Testing scripts | `backup_restore.py`, `load_test.py`, `e2e_smoke.py --help` PASS; syntax/import path exercised by targeted tests; no runtime stack |
| `git diff --check` | **PASS** |
| PostgreSQL 16/Core full regression | NOT RUN; không dùng PostgreSQL 18 thay thế |
| Full-stack E2E / real inference / backup-restore / 358 CCU | NOT RUN/BLOCKED |
| Paid AI spend / Testing host rental | 0 VND |

Local test results trên Python 3.12.16. Implementation candidate `26694dc16476a8ccfc8418663f86a4a2a0eddf39` đã được push lên `origin/integration/team-consolidation`; documentation SHA recording là commit hậu duệ riêng. Các runtime/owner gates nêu trên vẫn PARTIAL/BLOCKED/NOT RUN.

**READY FOR FINAL TESTING HOST: NO** — scripts/setup có thể tái sử dụng nhưng load fixture producer, synthetic cross-service resources/scenarios, malware scanner, owner acceptance và provider billing/quota confirmation còn thiếu.

## 16. Phase 5 final offline blocker closeout — 2026-12-02

Phần này là trạng thái hiện hành sau mục 15; các dòng readiness ở các checkpoint trước được giữ làm lịch sử.

### Implementation hoàn thành offline

- `tasks/testing/fixture_producer.py` dùng Core seed manifest và public Gateway/BFF để provision tài khoản synthetic 1 Admin + 72 Lecturer + 285 Student, lớp/membership, feed, Document V1/V2 + grant, Question/Assessment/Assignment/Practice/Attempt và Tutor conversations cho đúng user journey. Identity assignment, UUID5 idempotency, namespace và manifest deterministic; thông tin đăng nhập nằm trong `.testing/` bị ignore; reset được thực hiện bằng xóa riêng volume của project `lumi-testing`. Lệnh sau khi Testing stack healthy: `python3.12 -m tasks.testing.fixture_producer --users 358`; `--validate-only` kiểm manifest không gọi service.
- `services/document/src/document_service/clamav_scanner.py` tích hợp ClamD qua mạng nội bộ, giới hạn stream/file và timeout, kiểm tra scanner/signature readiness, fail closed khi unavailable/invalid/timeout và từ chối EICAR. `tasks/testing/clamav_smoke.py` cùng `document_service.clamav_smoke` kiểm clean PDF + standard EICAR trên container thật. Scanner port không publish ra host; volume signature riêng, giới hạn 2 CPU/4 GiB và stream cap theo Document policy. Unit/API regression bao phủ unavailable, timeout, malformed response, malware và không ghi Document/version/job/storage khi bị từ chối. Chưa có ClamAV runtime nên không tuyên bố scanner runtime PASS.
- `tasks/testing/e2e_smoke.py` tiêu thụ Core/system manifests và ghi JSON evidence gắn candidate SHA. Có live assertions cho login/session/refresh/logout/classroom, Document version lifecycle/active RAG state, grant revocation/class isolation, SHORT_ESSAY default-off, attempt submission/publication, practice feedback, D6 và Notification count. Missing prerequisites được báo BLOCKED/NOT_RUN; real Tutor chỉ chạy một request khi có cờ opt-in cùng quota/billing flags, do đó smoke/mock không được tính là real inference. E2E-08 recovery/fencing cần owner acceptance + PostgreSQL 16 fault runtime; E2E-09 có runner độc lập `tasks/testing/backup_restore.py`.
- `tasks/testing/load_test.py` lấy 358 user identities/resources từ manifest, giữ mix TL-AC-01, journeys qua Gateway/BFF, session isolation, think time, read/write accounting, request/business errors, latency/resource metrics, abort gates và evidence export. System-capacity yêu cầu controlled AI runtime health; real-AI profile riêng yêu cầu giới hạn token/RPM/quota/billing. Không chạy 358 VU local.
- `tasks/testing/final_testing_campaign.py` điều phối Compose bootstrap/fixtures, cài test dependencies trong venv Testing, xác thực từng PostgreSQL URL chỉ trỏ loopback + database `lumi_test_*`, xác minh server version 16 trước PG tests, chạy tuần tự Core segmented/Document/AI PostgreSQL/Notification/Learning, E2E, backup/restore và load; timeout mỗi stage, evidence không chứa output/credentials, resume theo candidate SHA. `--skip-load` bỏ riêng profile 358 VU. Database credentials đặt trong ignored `.testing/acceptance.env` mode 0600; lệnh chuẩn: `sudo python3.12 -m tasks.testing.final_testing_campaign --resume`.

### Offline implementation blockers và verdict

**OFFLINE IMPLEMENTATION READY: NO.** Còn hai implementation gap cụ thể, tách khỏi runtime/owner gates:

1. `tasks/testing/fixture_producer.py` hiện đặt `controlled_ai_ready=false`; `services/ai/app/runtime/rag_runtime.py` chỉ khởi tạo OpenRouter hoặc local Llama provider. Chưa có Testing-only controlled mock provider cùng indexed synthetic corpus để chạy thành công Tutor journey trong system-capacity profile mà không dùng paid inference. Vì vậy runner chặn ở `tasks/testing/load_test.py` thay vì đưa kết quả mock hoặc lỗi 503 thành capacity PASS.
2. `tasks/testing/e2e_smoke.py` ghi E2E-08 là BLOCKED; hiện chưa có fault-injection runner tự động nào thực hiện worker restart, lease expiry/fencing, stale-worker publish rejection, recovery dedup/checksum/source authorization và dependency isolation theo thứ tự. Các service tests riêng không thay thế được scenario orchestration.

Các gap trên phải được triển khai dưới Testing-only feature/config gate và regression tests trước khi trạng thái offline được nâng lên YES. Không mở rộng public lifecycle hoặc tự activate recovery contract. Fixture/scanner/basic E2E/load/bootstrap code trên đã được bổ sung nhưng không xóa hai gap này.

**READY FOR FINAL TESTING HOST: NO** — ngoài hai implementation blocker, cần PostgreSQL 16 Testing URLs/privileges, Docker runtime, owner acceptance cho recovery và SHORT_ESSAY, OpenRouter billing/quota verification, rồi chạy campaign trên host. Đây là gates riêng; không thay bằng PostgreSQL 18, unit tests hay mock inference.

**READY FOR MAIN MERGE: NO** — chưa có PostgreSQL 16/full-stack E2E, real inference/citation, recovery fault proof, restore, Notification redelivery/dedup fault test hoặc 358 CCU evidence.

### Testing host, thời lượng và cost prerequisites

Measured: lần chạy offline hiện tại không thuê/SSH Testing server và không gọi AI API; chi phí phát sinh **0 VND**. Trên local Windows, Docker CLI tồn tại nhưng daemon không khả dụng; chỉ PostgreSQL 18 client/service tắt, nên PostgreSQL 16, Docker build/runtime và host memory/GPU chưa đo. RAG project suite chạy với Python 3.12 venv: 333 passed, 3 failed vì venv thiếu package `tokenizers`, 1 skipped; đây là dependency setup failure của lần chạy này, không phải bằng chứng PASS. Không thay dependency hoặc rerun full suite ngoài phạm vi thay đổi.

Estimate theo Docker/ClamAV yêu cầu (chưa đo trên Testing host): tối thiểu 8 vCPU, 16 GiB RAM, 100 GiB SSD trống; khuyến nghị 10+ vCPU, 24 GiB RAM, 150+ GiB SSD. GPU không bắt buộc cho OpenRouter GPT-5.5; không gộp VRAM hoặc tự thêm local model. ClamAV container được giới hạn 4 GiB RAM/2 CPU. Ước tính 45–75 phút setup/build, 90–150 phút tuần tự hóa PG/E2E/restore, tối thiểu 40 phút load profile cộng cooldown; nên đặt khoảng 3–4 giờ host trước khi có kết quả đo thực. Có thể skip load để tách một lượt runtime acceptance ngắn hơn; không được giảm mix/SLO.

OpenRouter giữ nguyên exact `openai/gpt-5.5`/`openai/flex`, không fallback, local cap $2.50 và TL cap 80.000 VND. Chưa gửi inference có phí. Trước khi opt-in, TL cần xác nhận trong dashboard: **available prepaid balance; key-level spending limit; auto-recharge OFF; GPT-5.5 Flex access; provider RPM/TPM quota**. Nếu dashboard không có key-level cap, yêu cầu là giới hạn account/quota thay thế và người chịu trách nhiệm giám sát; local ledger không giới hạn việc key bị dùng ngoài service.

### Acceptance requests cần owner trả lời

| Owner | Nội dung gửi để quyết định ACCEPT/REJECT | Source và bằng chứng | Runtime gate còn lại |
|---|---|---|---|
| AI | Chấp nhận embedding/reranker artifacts + corpus identity; GPT-5.5 Flex DTO/quota; SHORT_ESSAY output/schema; recovery request/result semantics và no fallback. | `services/rag/`, `services/ai/app/runtime/`, `services/ai/app/modules/learning_jobs/`; RAG/AI contract tests, AI gates mặc định tắt. | Artifact checksum/index compatibility, real inference/citation, PG16 job persistence và recovery worker restart. |
| Document | Chấp nhận Document-owned recovery orchestration, job-scoped source authorization, checksum, lease/fencing, version/grant revalidation và stale-worker fencing. | `services/document/src/document_service/`; recovery/unit/API tests và ClamAV adapter tests. | PostgreSQL 16, fault injection, restart, source revocation và storage restore. |
| Learning | Chấp nhận SHORT_ESSAY draft DTO/rubric/provenance, teacher approval, no auto-publish/official grade, accepted difficulty, manual authoring/grading compatibility. | `services/learning/src/learning_service/`, `apps/web/`; feature gates mặc định OFF, targeted tests. | Owner-enabled isolated integration, migration và teacher/student end-to-end. |

### Verification của candidate hiện tại

Targeted Python 3.12 verification: **126 passed, 2 skipped** (Core PostgreSQL fixture test thiếu PostgreSQL; POSIX mode-bit test không áp dụng Windows). Ruff trên Python files đã đổi: PASS. Docker Compose config: PASS; Docker build/runtime chưa chạy. OpenAPI regression nằm trong targeted set: PASS. Alembic static heads: AI `0007_openrouter_cost_accounting`, Learning `0003_question_difficulty`; migration execution NOT RUN. `git diff --check`: PASS. RAG marker được đăng ký ở `services/rag/pytest.ini`; lần verify bằng config này không báo UnknownMarkWarning, nhưng full suite có 3 dependency failures `tokenizers` và 1 skip như đã nêu, nên RAG full-suite status là PARTIAL, không PASS.

`docs/problem/` và `stitch-rag-consistency.zip` không bị sửa. Implementation checkpoint `303f1eb38db104ce9b5ec54cd7075aca5a4e1bb8` đã được commit và push lên `integration/team-consolidation`; HEAD sau phần documentation closeout là descendant của checkpoint này và được xác nhận trong kết quả chat.

## 17. Phase 5 final three-blocker closeout — 2026-12-02

Mục này là trạng thái hiện hành; readiness ở Section 16 là checkpoint trước ba fix.

### P5-F01 — Controlled AI/RAG Testing

`services/ai/app/runtime/testing_generator.py` thêm deterministic, extractive `qa.quick` generator. `RagRuntime.pipeline()` chỉ chọn adapter này khi `AI_TESTING_CONTROLLED_GENERATOR_ENABLED=true`, `LUMI_ENVIRONMENT=testing`, `AI_ENVIRONMENT=testing`, `LLAMA_MODE=disabled` và không có external LLM config. Tất cả điều kiện mặc định an toàn; config Production/Service từ chối mọi Testing control. Không có fallback giữa provider. Fault/timeout giả lập và latency tối đa 2 giây được điều khiển trong Testing settings.

Adapter tạo answer từ sentence/text và evidence ID được pipeline cung cấp; schema/citation validation, citation mapping và source revalidation chạy qua pipeline/Tutor bình thường. Retrieval không bị mock: Document ingestion, index build, corpus identity check, authorization và D6 tiếp tục đi qua service owners hiện tại. `fixture_producer` chỉ đặt `controlled_ai_ready=true` sau khi kiểm tra Testing provider đang chạy, exact immutable V2 đã active, rồi thực hiện một Tutor request qua Gateway/BFF và xác nhận citation trỏ đúng V2 sau source revalidation. Nếu thiếu model artifact/index/grant/provider, readiness giữ false và load harness từ chối bắt đầu.

`load_test.py` xác minh adapter thật bên trong AI container trước system-capacity; profile này chỉ chấp nhận `controlled`. Real-AI profile tách riêng, một synthetic Tutor request, kiểm tra OpenRouter/Flex/GPT-5.5 cùng provider quota/billing và ước lượng worst-case 32 inference calls dưới local cap $2.50; load harness không ghép profile này vào 358 CCU. Không thực hiện inference có phí trong lượt này.

### P5-F02 — E2E-08 recovery fault injection

`tasks/testing/fault_injection.py` điều phối sáu scenario trên synthetic version qua public Tutor/Document APIs và Docker Compose project `lumi-testing`: worker restart, lease expiry/reclaim, stale-worker fencing, duplicate recovery, revoke và supersede/source revalidation. Nó chỉ đọc bảng AI-owned recovery/index state trong read-only transaction; business state được tạo qua API. Fault được tiêm bằng cách làm hỏng checksum manifest của exact synthetic corpus, với backup file có mode hạn chế và khôi phục ở cleanup/restart sau gián đoạn. Không có test-control HTTP endpoint hoặc DB mutation. Recovery delay chỉ cho phép `LUMI_ENVIRONMENT=testing` + `AI_ENVIRONMENT=testing`.

Trước runtime faults, runner chạy AI recovery contracts và Document recovery/ingestion worker contracts. Runtime scenarios chỉ chạy khi `.testing/acceptance.env` có cả `AI_OWNER_RECOVERY_ACCEPTED=true` và `DOCUMENT_OWNER_RECOVERY_ACCEPTED=true`; nếu thiếu, từng scenario ghi BLOCKED, không tác động worker/index. `final_testing_campaign.py` gọi runner sau load; mọi PASS checkpoint gắn SHA, environment fingerprint đã loại credentials và fingerprint synthetic fixtures. Thay đổi commit, env hoặc fixture làm mất hiệu lực checkpoint.

### P5-F03 — RAG verification dependencies

Nguyên nhân được xác minh tại ba test ID:

- `test_reranker_retries_raw_query_on_pair_budget_and_cross_encoder_accepts_8192`
- `test_neighbor_context_fast_bounds_matches_exact_local_tokenizer`
- `test_p1_retrieval_search_packing_and_claim_verification_regressions`

`services/rag/requirements-test.txt` thiếu `tokenizers`, dù ba test trên import package và `requirements-rag-models.lock.txt` đã pin `tokenizers==0.22.2`. Manifest test cũng chưa tự khai báo `onnxruntime`, vốn chỉ có trong phase-0 lock và bị môi trường cũ cung cấp gián tiếp. Đã thêm pins khớp existing manifests: `tokenizers==0.22.2`, `onnxruntime==1.32.0`. Không sửa assertion hay RAG behavior. README RAG ghi lệnh cài test dependencies.

### Lệnh dùng trên Testing host

```sh
sudo python3.12 -m tasks.testing.final_testing_campaign --resume --ramp-seconds 600
sudo python3.12 -m tasks.testing.bootstrap_testing --controlled-ai
python3.12 -m tasks.testing.fixture_producer --ai-profile controlled --users 358
python3.12 tasks/testing/load_test.py --config .testing/load-fixture.json --profile system-capacity --users 358 --ramp-seconds 600
python3.12 tasks/testing/fault_injection.py --gateway-origin http://127.0.0.1:8080
```

Real inference chuẩn bị fixture riêng, không dùng system-capacity profile:

```sh
python3.12 -m tasks.testing.fixture_producer --ai-profile real-ai --users 1
python3.12 tasks/testing/load_test.py --config .testing/load-fixture-real-ai.json --profile real-ai --users 1 --ramp-seconds 1
```

Lệnh cuối chỉ được gọi sau khi account xác nhận prepaid balance, key/account spending limit, auto-recharge OFF, GPT-5.5 Flex access và RPM/TPM quota. `load_test` còn kiểm budget estimate, 32-request conservative ceiling, shared ledger, exact model/provider và source identity trước request. Không chạy lệnh real-AI ở lượt closeout này.

### Verification

| Kiểm tra | Bằng chứng thực chạy | Trạng thái |
|---|---|---|
| Ba P5-F03 failed IDs sau khi cài exact `tokenizers==0.22.2` | 3 passed | PASS |
| Full RAG suite, `services/rag/pytest.ini` | 337 passed; 0 skipped; một existing PyMuPDF `fitz` FutureWarning; không có marker warning | PASS |
| AI controlled generator + recovery regressions | 20 passed | PASS |
| Fixture/load/E2E/bootstrap/fault/campaign/JWT tests | 57 passed | PASS |
| Document recovery/ingestion/ClamAV/API/OpenAPI targeted tests | 86 passed | PASS |
| Core fixture manifest/seed tests | 1 passed, 2 skipped (PostgreSQL fixture unavailable; POSIX mode assertion trên Windows) | PARTIAL |
| Ruff changed Python files; Python syntax validation | PASS | PASS |
| Compose Testing + real-AI override config | PASS (static config only) | PASS |
| `git diff --check` | PASS | PASS |
| PostgreSQL 16, Docker runtime, ClamAV runtime, indexed-model E2E, six recovery faults, backup/restore, 358 CCU, real inference | Chưa chạy trên isolated Testing host | NOT RUN |

Không dùng PostgreSQL 18 làm evidence PG16. Static Compose không chứng minh image build/health. Controlled retrieval cần chính xác BGE embedding/tokenizer và optional reranker hiện hành trong `.testing/models`; không đổi model identity, dimension, pooling, normalization, chunking hay corpus compatibility. Nếu assets chưa được provision, fixture báo BLOCKED và không tuyên bố capacity PASS.

### Testing host và gates bên ngoài

Local chưa có Testing runtime evidence trong lượt này; không thuê/SSH server, không gọi paid AI; chi phí lượt này **0 VND**. Ước tính tối thiểu 8 vCPU, 16 GiB RAM, 100 GiB SSD trống; khuyến nghị 10+ vCPU, 24+ GiB RAM và 150–200 GiB SSD để chứa images, isolated PostgreSQL, RAG models/index và artifacts. ClamAV container bị giới hạn 2 CPU/4 GiB RAM, cần disk cho signature database. GPU không bắt buộc cho cấu hình ONNX CPU hiện tại; chưa có benchmark tài nguyên thực tế.

Ước tính 45–75 phút setup/build, 90–150 phút cho PostgreSQL/service suites, RAG/index + E2E/recovery/backup khoảng 60–150 phút và accepted 10 phút warmup + 30 phút steady load + cooldown/ramp. Tổng dự trù **4–6 giờ**, estimate chứ không phải đo.

External prerequisites: PostgreSQL 16 isolated URLs/privileges; Docker Engine/Compose trên Ubuntu 24.04; ClamAV signatures ready; exact AI embedding/reranker assets + corpus identity; AI và Document owner recovery acceptance qua hai cờ runner; OpenRouter billing/quota cho real-AI. Owner acceptance là runtime gate, không còn là offline source-code blocker. AI/Learning SHORT_ESSAY/difficulty và TL-AC-01..09 giữ nguyên trạng thái đã duyệt/pending hiện tại.

**OFFLINE IMPLEMENTATION READY: YES.** Ba blocker đã có implementation và offline regression coverage. **READY FOR NON-PAID TESTING CAMPAIGN: NO** cho tới khi provision Testing host, PostgreSQL 16, ClamAV/RAG artifacts và owner recovery acceptance; campaign sẽ đánh dấu gated scenario BLOCKED thay vì giả PASS. **READY FOR FULL REAL-AI ACCEPTANCE: NO** cho tới khi xác minh billing/quota và chạy real inference riêng. **READY FOR MAIN MERGE: NO** vì runtime/PostgreSQL/E2E/recovery/load acceptance chưa có evidence.

`docs/problem/` và `stitch-rag-consistency.zip` không thay đổi. Git SHA/remote và working tree được xác nhận trong closeout chat sau khi push.

## 18. P5-F01/F02/F03 final three-blocker closeout — 2026-12-02

Section 18 là trạng thái hiện hành; Section 16–17 ghi các checkpoint trước.

### P5-F01 — Controlled AI/RAG Testing

`services/ai/app/runtime/testing_generator.py` cung cấp deterministic, extractive `qa.quick` và exact-quote `judge.entailment`. Adapter chỉ được chọn bằng `AI_TESTING_CONTROLLED_GENERATOR_ENABLED=true` và đồng thời `LUMI_ENVIRONMENT=testing`, `AI_ENVIRONMENT=testing`; cấu hình tắt external LLM/LLAMA trước khi khởi động, không cần OpenRouter key và không có fallback. Error/timeout có mode Testing-only; latency giới hạn 0–2 giây. Production/Service Settings từ chối bật Test controls.

Adapter thay phần generation; Tutor/BFF, login/session, Core classroom authorization, Document grants, Learning D6 policy, actual AI active-corpus loading/retrieval, corpus compatibility, schema/citation mapping, conversation persistence và source revalidation giữ luồng service hiện hành. Provider chỉ dùng evidence thật đã được retrieve, lấy quote và citation ID trực tiếp từ prompt/schema rồi để pipeline kiểm tra. Đây là controlled generation cho capacity test, không phải LLM quality evidence. Retrieval không được mô phỏng.

`fixture_producer` chỉ đặt `controlled_ai_ready=true` sau khi xác minh provider đang chạy keyless, version immutable chính xác đã active/indexed, và một Tutor request được authorize qua Gateway/BFF trả citation cho đúng version sau source revalidation. Index/model/grant/query không đạt thì readiness false. `load_test.py` re-check adapter thật trong AI container ngay trước khi khởi động system-capacity. Profile OpenRouter tách riêng, chỉ một Tutor request, exact GPT-5.5 Flex, verified billing/quota, source V2 readiness và worst-case 32 internal inference reservations ($1.67936 ước tính với trần 16,384 input/768 output), vẫn dưới shared $2.50 ledger cap. Không gọi inference ở lượt này.

Controlled profile không cần API key: Testing safe-smoke provision mặc định `LLAMA_MODE=disabled`, không mount OpenRouter secret; `bootstrap_testing --controlled-ai` chỉ bật provider trong tiến trình Compose Testing hiện hành và vô hiệu hóa external LLM config. Real-AI profile giữ riêng Compose secret mount và `Settings` kiểm tra pin/quota/billing.

### P5-F02 — E2E-08 recovery fault injection

`tasks/testing/fault_injection.py` tích hợp với campaign và có sáu scenario có assertion/timeout/structured evidence: worker restart; lease expiry/reclaim; stale-run fencing; duplicate request dedup; source revoke; source supersede. Trigger qua authenticated public Tutor request, authorization/source changes qua Document public API, worker control chỉ với Compose project `lumi-testing`. Recovery/index rows được đọc bằng transaction read-only trên AI-owned DB; không có business DB writes từ runner. Corpus fault chỉ làm hỏng manifest của đúng synthetic index version, lưu backup dưới ignored `.testing/artifacts` trước khi tiêm, restore trong `finally` hoặc ở lần chạy kế tiếp sau worker/process restart. Không có public test-control endpoint.

Runner chạy AI/Document recovery contract tests trước runtime cases. Runtime faults chỉ thực thi sau khi `.testing/acceptance.env` khai báo `AI_OWNER_RECOVERY_ACCEPTED=true` và `DOCUMENT_OWNER_RECOVERY_ACCEPTED=true`; nếu owner chưa chấp thuận, sáu scenario được ghi BLOCKED, không tiêm lỗi. `final_testing_campaign` bind checkpoint vào clean commit SHA, sanitized environment fingerprint, ramp/load lựa chọn và hash synthetic fixtures; sau source/lifecycle/config thay đổi, PASS cũ không được tái sử dụng.

### P5-F03 — RAG verification dependency

Root cause nằm ở test dependency scope: `services/rag/requirements-test.txt` thiếu `tokenizers`, dù các test trực tiếp import tokenizer. Ba failed IDs ở checkpoint trước:

- `test_reranker_retries_raw_query_on_pair_budget_and_cross_encoder_accepts_8192`
- `test_neighbor_context_fast_bounds_matches_exact_local_tokenizer`
- `test_p1_retrieval_search_packing_and_claim_verification_regressions`

`onnxruntime` cũng bị lấy gián tiếp từ phase-0 environment dù chính test file khởi tạo `OnnxCrossEncoder`; manifest test giờ tự khai báo cả hai theo pins đang có: `onnxruntime==1.32.0` từ phase-0 lock và `tokenizers==0.22.2` từ RAG model lock. README RAG có lệnh cài manifest. Không thay tests, tokenizer version, model hoặc runtime behavior.

### Lệnh thực hiện trên Testing host

```sh
sudo python3.12 -m tasks.testing.final_testing_campaign --resume --ramp-seconds 600
sudo python3.12 -m tasks.testing.bootstrap_testing --controlled-ai
python3.12 -m tasks.testing.fixture_producer --ai-profile controlled --users 358
python3.12 tasks/testing/load_test.py --config .testing/load-fixture.json --profile system-capacity --users 358 --ramp-seconds 600
python3.12 tasks/testing/fault_injection.py --gateway-origin http://127.0.0.1:8080
```

Profile real-AI riêng (không chạy ở lượt này):

```sh
python3.12 -m tasks.testing.fixture_producer --ai-profile real-ai --users 1
python3.12 tasks/testing/load_test.py --config .testing/load-fixture-real-ai.json --profile real-ai --users 1 --ramp-seconds 1
```

Profile real-AI chỉ chạy sau khi người phụ trách xác minh balance, spending limit, auto-recharge OFF, model/provider access và RPM/TPM quota. Loader xác minh Testing OpenRouter runtime trước request, giới hạn đúng một Tutor request, hard cap $2.50 và không fallback.

### Verification hiện tại

| Kiểm tra | Kết quả thực chạy | Trạng thái |
|---|---|---|
| Ba RAG regression IDs đã fail | 3 passed sau khi khôi phục `tokenizers==0.22.2` | PASS |
| Full RAG (`services/rag/pytest.ini`) | 337 passed, 0 skipped; một FutureWarning từ thư viện `fitz`, không có unknown-marker warning | PASS |
| AI Testing generator + recovery contracts | 20 passed | PASS |
| Fixture/load/E2E/campaign/fault harness/JWT tests | 57 passed | PASS |
| Document recovery/ingestion/ClamAV/API/OpenAPI targeted tests | 86 passed | PASS |
| Core fixture/manifest targeted tests | 1 passed, 2 skipped (PG fixture không có; POSIX mode assertion không chạy trên Windows) | PARTIAL |
| Python syntax, changed-file Ruff | PASS | PASS |
| Compose Testing và real-AI override `config --quiet` | PASS; chỉ static model validation | PASS |
| `git diff --check` | PASS | PASS |
| PG16 migration/tests, Docker image/runtime, real indexing/Tutor E2E, ClamAV runtime, sáu recovery faults, backup/restore, 358 CCU, real inference | Chưa chạy trên Testing host | NOT RUN |

Không tuyên bố Docker/PG16/cross-service runtime PASS từ unit/static evidence. Không dùng PG18 làm thay thế PG16.

### Host requirements và external prerequisites

Server không được thuê/SSH trong lượt này; AI API không được gọi; chi phí phát sinh **0 VND**. Ước tính tối thiểu 8 vCPU, 16 GiB RAM, 100 GiB SSD trống; khuyến nghị 10+ vCPU, 24+ GiB RAM, 150–200 GiB SSD để chứa isolated PostgreSQL, Docker images, ClamAV signature DB, index, model artifacts và evidence. ClamAV được giới hạn 2 CPU/4 GiB RAM. GPU không bắt buộc cho đường ONNX CPU hiện tại. Chưa có số đo resource/runtime thực tế.

Thời lượng là estimate: 45–75 phút setup/build; 90–150 phút PG/service suites; 60–150 phút RAG indexing/E2E/recovery/backup; cộng ramp, accepted 10 phút warmup + 30 phút steady state + cooldown. Dự trù **4–6 giờ**.

Prerequisites còn mở: Ubuntu 24.04 + Python 3.12 + Docker/Compose; isolated PostgreSQL 16 URLs/privileges; ClamAV signature readiness; đúng embedding/tokenizer/reranker artifacts và identity đã chấp thuận (không tự đổi), để fixture V2 indexing và authorization probe đạt readiness; AI/Document owner recovery acceptance; dashboard xác minh OpenRouter balance/spending limit/auto-recharge/model access/RPM/TPM nếu chạy real profile. Nếu model assets/PG16/runtime thiếu, fixture/campaign báo BLOCKED/NOT RUN, không fake PASS.

**OFFLINE IMPLEMENTATION READY: YES.** Ba blocker đều có implementation và offline verification. **READY FOR NON-PAID TESTING CAMPAIGN: NO** cho tới khi Testing host, PG16/ClamAV/RAG artifacts sẵn sàng; recovery runtime chỉ chạy nếu hai owner chấp thuận. **READY FOR FULL REAL-AI ACCEPTANCE: NO** cho tới khi billing/quota được xác minh và có inference evidence. **READY FOR MAIN MERGE: NO** vì runtime acceptance chưa thực hiện.

TL-AC-01..09 giữ nguyên. `docs/problem/` và `stitch-rag-consistency.zip` không đổi; local/remote SHA và working tree được ghi trong chat closeout.

**READY FOR MAIN MERGE: NO** — PostgreSQL 16, full cross-service E2E, real inference, delivery/recovery durability, restore, 358 CCU và owner acceptance chưa có evidence.

## 19. Phase 5 Testing server execution — 2026-12-03 (latest evidence)

This section supersedes earlier statements that no server was used. An authorized isolated Testing rental was used in native mode after SSH host-key fingerprint verification; the presented fingerprint matched the Technical Lead value and strict host-key checking remained enabled. Ubuntu 24.04.2 exposed 12 vCPU, about 32 GB RAM, 377 GB overlay storage (about 364 GB free), RTX 3050 6 GB and NVIDIA driver 580.178.04. Docker Engine/Compose were unavailable, so Docker images, Compose runtime and container isolation acceptance are **BLOCKED/NOT RUN**. Native Python 3.12.3 and PostgreSQL 16.15 were installed. PostgreSQL was stopped after tests; no service stack was left running. No paid AI API was called.

| Verification | Actual result | Status |
|---|---|---|
| Core PostgreSQL suite, deterministic order, isolated process groups | 574 passed, 0 failed, 0 errors, 0 skipped across 38 modules | PASS segmented only; single-process full suite not established |
| Document PostgreSQL suite | 194 passed, 0 skipped | PASS |
| AI PostgreSQL tests | 10 passed, 0 skipped | PASS |
| Learning PostgreSQL migrations | `alembic upgrade head` reached `0003_question_difficulty` after migration fix | PASS |
| Core, Document, Notification and AI migrations | All isolated database migrations completed successfully | PASS |
| Final PostgreSQL 16 verifier | PASS for AI, Core, Document and test databases; unrelated no-CONNECT role is not used for verifier connection | PASS |
| Learning unit tests | 82 passed | PASS; not PostgreSQL integration evidence |
| Notification unit tests | 16 passed | PASS; not PostgreSQL delivery evidence |

The first fresh Learning migration exposed that `0001_learning_schema` already creates the `difficulty` column/check constraint while `0003_question_difficulty` attempted to add them unconditionally. The migration now handles both schema states and then applied successfully on PG16. The final PG16 verifier was corrected to avoid connecting as an unrelated role intentionally denied CONNECT; isolation was preserved. Fixes were committed and pushed as `b083296` and `12fb5a2`; final local and remote branch HEAD is `12fb5a2b3510ca0a1ceed41d4ed43a263ad5befd`, with a clean worktree at final inspection. Existing commit history/authorship is preserved. `docs/problem/` and `stitch-rag-consistency.zip` were not changed.

Core/Document/AI suites ran against unchanged service source at the integration candidate; `b083296` and `12fb5a2` change migration/testing-campaign support, not those service implementations. Learning migration and the final database verifier were run after the corresponding fixes. The synced evidence archive `phase5-native-runtime-evidence.tar.gz` has SHA-256 `00DC57DB84B1558774E611689D0D7B846A7BD4710662401B615CC418B6DC5F81`; it contains test logs, JUnit/JSON results and migration/verifier evidence, and excludes credentials/private keys.

The run did **not** establish Docker runtime, full-stack startup, Login/Classroom or other cross-service E2E, real indexing/Tutor inference/citations, revocation, live recovery/fencing faults, ClamAV signature/scanner readiness (package installation is not runtime evidence), Notification outbox/inbox delivery or deduplication, backup/restore, or the 358-CCU load target. These remain **NOT RUN** or **BLOCKED**, not PASS. AI/Document recovery faults were not enabled because owner prerequisites were not established. No real inference or provider spend occurred. Final verdict remains **NOT READY FOR MAIN MERGE**.

Rental start was reported as 17:45:28 GMT+7, at 1,744 VND/hour plus a 30 VND fee, with a 20:35:28 hard deadline. At 20:44:30 GMT+7 elapsed time was about 2h59m; estimated pro-rata charge is about 5,234 VND, or about 5,262 VND if rounded up to three hours, excluding provider-specific billing behavior. The deadline was exceeded by about 9 minutes before closeout; actual provider billing must be checked by the renter. Server tasks were stopped and the rental was reported safe to release; no further server work is planned.

## 20. Phase 6 — Cloud-native MVP implementation (2026-12-03)

### Decisions and scope

DEP-D01..09 đã được Technical Lead chấp thuận theo Phase 6 prompt: Cloud Run Gateway + Web và backend private; event-driven bounded workers; Neon Free cô lập; external AI APIs; SMTP MVP riêng; PostgreSQL budget ledger; dùng GCP project hiện có nhưng tách resource; GCS persistent storage; ClamAV on-demand fail-closed. Không sửa FRS/Business Rules, `docs/problem/`, `stitch-rag-consistency.zip`, production services, IAM, DB hay secret. Không provisioning cloud, không tạo credential, không gọi paid AI API.

### Implementation and evidence status

- Cloud Run IAM outbound transport: code đã dùng metadata ID token trên `X-Serverless-Authorization`, giữ nguyên application `Authorization`, allowlist HTTPS origins; Python clients và Web BFF có feature flag opt-in, mặc định local disabled. Đây chưa chứng minh service invoker policy hay Cloud Tasks auth runtime.
- Document GCS: ADC, streamed content, immutable generation precondition, checksum và generation-pinned access; có fake-client tests. Chưa xác minh GCS runtime IAM, 50MB upload path, quarantine hoặc object lifecycle.
- AI index GCS: immutable per-generation objects + manifest/hash, DB artifact pointer chỉ cập nhật sau upload và materialization cache kiểm checksum. Encoder identity/chunking compatibility hiện fail closed qua corpus manifest. Chưa có external embedding/reranker adapter hoặc owner-approved identity.
- AI budget: thêm migration `0008_external_ai_budget_ledger` và PostgreSQL-backed persistent ledger cho LLM; API và worker có thể cùng chọn backend `postgres`; unknown usage được giữ để reconcile, limit account approval gates mặc định chưa mở. Targeted PostgreSQL tests tồn tại nhưng chưa được xác nhận trên PostgreSQL 16 trong lượt này. Budget ledger chưa bao phủ embedding/reranking/OCR/VLM; không đạt yêu cầu all-provider hard cap cho đến khi bổ sung.
- Document/Learning/Notification worker: bounded `--once` entry point; chưa có transactional outbox → Cloud Tasks post-commit dispatcher/reconciler hoàn chỉnh. Khoảng trống commit/enqueue và no-loss restart chưa acceptance.
- Chưa có Cloud Run full-stack deployment profile, Cloud Tasks queues, per-service SA/secret mounts/IAM bindings, Gateway + Web multi-container config, image/health/startup/resource policy hoàn chỉnh; chưa có executable MVP ON/OFF. Local Compose chỉ để development.
- On-demand ClamAV chưa được thiết kế/triển khai cho Cloud Run. Existing scanner remains fail-closed; runtime/signature readiness NOT RUN.

### Provider discovery and cost

Provider shortlist/model IDs, current public pricing as checked 2026-12-03, example token/page assumptions and cost scenarios are in `15_CLOUD_NATIVE_DEPLOYMENT_DESIGN.md`. Candidates include OpenRouter GPT-5.5 / direct OpenAI GPT-5.5, Gemini 3.5 Flash, OpenAI text-embedding-3-small, Gemini embedding, Cohere Rerank 5, and Google Document AI OCR. Exact model/account limits, provider privacy, quota and credit eligibility are not verified. No model/provider was activated. Budget scenarios are illustrative unit-price calculations, not an approved spend forecast. Technical Lead/account owners must reconcile current TL-AC-04/05/06 decisions with DEP-D04 and approve exact external modality identities before paid use.

### Cloud account and cost gates

GCP billing is enabled and an active billing account exists, but remaining credits, expiry, currency/type, quota and AI service credit eligibility are **UNKNOWN**. Browser access to billing metadata was denied and not bypassed. Neon Free plan, live quota/region/PostgreSQL version, compute/storage/egress are **UNVERIFIED**. Consequently no GCP/Neon resource or secret was created; actual infrastructure spend for Phase 6 work is $0. Public list prices and Free plan documentation are recorded with dates and links in deployment design; account-specific costs remain unknown. Cloud Run max instances/scale-to-zero/billing alerts are not hard spend caps.

### Phase 6 gates

| Gate | Status | Actual evidence / unresolved work |
|---|---|---|
| B1 provider discovery | PARTIAL | Official public pricing/model references and illustrative scenarios in design; not account/quota/privacy/limits validated. |
| B2 external adapters and corpus | PARTIAL | Generic OpenAI-compatible LLM adapter/budget path and existing encoder profile identity; external embeddings/rerank/OCR, identity approval and re-index runtime remain open. |
| B3 durable budget | PARTIAL | PostgreSQL schema/migration/adapter and LLM accounting; PG16 concurrency/restart not executed here and other modalities not guarded. |
| B4 event-driven workers | PARTIAL | One-shot worker entry points; no outbox/task dispatcher/reconciler acceptance. |
| B5 GCS | PARTIAL | Document and AI adapters/fake tests; no GCS service account/runtime/50MB/security lifecycle evidence. |
| B6 ClamAV | BLOCKED | Cloud Run on-demand scanner mode/signatures/resources not implemented or runtime-tested; retain fail-closed. |
| B7 Cloud Run IAM | PARTIAL | Outbound transport + header preservation tests; private service IAM and Cloud Tasks token behavior not runtime-verified. |
| B8 Cloud Run deployment | BLOCKED | No full deploy profile/private ingress/Gateway multi-container/service accounts/tasks/resources/health profile. |
| B9 DB/secrets | BLOCKED | Neon/credits unverified; no DB/role or secret provisioned. |
| B10 cost/ON-OFF | PARTIAL | App LLM budget ledger only; no complete modality hard cap or executable operator controls. |
| Checkpoint C provisioning | BLOCKED | Billing, quota, account cost and provider gates unmet. |
| Checkpoint D runtime acceptance | NOT RUN | No deploy; no Cloud Run/GCS/IAM/email/AV/E2E/2–3 CCU/scale ON-OFF runtime. |

### Verification

Actual local targeted results trong Python 3.12.16: AI index/runtime/external LLM + PG-marked subset `31 passed, 10 skipped` (không có `AI_TEST_DATABASE_URL`); shared Service Auth `3 passed`; Document GCS/storage/one-shot worker `31 passed`, Document Core identity/authorization + AI clients `22 passed`; Learning worker `1 passed`, Learning Document/AI clients `6 passed`; Notification worker/one-shot `7 passed`; Core notification contract/internal auth `27 passed`, Core notification delivery/contract `20 passed` (có test overlap, không cộng gộp); JWT provisioning tests `30 passed`; DB provisioner `1 skipped` (cần PostgreSQL URL). Frontend `npm run check` PASS (`296 passed`, boundaries và TypeScript); Ruff changed Python files PASS; Docker Compose config PASS; Alembic heads của 5 services resolve lần lượt `0008`, `0014`, `0002`, `0003`, `0001`; `git diff --check` PASS. Các 11 PostgreSQL-dependent tests bị skip, không tính PASS. PostgreSQL 16 runtime, Cloud Run, GCS, ClamAV, real AI, cross-service runtime, backup/restore và load test Phase 6 NOT RUN. Evidence/matrix cụ thể trong `16_CLOUD_NATIVE_DEPLOYMENT_REPORT.md`.

### Verdict

**Checkpoint B implementation: PARTIAL. Offline readiness: PARTIAL. Cloud provisioning readiness: BLOCKED. Cloud Run deployment readiness: BLOCKED. Controlled/real AI E2E: BLOCKED/NOT RUN. MVP 2–3 CCU: NOT RUN. Full requirements acceptance: NOT RUN. Main merge readiness: NOT READY.** Không tiếp tục Checkpoint C/D cho đến khi gates tương ứng được xác minh. Operations prerequisites hiện tại ở `17_MVP_OPERATIONS_RUNBOOK.md`; đây không phải executable deploy approval.

### Remediation continuation — 2026-12-04

Năm services đã có opt-in Cloud Tasks wake-up sau commit cùng bounded reconciliation cho một số job; Learning schedule wake-up theo deadline, nhưng deadline quá 30 ngày hoặc enqueue failure cần reconciliation. AI QuizJob độc lập và tự động recovery còn thiếu. External embedding/reranking HTTP đã nối ledger chung và có mock tests; OCR/VLM và PostgreSQL runtime còn thiếu. Để tránh local OCR, AI Cloud Run ingestion giữ pending trước claim cho cả native text. Document có scanner theo yêu cầu và xác minh GCS checksum khi đọc; scanner thật, signature lifecycle, GCS IAM chưa kiểm thử. Gateway/Document Cloud Run image configuration, backend command renderer, migration job script và ingress/queue switch được chuẩn bị; full Cloud Run profile, upload 50 MB, Scheduler/drain/reconciliation ON/OFF và runtime chưa đạt. Tên secret và identity dự kiến nằm trong runbook, chưa provision. `build/` của service-auth là generated artifact và đã ignore riêng.

Python 3.12 offline: shared Service Auth 9 passed; Core 25 passed; Notification 17 passed; Document storage/scanner 44 passed và dispatch/ingestion 18 passed; Learning 11 passed; AI/RAG 61 passed, ingestion gate 6 passed và AI dispatch 5 passed; deployment scripts 18 passed. Các bộ chỉ chứng minh phạm vi tương ứng và không được cộng chéo khi có overlap. PostgreSQL concurrency, Cloud Tasks, Cloud Run, ClamAV thật, GCS và paid inference vẫn NOT RUN. Bảng từng DEP-RV và blockers trong `16_CLOUD_NATIVE_DEPLOYMENT_REPORT.md`. Không phát sinh API call trả phí hoặc cloud resources.

## 21. Phase 6 offline remediation closeout — 2026-12-05

### Trạng thái

Các remediation offline có thể triển khai trên local đã được mở rộng; không cần dùng máy ảo/server cho phần này. Cloud billing/credits, Neon quota, GCP resources, Secret Manager, PostgreSQL 16 và Docker runtime vẫn là acceptance gates. Không gọi paid AI API, không provision cloud và không thay đổi Production.

### DEP-RV01–RV10

| Finding | Trạng thái | Evidence và việc còn mở |
|---|---|---|
| DEP-RV01 — event-driven execution | PARTIAL | Cloud Tasks post-commit dispatch, idempotent cycle IDs, authenticated worker/job triggers, queues and bounded reconciliation/schedules cho năm service, MVP pause/resume controls. Cloud runtime, transactional no-loss, lease/fencing/restart chưa xác minh; AI QuizJob và Document held reconciliation vẫn là gaps. |
| DEP-RV02 — AI pipeline adapters | PARTIAL | Embedding/rerank HTTP paths và provider-neutral OCR dùng chung budget ledger; mock/regression harness. Provider/model contract, privacy/quota, real inference và vendor-specific compatibility chưa được duyệt/chạy. |
| DEP-RV03 — corpus compatibility/re-index | PARTIAL | Corpus identity/compatibility gate giữ fail-closed; generation metadata immutable. Chưa chạy live versioned re-index/citation/revocation E2E. |
| DEP-RV04 — global inference budget | PARTIAL | Migration AI `0009_external_ai_billing_units` thêm token/page unit cho ledger dùng chung. PostgreSQL 16 atomic concurrency/restart và account-side cap chưa kiểm chứng. |
| DEP-RV05 — on-demand ClamAV | PARTIAL | Fail-closed scanner, GCS immutable signature cache, SHA/build/freshness checks và bounded refresh job có offline tests. GCS/ClamAV runtime và sizing chưa chạy. |
| DEP-RV06 — Cloud Run/storage | PARTIAL | Private service profile, worker/migration/ClamAV jobs, Gateway+Web sidecar và h2c streamed upload được render/test. Multipart 50,000,000 byte chỉ được thử trên local Hypercorn; full Google Cloud path NOT RUN. |
| DEP-RV07 — IAM caller graph | PARTIAL | Per-service JWT trust, Secret Manager accessor, scoped GCS, Tasks/Scheduler/Job identities có binding renderers/tests. Không áp dụng hoặc xác minh trên project. |
| DEP-RV08 — bootstrap/secrets | PARTIAL | Secret-object/signing-key upload scripts và secret-free per-service environment rendering; không lưu secret values trong repo. Provision/migration/bootstrap cloud chưa chạy. |
| DEP-RV09 — MVP ON/OFF/cost | PARTIAL | Dry-run/apply-gated switch quản lý Gateway ingress, queues/schedules, bounded reconcile, AI off/on và worker executions. Billing/quota hard cap, actual drain/recovery chưa chứng minh. |
| DEP-RV10 — hygiene/operations | PARTIAL | Runbook và templates cập nhật; generated `packages/service-auth/build/` được giữ nguyên và ignored. Còn owner review và deployed artifact hygiene. |

### Test evidence — Python 3.12.16 local

| Suite/check | Kết quả |
|---|---|
| Testing deployment/JWT/secret provisioning scripts | 87 passed |
| AI service | 169 passed, 10 PostgreSQL tests skipped |
| RAG | 353 passed, 1 PyMuPDF deprecation warning |
| Document | 202 passed, 14 PostgreSQL tests skipped |
| Learning worker/outbox | 11 passed |
| Notification inbox/worker | 11 passed |
| Core Cloud Tasks dispatch | 5 passed |
| Shared Service Auth Cloud Tasks/external consumer | 7 passed |
| Frontend `npm run check` | boundary check + TypeScript + 298 passed |
| Migration graph | AI `0009`, Core `0014`, Document `0002`, Learning `0003`, Notification `0001` heads |
| Compose config | PASS; config parse only, Docker daemon unavailable |
| Ruff | PASS for changed Python outside legacy IDP paths and new OCR/deployment modules. 42 existing Ruff findings remain in the seven changed IDP legacy files. |
| `git diff --check` | PASS |

AI test teardown regression được tái hiện riêng và sửa bằng cách kết thúc mock patch trước khi đóng TestClient; test riêng PASS và suite sau sửa đạt 169 passed/10 skipped. PostgreSQL tests không được tính là PASS. Full-stack Compose, PostgreSQL 16, Cloud Run/IAM, GCS/ClamAV thật, external inference, cross-service E2E, worker fault/restart/fencing, Notification delivery, backup/restore và load test đều **NOT RUN/BLOCKED**. Document collection từ repo root ban đầu lỗi do import package context; chạy từ `services/document` cho kết quả 202/14. Đây là lỗi cách gọi ban đầu, không tính làm evidence.

### Readiness

- DEP-RV01–RV10: **PARTIAL**, với gaps nêu trên; không coi toàn bộ remediation là đã nghiệm thu.
- Offline implementation: **PARTIAL**.
- PostgreSQL 16 / Docker / Cloud Run / AI real inference / cross-service E2E / recovery / notification / backup-restore / load: **NOT RUN hoặc BLOCKED**.
- GCP credits/quota, Neon Free quota, provider authorization và owner contracts: **UNVERIFIED/PENDING**.
- **CHECKPOINT C READY: NO. READY FOR MAIN MERGE: NO.**

Implementation commit `d92206dec69cd4ce543073d8bc9358d1887cdfe9` đã được push lên `origin/integration/team-consolidation`; local HEAD = remote HEAD và working tree sạch tại lúc xác minh. `docs/problem/` và `stitch-rag-consistency.zip` được bảo toàn.

## 22. Phase 6 pre-deployment gate — 2026-12-05

Review `e3418c2` phát hiện mapping PostgreSQL budget-adapter thiếu ba cột migration AI `0009`; startup có thể thử thêm cột đã tồn tại và chặn ledger. Sửa `openrouter_budget.py` và thêm regression trong `test_openrouter_budget.py`: **25 passed**, Ruff và `git diff --check` PASS. Fix đã push trong commit `d0a92c30a8f027631f89939d25b7748097079760`. Chưa có PostgreSQL 16 runtime evidence.

Ruff 0.17.6 được so sánh per-file/code/message với pre-OCR parent `bb2c7e7`: baseline 53 finding, hiện còn 42, không có rule finding nào tăng; 42 là legacy. Hai file OCR mới lint sạch; 11 finding cũ được dọn trong OCR seam.

GCP Billing UI cho thấy billing account active dạng paid, không có credit trong Credits view và không có budget trong Budgets & caps. CLI xác minh billing active, hai project ACTIVE, project ứng viên có billing enabled; metadata project không có label/parent chứng minh tính cô lập. `gcloud beta billing budgets` component chưa cài, vì vậy không dùng CLI output lỗi làm bằng chứng budget; UI là evidence. Account-specific usage/identifiers không ghi vào repository. Neon Console xác nhận Free plan, năm project hiện hữu, không có project MVP tách riêng; dashboard có usage, nhưng metrics trễ đến một giờ và bỏ qua project inactive. Không tạo project, branch, database, budget hoặc tài nguyên khác.

Published Neon Free quotas: 100 CU-hours/project/month, 1 GB Postgres storage/project (20 GB across projects), 5 GB transfer/project/month, 10 branches/project, autoscale tối đa 2 CU; PG16 được hỗ trợ. Đây chỉ xác nhận feasibility cho bounded test trong project mới cô lập, không xác nhận quota còn lại tại từng project. [Quota hiện hành](https://github.com/neondatabase/website/blob/main/content/faqs/free-plan-limits-and-quotas.md), [Neon PostgreSQL 16](https://neon.com/blog/json-features-pg-16).

AI approval package hiện hành giữ OpenRouter GPT-5.5 Flex (`openai/gpt-5.5`, `openai/flex`) với local hard cap $2.50 và không fallback. Cumulative cap này không chặn key usage ngoài Lumi; cần TL xác minh prepaid balance/key/account limit, auto-recharge OFF và RPM/TPM. TL-AC-05 Decision C giữ BGE-M3 1024 chiều và reranker artifact hiện tại đến AI owner xác nhận corpus identity. OCR candidate DocAI OCR v2.1 cần converter vì response JSON chưa được map sang hOCR/TSV seam; Cohere Rerank 5 cần adapter riêng. Giá/model và conditions ghi trong [15_CLOUD_NATIVE_DEPLOYMENT_DESIGN.md](15_CLOUD_NATIVE_DEPLOYMENT_DESIGN.md); không gọi paid inference.

**Blocking gates:** GCP account/project isolation và spend ceiling; OpenRouter account-level safeguards; AI owner corpus identity; DocAI OCR conversion/permissions and page cap if OCR is in MVP; PostgreSQL 16 migration/concurrency/restart tests; Cloud Run IAM, GCS, ClamAV, Cloud Tasks/recovery, E2E and production-safe stop procedure. **Checkpoint C+D NOT READY.** No cloud resource, plan upgrade, paid API request or Production change was performed.

## 23. Phase 6 isolated MVP runtime update — 2026-12-06

### Verified deployment state

This update supersedes earlier Phase 6 statements that no MVP resources were provisioned. In the isolated GCP project `lumi-mvp-se2026-20261205` (`asia-southeast1`), the Core, Document, Learning, Notification and AI Cloud Run services and public Gateway are deployed. The five backend service revisions report Ready; direct unauthenticated requests to backend health endpoints are denied (HTTP 403), while the Gateway root responds HTTP 200. Latest verified Core revision is `lumi-mvp-core-00006-zrn`; latest Gateway revision is `lumi-mvp-gateway-00002-rb7`. No production project or service was changed.

An isolated Neon Free project on PostgreSQL 16 has five service databases and separate runtime/migration roles. Cross-service `CONNECT` denial was verified; migrations for all five services completed successfully. Runtime database grants are limited to each service schema. This is deployment/migration evidence, not the previously skipped PostgreSQL test-suite acceptance. The five Cloud Tasks queues and five reconciliation schedules remain paused. ClamAV signature refresh completed and Document is Ready. AI is deployed with external inference disabled; no paid AI request was made.

The Core staff invitation was delivered by the isolated MVP SMTP configuration. The earlier login page error “Yêu cầu không đến từ trang Lumi hợp lệ” was traced to the Cloud Run environment renderer omitting `CORS_ORIGINS` for Core. The renderer now sets Core and AI CORS origins to the exact Gateway origin; regression tests for the generated environment pass. Core and AI were redeployed with that configuration. A credential-free `POST /api/v1/auth/login` probe with the Gateway `Origin` returned HTTP 422 (expected schema validation for an empty body), rather than the origin rejection. After the user supplied credentials through chat/browser, Admin sign-in succeeded. An authorized synthetic student account `phase6_student_demo` was created in the admin UI, activated by the user, and student sign-in succeeded. The student dashboard greets the expected test profile but reports zero class memberships. Authentication smoke: **PASS**. Classroom and class-bound learning E2E: **BLOCKED/NOT RUN** until a test class and membership exist. No password is persisted in repository files or reports.

### Verification and remaining gates

The relevant local evidence is Python 3.12: `tasks/testing/test_cloudrun_service_envs.py` 3 passed and Core `tests/identity/test_http_security.py` 25 passed; changed-file Ruff, `git diff --check`, and the HEAD-aligned remote check passed. HEAD at this runtime checkpoint is `5207b90efe3c6461b7ec6a33d9be563703cc677c` on both local and remote; the working tree was clean before this report update.

Actual billing spend, billing alert effectiveness as a cap, and Neon remaining quota were not verified. PostgreSQL persistence/concurrency test suites, full service-to-service E2E, document upload through indexing, real AI inference/citations, grant-revocation races, recovery/fencing, notification delivery, backup/restore and 2–3-user acceptance remain PARTIAL/BLOCKED/NOT RUN as applicable. No acceptance status is promoted from configuration or smoke evidence alone. **MVP acceptance and main-merge readiness remain NOT READY.**

## 24. Phase 6 Checkpoint D — runtime gates and data readiness (2026-12-06)

### Runtime evidence

- Git preflight: branch `integration/team-consolidation`, baseline `e78422c77cc3ac5115577e148987f13038858bc1`; `fetch` + `pull --ff-only` reported already up to date. The report commit is pushed separately.
- Isolated MVP Cloud Run services Core, Document, Learning, Notification and AI plus Gateway were Ready during the run. Direct unauthenticated health requests to the five backend services returned HTTP 403. Gateway `/` returned HTTP 200 while ON.
- MVP switch was exercised in both directions using `cloudrun_mvp_switch.py`: ON produced Gateway ingress `all`, Gateway HTTP 200, five queues RUNNING and five reconcile schedules ENABLED. OFF produced Gateway ingress `internal` (external Gateway HTTP 404), five queues PAUSED, five schedules PAUSED and no active worker execution to cancel. AI approval remained false and LLM mode disabled; no paid AI inference ran. For continued manual testing, Gateway was re-enabled, queues remain RUNNING and all five periodic reconcile schedules are PAUSED. No pending Cloud Tasks were present at preflight.
- Admin login succeeded through the Gateway. The active synthetic Student account `phase6_student_demo` logged in and its dashboard showed zero class memberships. A Student attempting `/admin/accounts` received the access-denied page. This verifies one role boundary; it is not cross-class isolation evidence.
- Student notifications loaded after refresh and showed zero items. Gateway and Notification `GET /api/v1/notifications` returned HTTP 200 (first request ~6.8s, subsequent request ~0.32s). No notification delivery or deduplication was exercised.
- Admin UI reports two student accounts (one active demo, one pending) and one staff account (Admin). Homeroom, school year, course class and subject catalogs are empty; there is no active Teacher. The class create form requires academic year, semester, grade, subject, homeroom, active primary Teacher and an allowed audit reason. No class, teacher invitation or roster change was submitted.

### Acceptance matrix for this checkpoint

| Capability | Result | Evidence / remaining work |
|---|---|---|
| MVP ON/OFF | PARTIAL PASS | Both transitions and ingress/queue/scheduler states verified. Final temporary test state: public Gateway, queues RUNNING, reconcile schedules PAUSED, AI inference disabled. |
| Admin/Student authentication | PASS (smoke only) | Admin and one active synthetic Student signed in; no broader session/revocation suite. |
| Student/Admin authorization | PARTIAL PASS | Student route to Admin accounts denied. Cross-class and resource-level isolation require class data. |
| Notifications | PARTIAL | Authenticated list retrieval succeeds and is empty; no event delivery/deduplication. |
| Teacher/class/roster | BLOCKED | No active Teacher or school-year/homeroom/catalog data. Staff invite needs a user-controlled email destination and the invitee must set a password; pending Student activation is not verified. |
| Document upload/scan/ingestion/indexing | NOT RUN | No class, document fixture or user grant; ClamAV/GCS readiness from prior setup is not an end-to-end upload test. |
| AI Tutor/citation | BLOCKED | External AI is disabled and no provider credentials/budget confirmation were used; no paid inference. |
| Assignment/Practice/Assessment/grading/analytics | BLOCKED | Requires active Teacher, course class, student roster and Learning fixtures. |
| Revocation/cross-class isolation/recovery/fencing | NOT RUN | No eligible synthetic class/resource or worker fault campaign was run. |
| PostgreSQL 16 acceptance tests | NOT RUN | Migrations and role isolation were verified earlier; test suites, transaction/concurrency/restore gates remain open. |
| Backup/restore, load, actual costs | NOT RUN / NOT VERIFIED | No backup restore or load campaign; billing export/quota usage not observed in this checkpoint. |

### Readiness and required continuation inputs

**Checkpoint D partial; MVP NOT READY for acceptance.** No test or runtime gate is marked PASS from an unexecuted workflow. Production was not touched and no paid AI API was called.

To continue the blocked business flows, the owner must provide/approve a destination for the Teacher invitation (the form sends a one-time activation link) and activate that Teacher by setting their password. Confirm that the already pending second student is disposable test data and activate it, or authorize a new synthetic Student. After that, create a synthetic homeroom/course with an approved academic year/semester/subject/grade, assign the active Teacher and enroll only the approved demo Students. Then run upload-to-citation, assignment/submission/grading, analytics, notification delivery, revocation and cross-class tests. External AI/citation acceptance still requires approved provider credentials/quota and stays BLOCKED without them.

## 25. Phase 6 Checkpoint D — retest E2E, runtime fixes and shutdown (2026-12-06)

Section này supersedes trạng thái dữ liệu/Teacher/roster của Section 24. Git preflight chạy trên `integration/team-consolidation`: fetch/pull `--ff-only` thành công, local/remote HEAD lúc bắt đầu là `a9c82d547422d0401b9115d8ab0975c90f0c421e`. Toàn bộ thao tác runtime chỉ ở project MVP `lumi-mvp-se2026-20261205`, region `asia-southeast1`; không gọi paid AI API và không tác động Production.

### Runtime fixes

| Finding | Root cause | Sửa và bằng chứng |
|---|---|---|
| Document class list trả 503 | Cloud Run environment renderer bỏ `DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS`; Document identity client fail closed nếu thiếu timeout. | Renderer truyền giá trị `3` từ Testing environment và có regression assertion. Python 3.12: renderer tests **3 passed**; Document public/Core identity/Core authorization tests **26 passed**. Revision Document `lumi-mvp-document-00007-5cl`; lớp trả HTTP 200 và UI hiển thị trạng thái chưa có tài liệu. Chưa upload tệp. |
| Teacher activity page luôn unavailable | `live.ts` không compose `t.activities`, dù Assessment/Assignment adapters đã có. | Thêm model từ lớp được Core ủy quyền và danh sách lớp được gán. Frontend regression **2 passed**, typecheck và boundary check PASS. Cloud Build `e9f08626-7f10-4309-9586-48d3008caffb`, Web image `sha256:8f81019283ff56f596c2c1d0c3bc740dd99da08c07c6b1ccba724fae9090f105`, Gateway revision `lumi-mvp-gateway-00004-hsz`. |
| Learning grading detail trả 500 | Handler truy cập `Grade.history`, thuộc tính không có trên model; lịch sử nằm trong bảng `GradeHistory`. | Lấy history từ truy vấn `GradeHistory`; regression kiểm tra history/reason/proposer. |
| Objective-only assignment không thể công bố điểm | Runtime session dùng `autoflush=False`; `_autograde` đếm `Grade` trước khi flush các hàng mới, để attempt ở `GRADING`. | Flush trước khi đếm. Regression với session `autoflush=False` kiểm tra submit → `GRADED` → publish. Lượt đầu tạo trước fix còn `GRADING`; không sửa trực tiếp DB. Lượt retest mới được chấm và công bố thành công. |
| Student result contract mismatch | `effective_grade.at` là null khi auto-grade không có `GradeHistory`, trong khi frontend yêu cầu timestamp hợp lệ. | Với auto-grade, dùng thời điểm publish của Grade (fallback submitted_at). Regression kiểm tra score/timestamp; Student result sau redeploy tải được. Learning revision `lumi-mvp-learning-00006-ngd`, image `sha256:b936696ba69d49a6e97faef6017aeee09e563fa0f647ea173df0fd0d3c40dacf`. |
| Notification worker không thể resolve Learning recipients | Notification runtime service account thiếu `roles/run.invoker` trên Learning Cloud Run. | Thêm caller vào `SERVICE_CALLERS["learning"]`, regression IAM assertion (**8 passed**) và áp dụng binding riêng cho MVP. Sau fix Notification → Learning và Notification → Core recipient resolution trả HTTP 200. |

### E2E evidence

- Teacher đã kích hoạt và là giáo viên chính; Student demo đang active và được ghi danh vào `Toán 6A-P6-DEMO`. Một Student demo khác vẫn pending.
- Qua Teacher UI đã tạo câu hỏi một đáp án, lưu vào đề, duyệt câu hỏi, gửi duyệt và công bố Assessment; sau đó giao thành Assignment.
- Student chọn đáp án, autosave xác nhận `1/1`, nộp bài và nhận biên nhận. Trên Assignment retest sau bản auto-grade fix, Teacher công bố điểm; Student result page hiển thị **10/10** và thời điểm công bố. Lượt trước fix còn GRADING và không được dùng làm PASS.
- Document class listing trả 200 và không có tài liệu. Upload/scan/index/PDF preview/Tutor citation chưa chạy; AI external vẫn OFF.
- Student inbox sau đăng nhập lại đúng Student hiển thị `Bài tập mới` và `Kết quả đã sẵn sàng`. Worker one-shot hoàn tất; trong lượt thử ban đầu có 503 dispatch chưa xác nhận và 403 do IAM thiếu, binding đã sửa. Không có bằng chứng dedupe/restart/atomicity đầy đủ.
- Teacher `/teacher/classes/{id}/analytics` vẫn hiển thị chưa kết nối dịch vụ. `t.analytics` chưa có live adapter; backend DTO hiện có không đủ trường cho class analytics view, nên capability này BLOCKED, không tự suy diễn dữ liệu.

### Local verification — Python 3.12.16

| Check | Result |
|---|---|
| `services/learning/tests/test_read_models.py` | **8 passed** |
| `tasks/testing/test_cloudrun_iam_bindings.py` + `test_cloudrun_service_envs.py` | **11 passed** |
| `apps/web/tests/live-teacher-activities.test.ts` | **2 passed** |
| `npm run typecheck`, `npm run check:boundaries` | PASS |
| Ruff trên Learning/IAM/renderer changed files | PASS |
| `git diff --check` | PASS (line-ending warnings trên Windows) |

### Acceptance và chi phí

| Criterion | Status | Evidence / remaining gate |
|---|---|---|
| Authentication/classroom và một Teacher + một Student | PASS (smoke) | UI/Gateway thật; không chứng minh cross-class. |
| Assessment author/review/publish; Assignment attempt/autosave/submit | PASS cho retest | UI thật; lượt đầu trước fix còn ở trạng thái chờ. |
| Auto-grade, teacher publication, Student result | PASS cho một retest | 10/10 hiển thị sau bản Learning mới. |
| Document class listing | PASS giới hạn | HTTP 200, dữ liệu rỗng; upload/scan/index chưa kiểm chứng. |
| In-app Notification delivery | PASS giới hạn | Assignment và published-result notifications hiện trong Student inbox; dedupe/restart/atomicity NOT RUN. |
| Analytics mở rộng | BLOCKED | Live adapter thiếu; endpoint summary chưa đáp ứng model hiện có. |
| D6 restricted-attempt enforcement | NOT RUN | Chưa có restricted policy/attempt fixture. |
| AI/RAG citation, source revocation, cross-class isolation | BLOCKED/NOT RUN | AI provider OFF; chỉ một lớp/Student active; chưa upload nguồn. |
| PostgreSQL 16 suites, worker fencing/restart, backup/restore, load/SLO | NOT RUN | Migration evidence cũ không được tính là test-suite PASS. |

Cuối phiên đã áp dụng `cloudrun_mvp_switch.py off` và xác minh Gateway ingress `internal`, năm queues PAUSED, năm reconcile schedules PAUSED, `AI_EXTERNAL_PROVIDER_APPROVED=false`, `LLAMA_MODE=disabled`; không còn worker execution cần hủy. Actual billing spend không xác minh trong lượt này; không có paid inference. Verdict: **MVP NOT READY / NOT READY FOR MAIN MERGE**.

## 26. Phase 6 Checkpoint D — recovery attempt cũ (2026-12-06)

Preflight trên `integration/team-consolidation`: fetch và `pull --ff-only` thành công, HEAD `34a5616101ae5bc09b078fea703cc3c203b772a5`, working tree ban đầu chỉ có thay đổi cục bộ trong Learning API và tests. Không sửa DB trực tiếp.

### Learning recovery fix

Attempt `59b50d03-0a11-490e-8284-4647bfbe490e` bị treo ở `GRADING` trước auto-grade fix, nhưng đã có Grade cho toàn bộ câu trong immutable assessment version. `POST /attempts/{attempt_id}/publish-result` nay chỉ phục hồi `GRADING` thành `GRADED` khi số Grade persistence khớp chính xác tổng số câu (> 0); attempt còn thiếu Grade tiếp tục nhận `409 GRADING_INCOMPLETE`. Sau đó luồng công bố hiện hành vẫn ghi trạng thái `PUBLISHED`, thời gian công bố và outbox trong transaction.

Regression tests kiểm tra attempt đủ Grade được công bố khi `autoflush=False`, và attempt thiếu Grade bị chặn. Python 3.12.16: `services/learning/tests/test_read_models.py` **10 passed**; Ruff trên hai file Learning thay đổi **PASS**; `git diff --check` **PASS**.

Đã build image qua Cloud Build `2f839ad6-6b45-406e-9a55-5d1c019b5ec9` (**SUCCESS**, image digest `sha256:b7630d5f4e7f67efd146e07859cfce540ca52b4468cd4324e950de0641cb76e5`) và triển khai MVP Learning revision `lumi-mvp-learning-00008-lpn` (Ready). Teacher UI gửi yêu cầu công bố attempt nói trên; Cloud Run access log ghi `POST .../publish-result` **200** (2.36s), kế tiếp `GET .../grading` **200**; sau reload trang Teacher hiển thị điểm hiệu lực **10/10** và thời điểm công bố. Đây là bằng chứng runtime cho recovery/công bố một attempt, không phải PostgreSQL 16 integration hoặc multi-user acceptance.

### Acceptance delta và gates

| Gate | Trạng thái sau lượt này | Bằng chứng / việc còn lại |
|---|---|---|
| Learning recovery cho attempt cũ đủ Grade | PASS giới hạn | Unit regression và UI/API MVP trên đúng attempt; chỉ một record được kiểm chứng. |
| Attempt GRADING thiếu Grade | PASS (unit) | Regression xác nhận không được phục hồi và vẫn trả 409. |
| Document upload/scan/index/Tutor/citation/revocation | BLOCKED / NOT RUN | Chưa có provider approval/inference, upload hoặc source fixture runtime. |
| Teacher analytics mở rộng | BLOCKED | Live adapter / backend projection còn thiếu. |
| Student thứ hai, cross-class isolation | BLOCKED / NOT RUN | Tài khoản thứ hai chưa active và chưa có lớp thứ hai. |
| Notification 503/dedup/restart/fencing | PARTIAL | Inbox có thông báo; atomic dispatch, dedupe và restart chưa chứng minh. |
| PostgreSQL 16 suites, worker restart/fencing | NOT RUN | Không dùng database runtime để chạy integration suite; chưa có isolated test target xác minh. |
| Backup/restore cô lập, 2–3 CCU, billing | NOT RUN | Chưa chạy trong lượt này; actual spend không xác minh. |
| MVP OFF | VERIFIED sau closeout | Sau test, Gateway ingress `internal`, toàn bộ năm queues và năm reconcile schedules PAUSED, AI provider false/LLM disabled, không còn worker execution đang hoạt động. |

Không gọi paid AI API, không tác động Production. Verdict vẫn **MVP NOT READY / NOT READY FOR MAIN MERGE**; các gate chưa chạy không được tính PASS.

## 27. Phase 6 Checkpoint D — runtime closeout mới nhất (2026-12-06)

### Runtime evidence và fixes

- D6: tạo bài kiểm tra tổng hợp `D6-P6-SMOKE`, lưu cấu hình grading policy `LATEST` và duyệt câu hỏi qua UI. Gửi bản đề đến bước giáo viên chính thẩm định; nút phê duyệt/công bố bị disable trong phiên Teacher hiện tại. Không tự duyệt hoặc gọi API bypass. Chưa có immutable published assessment/assignment/attempt, vì vậy D6 restricted-attempt enforcement **BLOCKED**, không phải PASS. Cần một reviewer Teacher khác được cấp quyền theo Business Rules.
- Document/RAG: upload PDF tổng hợp qua UI/API trả HTTP 201 và tạo Document/version bền vững. One-shot Document worker hoàn tất nhưng downstream AI ingestion trả HTTP 422 `AI_REQUEST_REJECTED`; document chuyển FAILED, không có serving index. Không có paid inference. Upload/recording **PASS giới hạn**; indexing, Tutor, citation/source mapping và revocation **BLOCKED/NOT RUN** do provider/corpus identity/assets chưa được owner chấp thuận và external AI tắt.
- Analytics mở rộng **BLOCKED**: Teacher live adapter/backend projection còn thiếu, chưa xác định đủ semantics/denominator privacy để đánh giá cohort. Không tự đặt policy.
- Student thứ hai/cross-class isolation **BLOCKED/NOT RUN**: chỉ một Student demo active và một lớp đã được thiết lập; tài khoản thứ hai chưa active.
- Notification dispatch trả HTTP 503 trong năm request đã quan sát trước đó. Inbox nhận notification từ Assignment/result ở luồng trước, nhưng lần này không xác định được nguyên nhân 503; durable dispatch/retry/dedup/fencing vẫn **PARTIAL**, không tuyên bố reliability acceptance.

Hai lỗi PostgreSQL 16 được tái hiện/sửa trong worktree:

1. `services/ai/app/runtime/openrouter_budget.py`: `_PostgresCursor` chưa iterable, khiến luồng đọc aggregate/ledger PostgreSQL lỗi. Đã bổ sung iterator chuẩn; trên PostgreSQL **16.16** chạy `services/ai/tests/test_postgres.py`: **11 passed, 0 skipped**.
2. `services/core/app/modules/identity/models.py`: `CredentialDelivery.available_at` chỉ có server-side `now()`, có thể nằm vài mili giây sau application UTC clock và làm lần gửi credential đầu bị trì hoãn ngoài ý muốn. Thêm Python UTC default, giữ nguyên server default; không đổi schema. Trên PostgreSQL **16.16** chạy `services/core/tests/identity/test_router.py`: **28 passed, 0 skipped**.

Các kiểm thử PG16 theo module Core đã chạy trước đó trên cùng cluster cô lập đạt **258 passed, 1 skipped**; đây là tập module được nhắm mục tiêu, không phải full Core suite. Document PostgreSQL schema/role module đạt **14/14**. AI/Core reruns nêu trên là bằng chứng trực tiếp sau source fixes. PostgreSQL 16.16 là local loopback test cluster, không phải Neon acceptance. Ruff trên hai Python files đã sửa và `git diff --check` **PASS**.

Database-only backup/restore smoke trước đó trên PG16 kiểm tra được hai synthetic rows sau restore; không chứng minh full-service, GCS/file, point-in-time hoặc recovery-time acceptance. Không có backup/restore campaign đầy đủ, 2–3 CCU/load/SLO hoặc worker restart/fencing campaign.

### Spend và trạng thái MVP

Sau xác minh lại trong Cloud Console, màn hình budget hiển thị Cloud Run spend cap **₫6.750/tháng**, mức dùng khoảng **₫3.032,31**; project budget hiển thị **$2/tháng**, mức dùng **₫20,36 / ₫53.870** sau dòng savings. Console cảnh báo dữ liệu chi phí có thể trễ đến 24 giờ; các con số là snapshot giao diện, không phải final invoice. Budget project không có hard spend cap (status “Not applicable”); chỉ Cloud Run cap ở trạng thái Configured. Không thay đổi billing/budget, không paid inference.

Đã đưa Gateway ingress từ `all` về `internal` sau UI test và xác minh endpoint công khai trả HTTP **404**, ingress và ingress-status đều `internal`. Cả năm Cloud Tasks queues PAUSED và cả năm reconciliation schedules PAUSED; AI revision có `AI_EXTERNAL_PROVIDER_APPROVED=false`, `LLAMA_MODE=disabled`. MVP **OFF đã xác minh**. Không thay đổi Production.

### Acceptance matrix delta

| Gate | Trạng thái | Bằng chứng / blocker |
|---|---|---|
| AI PostgreSQL ledger | PASS (targeted) | PostgreSQL 16.16, `test_postgres.py`: 11 passed. |
| Core credential delivery | PASS (targeted) | PostgreSQL 16.16, `test_router.py`: 28 passed. |
| D6 restricted attempt | BLOCKED | Assessment đang chờ reviewer khác phê duyệt/công bố; chưa có attempt fixture. |
| Document upload | PASS giới hạn | Synthetic upload 201, Document/version được tạo; không chứng minh indexing. |
| Document indexing/Tutor/citations/revocation | BLOCKED/NOT RUN | AI ingestion 422; provider/corpus identity/assets chưa được chấp thuận; không paid request. |
| Analytics mở rộng | BLOCKED | Adapter/projection và privacy semantics còn thiếu. |
| Student thứ hai/cross-class | BLOCKED/NOT RUN | Chưa có Student thứ hai active và lớp thứ hai. |
| Notification 503 recovery/dedup/fencing | PARTIAL | Năm HTTP 503 quan sát được nhưng nguyên nhân chưa được xác định; delivery smoke trước đó không chứng minh atomicity. |
| PG16 service suites | PARTIAL | Các module targeted chạy; Core không phải full suite, không thay thế runtime production-like acceptance. |
| Full backup/restore, worker restart/fencing, 2–3 CCU | NOT RUN | Chưa chạy campaign tương ứng. |
| Billing | PARTIAL | Chỉ snapshot Cloud Console; dữ liệu có độ trễ, chưa có final invoice. |
| MVP OFF | PASS | Gateway internal/HTTP 404; queues và schedules PAUSED; AI external off. |

Verdict: **MVP NOT READY / NOT READY FOR MAIN MERGE**. Các blocker còn lại cần reviewer Teacher để duyệt đề D6, AI/Document owner approval cho provider/corpus contract, hoàn thiện analytics adapter/privacy semantics, kích hoạt Student thử nghiệm thứ hai, xử lý/quan sát Notification 503, cùng full restore/reliability/load/runtime acceptance. Local PostgreSQL 16.16 cluster đã dừng sau khi lưu test counts; một số binary/data artifacts bị ignore trong `.testing/` còn giữ lại do thao tác dọn đệ quy bị môi trường từ chối. Không còn PostgreSQL test process chạy nền; artifacts này không được đưa vào commit.

### 29. Cập nhật lựa chọn AI provider (2026-12-07)

Theo chỉ đạo mới nhất của Technical Lead, LLM, embedding, reranking và OCR đều dùng chung một OpenRouter key và shared PostgreSQL budget ledger. OCR baseline là `mistralai/mistral-small-3.2-24b-instruct`, provider host pin `DeepInfra`; không dùng OpenAI key hoặc Google Document AI cho OCR. Adapter gửi từng trang ảnh, yêu cầu JSON word boxes rồi chuyển sang hOCR/TSV; baseline rates là $0.06/M input và $0.16/M output. Usage ngoài bound giữ reservation và khiến ledger fail closed để reconciliation. Model/provider selection cuối cùng chờ benchmark; OpenRouter provider fallback bị tắt.

Đây mới là cấu hình/adapter và test mock; targeted OCR, AI-budget, embedding/reranking và provisioning suites **111 passed**, Ruff và `git diff --check` PASS. Sau đó có một controlled OpenRouter OCR request để xác minh route/contract; xem kết quả và UNKNOWN ledger tại Section 29. Không kích hoạt indexing/corpus re-index trước khi AI owner xác nhận OCR/canonical/source mapping và embedding identity; giữ nguyên last-known-good corpus. Tài khoản OpenRouter và shared API key không được in vào log hoặc báo cáo.

## 29. OCR/VLM benchmark and independent runtime gates (2026-12-07)

### Model and cost preflight

OpenRouter public model catalog and endpoint metadata confirmed exact IDs, image input, JSON Schema/structured-output support, request `max_tokens`, active provider route status (`status=0`) and current route pricing. Availability/uptime is a point-in-time observation, not an SLA.

| Candidate | Exact model ID | Pinned active host | Input / output per 1M tokens | Image + structured output |
|---|---|---|---:|---|
| DeepSeek V4.1 Flash (1017) | `deepseek/deepseek-v4.1-flash-1017` | Ambient | $0.045 / $0.25 | Yes |
| Qwen 3.8 Flash | `qwen/qwen3.8-flash` | Alibaba | $0.15 / $0.47 | Yes |
| Ling 3.0 Flash VL | `inclusionai/ling-3.0-flash-vl` | DeepInfra | $0.06 / $0.18 | Yes |
| Mistral Small 3.2 baseline | `mistralai/mistral-small-3.2-24b-instruct` | DeepInfra (standard route) | $0.075 / $0.20 | Yes |

The planned common set contains 10 synthetic pages: Vietnamese text, math formula, table, standalone scan, scanned mixed-PDF page, columns, figure, rotated PDF, multipage page 20, and a synthetic slide. With provider routing pinned (`provider.only`, `allow_fallbacks=false`), 20,000 input / 3,072 output token reservations, and the configured one-request-per-minute local limit, the calculated worst-case spend for all 40 calls is **$0.0955632**, below the **$0.10** benchmark cap.

### Actual inference result and blocker

The first request, DeepSeek V4.1 Flash 1017 through Ambient, returned an HTTP 200 response that failed the adapter's response identity/usage contract. OpenRouter Activity confirmed one request for that model and 3.78K total tokens. The key usage delta was `$0.00079995`; the pinned Ambient rates were $0.045/M input and $0.25/M output, with a 3,072-token completion cap. Those provider signals uniquely reconcile to 710 prompt + 3,072 completion tokens and `$0.00079995`. The UNKNOWN reservation was reconciled through `OpenRouterBudget.reconcile_unknown` with the Activity dashboard, key usage delta and pinned route as operator evidence; no reset or bypass was used. The benchmark was then canceled per Technical Lead, with no candidate selection.

### Mistral 3-page OCR smoke

`mistralai/mistral-small-3.2-24b-instruct` was called through OpenRouter, provider pinned to DeepInfra, on Vietnamese, formula and scan fixtures. All 3 replies passed strict JSON validation and produced page-bounded hOCR boxes. OpenRouter generation records verified costs of `$0.000331275`, `$0.000285275` and `$0.000252875` (sum `$0.000869425`), and standard-route rates $0.075/M input + $0.20/M output. Initial token-estimated settlements undercounted provider cost; all three SETTLED rows were corrected using `OpenRouterBudget.reconcile_settled_cost` with their generation IDs and provider token/cost evidence. The shared ledger now matches provider key usage **$0.001669375** and is unhalted.

CER is **NOT ACCEPTED**: the one-off scorer supplied incomplete expected text for the Vietnamese and formula pages, and OpenRouter's generation-content endpoint returned 404, so those outputs cannot be recalculated. Do not claim formula/table accuracy from this smoke; no table was included. The adapter now settles using OpenRouter `usage.cost`, captures `X-Generation-Id`, and still fails closed when usage or price is unavailable. Updated targeted OCR/AI-budget/provisioning tests: **115 passed**, Ruff and `git diff --check` PASS.

Catalog references: [DeepSeek V4.1 Flash 1017](https://openrouter.ai/deepseek/deepseek-v4.1-flash-1017), [Qwen 3.8 Flash](https://openrouter.ai/qwen/qwen3.8-flash), [Ling 3.0 Flash VL](https://openrouter.ai/inclusionai/ling-3.0-flash-vl), [Mistral Small 3.2](https://openrouter.ai/mistralai/mistral-small-3.2-24b-instruct). These support the model-level modality/parameter checks; endpoint routes and prices above were verified directly from OpenRouter endpoint metadata on 2026-12-07.

### Independent acceptance evidence

- Isolated local PostgreSQL **16.16** targeted tests: Core notification/PostgreSQL **17 passed**, Document schema/role safety **14 passed**, AI PostgreSQL **11 passed**. These are the named suites only, not the entire prior set of PostgreSQL-skipped tests.
- Analytics live aggregate adapter: frontend targeted tests **5 passed**, `npm run typecheck` and `npm run check:boundaries` passed. This is implementation/mock evidence; live Cloud Run authorization/read-model acceptance remains **PARTIAL / NOT RUN**.
- The earlier local PostgreSQL 16 cluster was preserved; temporary clusters created for this verification were stopped and removed. Existing ignored `.testing` database artifacts were not deleted.

### Remaining Phase 6 gates

AI OCR benchmark/model choice and RAG real inference are **BLOCKED** by the UNKNOWN ledger reservation and absent quality evidence. Document upload→scan→index→Tutor/citation/revocation, D6 and cross-class isolation, Notification 503/recovery, full backup/restore, worker restart/fencing, and 2–3 CCU remain **NOT RUN** or blocked by the existing owner/test-account gates. No service was deployed or switched ON in this update; retain MVP OFF. Verdict remains **NOT READY FOR MAIN MERGE**.

MVP-OFF verification after the tests: Cloud Run Gateway ingress `internal`; all 5 Cloud Tasks queues and all 5 reconciliation schedules `PAUSED`; 0 active Cloud Run Job executions; deployed AI flags `AI_EXTERNAL_PROVIDER_APPROVED=false`, `LLAMA_MODE=disabled`, `AI_OCR_BACKEND=disabled`. No deployment or cloud-setting change was made.

## 28. Phase 6 critical-path continuation (2026-12-07)

### Document → AI ingestion and indexing

Preflight `fetch` và `pull --ff-only` trên `integration/team-consolidation` xác nhận HEAD `a22156b92f427934d87843423089984e59a0b722`; local and origin matched. Hai source fixes đã được push (`d36970a` Document idempotency mapping, `96a9257` Notification diagnostics), sau đó thêm hai reusable Cloud Build manifests (`cd29ba7`, `209d9f0`). Regression Python 3.12 trong lượt trước commit: Document AI-client/worker **19 passed**, Notification inbox API **10 passed**, Ruff và `git diff --check` PASS.

- Root cause DOC 422 được xác minh bằng code: Document gửi khóa nội bộ `document-ingestion:...`, nhưng AI chỉ chấp nhận UUID `Idempotency-Key == local_job_id`. HTTP adapter hiện giữ khóa dedupe nội bộ Document và gửi UUID job ổn định qua service boundary.
- Build bằng root context 12.4 MiB. Image cơ sở Document (`sha256:14e323...`) không phải runtime Cloud Run image; lần deploy đầu tạo revision không Ready vì thiếu thư mục writable `/var/lib/clamav`. Traffic vẫn giữ ở revision cũ. Dùng đúng `Dockerfile.cloudrun` overlay với on-demand scanner: Document revision `lumi-mvp-document-00009-dp9` Ready, image `sha256:b53c93...`; Document worker job được cập nhật cùng image. Notification build SUCCESS (`sha256:e6c471...`) và revision `lumi-mvp-notification-00004-6gb` đang phục vụ. Không đổi AI config hay mở task queues.
- Qua UI chính thức, retry synthetic PDF sau khi deploy: Document worker log xác nhận POST AI ingestion **202** và `remote_status=ACCEPTED`; bước GET status về sau **200**. AI worker chạy thủ công khi provider external vẫn false/LLM disabled; Document nhận trạng thái FAILED với `INDEXING_NOT_READY`. Theo `process_next_ingestion_job`, code này chỉ được ghi sau khi source được fetch/parse và `build_and_publish_version` trả `skipped_unconfigured`. `AI_INDEX_ROOT` được đặt nhưng không có embedding model path/identity và `AI_EMBEDDING_BACKEND` vẫn mặc định local; external embedding endpoint/model/credentials chưa cấu hình. Vì vậy lỗi 422 đã đóng ở mức contract, còn indexing/Tutor/citation **BLOCKED** vì embedding/corpus gate. Không có paid request.
- Một lần thử ban đầu chạy AI worker trước khi Document lưu được receipt; nó nhận file endpoint 404 do job-scoped authorization. Không tính lần đó là source-read acceptance. Retry sau đúng thứ tự đã đi tới builder và cho thấy blocker cấu hình nêu trên.

### Notification, privacy and runtime gates

- Năm HTTP 503 lịch sử vẫn chưa có nguyên nhân xác nhận. Trace `6c9a8bff89d70331a79d1f6f3beabb2e` chỉ có request access log; Cloud Tasks audit details không có. Revision mới ghi an toàn `event_id`, `request_id`, trace ID, exception type và provider code đã lọc; test bảo đảm không ghi exception message/payload. Chưa tái tạo thêm event 503 ở runtime, nên reliability/dedup/recovery **PARTIAL**, không coi đã đóng.
- Analytics mở rộng tiếp tục **BLOCKED**: FRS-LI đang PROPOSED/design review; privacy threshold, roster denominator/history và row visibility chưa được chấp thuận. D6 vẫn chờ Teacher reviewer thứ hai; chưa tạo assessment attempt. Cross-class/2–3 CCU vẫn chờ Student demo thứ hai active và lớp thứ hai.
- PostgreSQL 16.16 targeted results trước đó giữ nguyên: AI `test_postgres.py` **11/11**, Core identity router **28/28**, Document schema/role **14/14**; đây không phải full cross-service PG suite. Synthetic database-only backup/restore đã đối chiếu 2 dòng; service/GCS restore, restart/fencing concurrency và production-like backup acceptance **NOT RUN** trong lượt này.

### Provider approval package và cost state

Một gói quyết định duy nhất cho AI owner/TL: (1) giữ LLM đã chấp thuận OpenRouter `openai/gpt-5.5` + `openai/flex`, không fallback; (2) chọn giữa giữ identity BGE-M3 1024 chiều bằng một API host đã xác minh, hoặc chấp thuận OpenAI `text-embedding-3-small` và versioned re-index (không tự đổi corpus); (3) chấp thuận Cohere `rerank-v5.0-fast` và adapter riêng, hoặc giữ rerank OFF; (4) chấp thuận Google Document AI Enterprise OCR `pretrained-ocr-v2.1-2024-08-07`, page cap và JSON→hOCR/TSV converter, hoặc giữ OCR OFF. Giá tham khảo hiện tại: GPT-5.5 Flex **$2.50/$15 trên 1M input/output tokens** ([OpenRouter model page](https://openrouter.ai/openai/gpt-5.5-20260423/api)); OpenAI embedding **$0.02/1M tokens** và dimension có thể cấu hình ([model/pricing](https://developers.openai.com/api/docs/models/text-embedding-3-small), [API dimensions](https://developers.openai.com/api/reference/resources/embeddings/methods/create)); Cohere Rerank 5 Fast **$0.02/1M tokens** ([Cohere](https://cohere.com/blog/rerank-5)); Enterprise OCR **$1.50/1,000 pages** ([Google Cloud](https://cloud.google.com/products/document-ai/pricing)). Đây là list prices, không phải actual quota/credit estimate.

OpenRouter UI cho thấy key hiện tại **unlimited**, usage `$0`; workspace báo **No limit set**. Trang Credits không cung cấp balance hoặc auto-recharge state, nên account-level cap, prepaid balance và auto-recharge **UNVERIFIED**; không gọi inference. GCP CLI xác nhận project còn billing-enabled nhưng `billingbudgets.googleapis.com` trả `SERVICE_DISABLED`/thiếu quota project, vì vậy không có actual post-build spend số mới. Snapshot Cloud Console trước đây: project budget `$2/tháng`, Cloud Run cap `$0.25/tháng` được cấu hình; project budget là alert, không phải hard cap cho dịch vụ ngoài Cloud Run, và snapshot có thể trễ. Không thay billing, cap hoặc Production.

### Closeout state

Sau test đã đặt Gateway ingress `internal` và xác minh public URL **404**; cả năm queues và năm reconcile schedules PAUSED; không còn running Cloud Run executions. AI external provider vẫn false, LLM disabled. **MVP OFF.** Verdict: **NOT READY / NOT READY FOR MAIN MERGE**. Owner actions còn lại: cung cấp email/activation cho Teacher reviewer thứ hai và Student demo thứ hai; chốt embedding/corpus identity, Cohere/OCR choices, provider-side key spend cap ≤`$2.50` cùng auto-recharge OFF/balance; duyệt FRS-LI privacy semantics. Runtime gates sau owner decisions gồm indexing/Tutor/citation, Notification dispatch diagnostics/dedup, cross-class, full PG16 concurrency/fencing/restart, isolated service+GCS backup/restore và 2–3 CCU.

## 30. Phase 6 runtime continuation after AI-DEP04-R2 (2026-12-07)

### Deployment and configuration

- Web `npm run build` **PASS**; Cloud Build `081226e7-1d1c-4758-ba9f-48f4c1aa5382` succeeded with image `sha256:2c87bb331552b713cdf632c00ef41dde204e7d2755175bc6cffef272e4a5c7a7`. Gateway revision `lumi-mvp-gateway-00006-xxr` serves the analytics adapter sidecar. Core revision `lumi-mvp-core-00008-c8v` now trusts the MVP Gateway origin; a synthetic nonexistent-account login returned `401 UNAUTHENTICATED`, confirming the previous CSRF-origin rejection was corrected.
- AI Cloud Build `bad02b22-5c2d-4325-b800-01423cab81a3` succeeded with image `sha256:ff02d0aacb037765ac0839a1621b8f376da7b4ae81977b0212e5b1f54586edef`. AI revision `00014` loaded the approved shared-OpenRouter configuration and the worker used the same secret mount. Neither Document nor AI queues were resumed and no Cloud Run execution ran. The latest observed AI revision is `lumi-mvp-ai-00016-jrm`, with the external provider, LLM and OCR disabled.
- Mistral OCR config uses OpenRouter `mistralai/mistral-small-3.2-24b-instruct` pinned to DeepInfra, standard route. External pricing is $0.075/M input and $0.20/M output; reservation ceiling is $0.0023192/page; settlement now uses provider `usage.cost`. Provider-confirmed charges for the three synthetic smoke pages were reconciled into the local AI ledger; the remote AI ledger also showed the matching `$0.001669375` spent, `$0` reserved, unhalted.

### Live validation and blockers

The new Gateway login page returned **200**. Initial authentication failed CSRF because Core `PUBLIC_WEB_URL`/`CORS_ORIGINS` still had the prior Gateway origin; after the Core revision update, a synthetic login request reached authentication and returned **401 UNAUTHENTICATED**. A subsequent authorized Teacher session is now established in the MVP UI. Live analytics for the assigned class `Toán 6A-P6-DEMO` returned 2 recorded attempts, 2 published results and an average of 10/10; the page explicitly withholds completion rate because no validated roster/activity denominator exists. This confirms the Teacher route and class-scoped live aggregate for that class only. Document upload/scan, indexing, Tutor citation/revocation, and teacher/student cross-class authorization remain **BLOCKED/NOT RUN**: queues and AI are still OFF. No corpus was activated.

The three Mistral smoke responses were structurally valid with page-bounded source boxes. CER/formula accuracy remains **NOT ACCEPTED** because the one-off scorer used incomplete expected transcripts for the Vietnamese and formula pages, and generation content was not retained. No table was included. PostgreSQL 16.16 targeted suites remain Core **17 passed**, Document **14 passed**, AI **11 passed**; frontend analytics mocks **5 passed**, typecheck, boundary checks and production build **PASS**. These do not substitute for full runtime E2E.

### Final OFF verification

At the latest read-only runtime check, Gateway is `internal`; all five queues and five reconcile schedules are `PAUSED`; there are no active worker executions; AI flags are `AI_EXTERNAL_PROVIDER_APPROVED=false`, `LLAMA_MODE=disabled`, embedding/reranker local and OCR disabled. Provider key usage is **$0.001669375** with **$2.498330625** remaining from the `$2.50` hard limit. GCP actual billing was not queryable because the Billing Budgets API remained unavailable; no billing settings or Production resources changed. MVP is **OFF / NOT READY FOR MAIN MERGE**. Teacher live analytics is now verified for the assigned demo class; Document ingestion/indexing/Tutor, D6/cross-class, notification recovery, restore/fencing and load gates remain open. To run paid Document→Tutor E2E, the operator must first verify billing/quota gates and deliberately switch only the isolated MVP stack ON.

### Follow-on verification after commit `8f00491` (2026-12-07)

- Local budget ledger inspection found four OCR/provider request rows, all `SETTLED`; there is no remaining local `UNKNOWN` reservation. Existing reconciliation used provider evidence and was not reset or bypassed. The OpenRouter adapter/budget regression tests passed **4 + 28**; no paid request was made in this continuation because current provider limit/auto-recharge could not be rechecked.
- Learning D6 policy tests passed **12** and Notification worker retry/lease/fencing tests passed **6** (unit evidence only; no new PostgreSQL persistence or live delivery claim). A Cloud Logging lookup for the historic Notification trace returned no matching entries and does not resolve the prior 503 root cause.
- Direct dashboard navigation to Google Cloud Console was denied by the browser's saved origin permission; OpenRouter remained at sign-in and the user reported they could not open it. No alternate browser, network path or permission bypass was attempted. Thus current GCP actual spend/cap and current OpenRouter key limit/remaining/auto-recharge are **UNVERIFIED** in this continuation. The previously verified OpenRouter hard limit and reconciled usage remain the latest known snapshot, not a current dashboard check.
- No service was switched ON and no deployment was made. Gateway remains `internal`; the five queues and five schedules remain `PAUSED`; deployed AI remains disabled. Mistral live OCR smoke, Document/RAG/Tutor/citation/revocation and the remaining runtime gates were **NOT RUN** in this continuation pending budget evidence and controlled MVP enablement.

## 31. Phase 6 runtime continuation (2026-12-08)

### Budget and controlled execution

- Preflight bắt đầu tại `f1ee4cf36fce2a0386b150a0f70c867071129750`; local branch và `origin/integration/team-consolidation` khớp, working tree sạch. OpenRouter dashboard xác nhận key MVP có hard limit **$2.50**, usage hiển thị **$0.003** (làm tròn), số dư credits **$2.69**. Auto Top-Up chưa được bật: giao diện yêu cầu thêm phương thức thanh toán offline; không thêm phương thức, mua credits hoặc bật nạp tự động. Đây là usage tổng hiện trên key; parity chính xác từng reservation với ledger không được xác minh lại trong lượt này.
- Cloud Console tab được mở nhưng bind để đọc bị timeout; không mở tab khác hoặc thay quyền. Không có lần đọc mới về actual GCP spend. Snapshot đã có trong phiên trước là budget project **$2/tháng** và Cloud Run cap **$0.25/tháng** được cấu hình; budget dự án là cảnh báo, không phải hard cap. Không đổi billing/Production.

### Cloud Tasks diagnostics and ingestion

- Bản `f1ee4cf` chứa phân loại lỗi dispatch theo các mã an toàn cố định và phân biệt source retry với pipeline retry. Python 3.12 targeted tests cho `test_task_dispatch.py`, `test_ingestion_jobs.py`, `test_http.py`: **24 passed**; Ruff trên changed AI source/tests và `git diff --check`: **PASS**.
- Đã thêm binding `roles/iam.serviceAccountUser` tự cấp phạm vi service-account trên năm MVP runtime service accounts để Cloud Tasks OAuth token có quyền `actAs`; không đổi IAM Production. Các reconciliation jobs MVP chạy được, nhưng chưa có bằng chứng kiểm toán `CreateTask` để tuyên bố đầy đủ post-commit dispatch/recovery.
- Cloud Build `f91a54c9-859a-47b4-b816-89a2e6379592` thành công; image AI `sha256:50fa88818d2533b38fbb5233fd12a1df0d3f00999fb982ed22ccd775009ea47d` được deploy lên AI service revision `lumi-mvp-ai-00022-f9c` và các AI worker/reconcile jobs trong project MVP. Manual reconcile `lumi-mvp-ai-reconcile-6kqqb` exit thành công. Không có `ai_task_dispatch_*` event trong execution; AI queue không còn task chờ, do đó lỗi dispatch trước đó không được tái hiện và runtime dispatch diagnostic **PARTIAL**, không tuyên bố đã sửa nguyên nhân.
- AI worker log ghi `ingestion_pipeline_retry` tại `2026-12-08T02:20:30Z`. Các lần Document worker trước đó xác nhận HTTP 202 cho AI ingestion rồi một fixture native nhận `INGESTION_REJECTED`; fixture scan cũng từng bị `ingestion_canonical_quality_rejected`. Chạy cùng fixture native trong local canonical pipeline với `vlm_mode=off` cho `ingestion_pass=true`, `quality_pass=true`, `auto_publish_pass=true`; đây chỉ là local evidence, không chứng minh môi trường Cloud Run giống local. Document/index/Tutor/citation/revocation vẫn **BLOCKED** bởi khác biệt runtime chưa được giải thích; không bypass quality gate hoặc chạy lại inference để ép kết quả.

### Current MVP state and remaining gates

- Script OFF đã được áp dụng trên project MVP. Readback xác nhận Gateway ingress `internal`, cả năm Cloud Tasks queues và năm reconcile Scheduler jobs `PAUSED`, AI flags `LLAMA_MODE=disabled`, `AI_OCR_BACKEND=disabled`, embedding backend `local`; worker executions mới nhất đều hoàn tất và script không tìm thấy execution cần hủy. MVP hiện **OFF**.
- PostgreSQL 16 local data directory có sẵn nhưng các test URL env vars không được provision; host auth chỉ chấp nhận SCRAM và chưa có Testing credential dùng được. Đã không sửa `pg_hba.conf`/hạ auth; lần kiểm tra này **không chạy PostgreSQL integration suite**. Kết quả PG16 mục tiêu trước đó vẫn là evidence riêng, không được tính lại ở lượt này.
- Không phát sinh thay đổi Production. Analytics live cho lớp demo đã được xác nhận ở §30; các gate Document/RAG/Tutor/citation/revocation, D6, Student/cross-class, Notification 503/dedup/recovery, full PostgreSQL 16 persistence/fencing, service/GCS backup-restore và 2–3 CCU còn **PARTIAL/BLOCKED/NOT RUN** như bảng acceptance hiện hành. Kết luận **NOT READY FOR MAIN MERGE**.

## 32. Phase 6 production-readiness continuation (2026-12-09)

### Implemented fixes and verification

- Commit `df71bd0` sửa reconciler Core: query `reconcile_core_outbox()` loại event có `NOTIFICATION_RECONCILIATION_REQUIRED`, cùng invariant với worker claim. Điều này dừng tạo Cloud Tasks no-op cho event đang durable hold; không tự release hold và không giải thích nguyên nhân 503 lịch sử. Regression: Core Notification unit **13 passed**; PostgreSQL 16 test `test_core_reconciler_does_not_dispatch_held_notification` **1 passed** trên Neon Testing.
- Commit `a9e3ecb` thêm safe event phân biệt AppError 503 ở source/download/OCR và index/build/publish: `ingestion_source_dependency_retry` / `ingestion_index_dependency_retry`. Không ghi exception message, prompt, file contents hoặc provider payload. AI `test_ingestion_jobs.py`: **8 passed**.
- Commit `3a2161f` chỉ bổ sung Learning regression tests cho `recover_expired_leases` và stale worker lease-token fencing; không đổi policy/source. Learning `test_ai_integration.py`: **13 passed**.
- Ruff trên changed files và `git diff --check`: **PASS**. Đây là unit/integration evidence, không thay thế Cloud Run runtime E2E.

### PostgreSQL 16 verification

- Neon Testing owner connection xác nhận server major **16**, role có `CREATEDB`, không phải superuser. Core tests dùng fixture tạo/dọn database tạm; không ghi trực tiếp vào database ứng dụng.
- Core notification PostgreSQL suite: **17 passed**; Core administration PostgreSQL suite: **23 passed**. Các Core module khác được chạy tuần tự theo file/process isolation: **101 passed, 1 failed**. Failure là `tests/maintenance/test_database.py::test_actual_cli_seed_report_and_mapping_roundtrip`: child `app.maintenance seed-dev` vượt timeout test cố định 40 giây khi kết nối Neon. Root cause timeout chưa xác định; không tăng timeout hoặc sửa assertion để biến thành PASS. Đây không phải full Core suite PASS.
- Trước đó report §28 ghi Core PG16 segmented **258 passed, 1 skipped** trên local loopback; giữ nguyên là evidence lịch sử/segmented, không nâng thành full-suite PASS. Document 14/14 và AI 11/11 PG16 targeted results tại §30 không được chạy lại vì source tương ứng không đổi.

### Runtime, billing and privacy blockers

- `gcloud billing projects describe` xác nhận billing đang bật cho project MVP; project-scoped Cloud Billing Budgets API trả **403**, vì vậy actual GCP spend hiện tại **UNVERIFIED**. Không thay đổi budget/cap, billing account, Production hay Vercel.
- OpenRouter dashboard snapshot gần nhất (**2026-12-08**): key hard limit **$2.50**, total usage hiển thị **$0.003** (làm tròn), credits **$2.69**; Auto Top-Up chưa active. Không có paid inference chủ động trong continuation ngày 09/12; exact ledger parity sau usage snapshot chưa được kiểm tra lại.
- MVP OFF được đọc lại sau các code commits: Gateway ingress `internal`; 5 queues và 5 reconcile schedules `PAUSED`; AI LLM/OCR disabled, embedding local; latest worker executions đều hoàn tất. Không build/deploy source commits mới, không chạy AI inference, không thay đổi Production.
- Learning D6 implementation/unit coverage không cho thấy source defect, nhưng restricted assessment attempt live chưa chạy. Cross-class runtime vẫn NOT RUN. FRS-LI còn thiếu quyết định row-level visibility/current roster cho teacher, weak-topic threshold/time window/evidence cho recommendations, và Admin school aggregate route/DTO. Không thêm endpoint hoặc tự đặt policy.
- Document ingestion/index/Tutor/citation/revocation và 503 source stage vẫn chưa được xác minh trên image mới; chỉ có local regression evidence. Notification 503 lịch sử chưa root-caused. Backup/restore, runtime fencing/restart, 2–3 CCU, full service PG16 suite, production IAM/secrets/migration/monitoring/rollback và owner release approval tiếp tục **BLOCKED/PARTIAL/NOT RUN**.

### Acceptance matrix delta

| Gate | Status | Evidence / blocker |
|---|---|---|
| MVP OFF / isolation | **PASS (current state only)** | Gateway `internal`; 5 queues + 5 schedules `PAUSED`; AI provider/OCR disabled; latest worker executions complete. |
| Core PostgreSQL 16 | **PARTIAL** | Neon PG16 segmented suites: 17 + 23 + 101 passed, one maintenance CLI timeout; separate hold-filter integration test 1 passed. No full Core suite PASS. |
| Notification durable hold | **PARTIAL** | Reconciler now excludes held rows; 13 unit tests + 1 PG16 regression pass. Historic 503 cause, recipient delivery/dedup/recovery E2E remain unverified. |
| AI ingestion/index/Tutor/citations/revocation | **BLOCKED** | New safe stage diagnostics are source-tested but not deployed; Cloud Run still has prior retry/rejection evidence. No active corpus or live Tutor acceptance. |
| Learning D6 | **PARTIAL** | Policy source/unit evidence exists; no live restricted-attempt E2E. |
| Learning analytics/privacy | **BLOCKED** | FRS-LI row visibility/current roster, recommendation thresholds/time window, and Admin aggregate route/DTO need owner decisions. |
| Cross-class / multiple roles | **NOT RUN** | No current 2-class/2-student live isolation evidence. |
| Backup/restore, worker restart/fencing | **NOT RUN** | Prior database-only smoke is not full service/GCS recovery or runtime fencing acceptance. |
| 2–3 CCU and official load/SLO | **NOT RUN** | No current load evidence. |
| GCP billing / release configuration | **BLOCKED** | MVP project billing enabled; project-scoped Budgets API returned 403; actual current spend unavailable. Production IAM/secrets/migrations/monitoring/rollback review not accepted. |
| Production cutover | **BLOCKED** | Not performed; merge/cutover remains pending final acceptance and explicit release approval. |

### Required owner actions before production decision

1. Provide read-only access to the MVP project-scoped billing/budget view (or grant only the required budget read permission) so current spend and cap can be evidenced; do not broaden runtime IAM.
2. Decide Teacher per-student analytics row visibility/current-roster semantics, recommendation weak-topic threshold/time window/evidence, and whether Admin school aggregation belongs in this API contract.
3. After those gates and runtime E2E pass, review the final release checklist and explicitly approve merge/cutover. No such approval is implied by the implementation authorization.

**Verdict: NOT READY FOR PRODUCTION.** Release/cutover chưa được thực hiện; merge `main` và Production deployment chờ final acceptance cùng phê duyệt release theo ràng buộc hiện hành.

## 33. Phase 6 — cập nhật thực hiện phát hành cuối (2026-12-09)

### Quyết định Analytics và triển khai

- TL decisions FIN-D01, ANA-D01–06, REL-D01 were implemented in Learning/Core/Web contracts. Teacher per-student analytics requires current class `ANALYTICS_VIEW` plus Core `ASSIGNMENT_SUBMIT` for the target Student's ACTIVE roster membership; Student reads self only; Admin cannot access a personal row. Assignment roster history is not mutated or reconstructed; completion remains unavailable without an accepted snapshot schema.
- Recommendations use a rolling 30-day window, separate `PRACTICE` and `OFFICIAL`, count canonical Question IDs once, and require 3 distinct questions per topic/source. For repeated questions, the latest completed attempt is used; the current persisted Grade row carries corrections. Thresholds: `<60` REVIEW, `60–80` REINFORCE, `>80` ADVANCED; under the evidence minimum returns `INSUFFICIENT_DATA` with no score/action.
- Admin school aggregate route is `/api/v1/analytics/school`. Learning asks Core through `POST /internal/v1/analytics/school-class-ids` with dedicated scope `core:analytics:school-class-ids:read`; Core revalidates an ACTIVE Admin and the current school and returns class IDs only. Learning returns counts/average/evidence only, no class IDs or personal data. No schema migration was added: Core head `0014`, Learning head `0003`.
- Targeted Python 3.12 tests: Learning **33 passed**, Core authorization/contract **91 passed**, Service JWT provisioning **34 passed**. Frontend targeted analytics **9 passed**, `npm run check` **310 passed**, production build **PASS**. Ruff and `git diff --check` **PASS**. New analytics tests use SQLite/TestClient and mocked Core; they are not PostgreSQL persistence or live Cloud Run evidence.

### Ngân sách và trạng thái Runtime đã xác minh

- GCP Console được lọc theo project `Lumi MVP SE2026`. Giai đoạn **01–08/12/2026**, tổng chi phí project hiển thị **₫2.591,07 / ₫53.870** (gồm **₫5.880 savings**). Budget project $2 là cảnh báo, không phải hard cap. Theo phê duyệt TL trong phiên này, Cloud Run spend cap riêng cho MVP đã tăng từ **$0,25** lên **$0,50/tháng** (₫13.500); readback hiển thị **₫5.903,10 / ₫13.500** (~**43,7%**). Cap chỉ áp dụng Cloud Run trong project MVP; không thay đổi Production hay project budget. Google lưu ý số liệu có thể trễ tới 24 giờ.
- OpenRouter key limit is **$2.50**, usage **$0.003** rounded, credits **$2.69**, and Auto Top-Up inactive. A read-only query through the AI-owned Testing database confirmed ledger cap **$2.50**, settled spend **$0.002916915**, reserved **$0**, **11 SETTLED**, **0 UNKNOWN**, `halted=false`. No reservation was reset or fabricated and no paid inference was initiated in this continuation.
- Cloud Run remains OFF: Gateway `internal`; all 5 queues and 5 schedules `PAUSED`; AI LLM/OCR disabled and embedding local. After cap approval, isolated temporary source contexts built Core (Cloud Build `6cdf996d-fb0a-4b1e-9e23-7fbbede5dadb`, digest `sha256:f57fb0f601e691d1c02dfcf433f9153bb315e111ef7bc21963f691931b9d4ae0`) and Learning (`1aa582cd-c59f-4000-9514-9d42e179a0c9`, digest `sha256:8560de9a9b2fba6b53ce0c4c21fa64b0e1f2c1aec8dcfd71a633665192328f70`). Deployed revisions are Core `lumi-mvp-core-00009-l72` and Learning `lumi-mvp-learning-00009-c9t`; both `/health/ready` returned `ready` through authenticated Cloud Run proxy. Learning's three analytics routes returned 401 without an application User JWT, confirming auth remains required; authenticated role/data E2E was not run. The run-proxied application paths were not exposed publicly. No post-build billing export was available; Console spend can lag up to 24 hours.

### Ma trận nghiệm thu và blockers phát hành

| Gate | Status | Evidence / blocker |
|---|---|---|
| Student analytics / ACTIVE roster authorization | **PARTIAL** | Source, frontend adapter and targeted tests pass; Core/Learning revisions deployed and Ready. Authenticated Teacher/Student role and roster E2E not run. |
| Recommendations | **PARTIAL** | Rule/privacy contracts implemented and tested locally; no authenticated live student data/result evidence. |
| Admin school aggregate | **PARTIAL** | Narrow Learning-to-Core Service JWT analytics scope configured in MVP Core/Learning revisions; route rejected requests without User JWT (401). Authorized Admin aggregate runtime/privacy E2E not run. |
| AI budget UNKNOWN reconciliation | **PASS (ledger state)** | AI-owned PostgreSQL snapshot has 0 UNKNOWN and all 11 reservations settled; provider/dashboard total is rounded. |
| GCP cost budget | **PARTIAL** | MVP project spend and $0.50 Cloud Run cap read back in Console; project budget remains alert-only and spend data may lag. User-approved cap increase applies only to MVP Cloud Run. |
| Document → OCR → index → Tutor/citation/revocation | **BLOCKED** | AI stage diagnostics are locally tested but not deployed; previous Cloud Run ingestion retry/rejection remains unexplained. |
| D6 live attempt / cross-class multi-role E2E | **NOT RUN** | Policy/authorization unit tests do not replace live multi-user runtime tests. |
| Notification delivery/503 recovery | **PARTIAL** | Durable hold reconciler fix is tested; historical 503 root cause and live recipient dedup/recovery are unverified. |
| PostgreSQL 16 full suite / timeout | **PARTIAL** | Prior segmented evidence remains; Neon segmented run had one 40-second maintenance CLI timeout; no full Core suite PASS. |
| Backup/restore, worker restart/fencing, 2–3 CCU and SLO | **NOT RUN** | No runtime tests were run in this continuation; approved cap headroom does not itself constitute runtime evidence. |
| Production IAM/secrets/migrations/monitoring/rollback and cutover | **BLOCKED** | No Production changes permitted before final release approval. |

Completion denominator vẫn **unavailable** vì schema Assignment roster snapshot chưa tồn tại; không suy đoán snapshot lịch sử hoặc tỷ lệ hoàn thành. Cloud Run cap MVP đã được duyệt ở $0,50/tháng và còn khoảng 56,3% theo snapshot trước khi build; một billing snapshot mới sau build chưa có. Có thể tiếp tục runtime E2E giới hạn trong cap này với theo dõi spend, nhưng project budget $2 chỉ là alert, không phải hard cap.

**Verdict: NOT READY FOR PRODUCTION / no release candidate yet.** Remaining blockers are authenticated Document/RAG and Learning/Notification E2E, PostgreSQL 16 integration/recovery evidence, backup/restore, load/SLO and Production hardening. Production merge/cutover still requires the separately requested final approval.

## 34. Phase 6 final runtime continuation (2026-12-09)

### Changes and verification

- `ExternalEmbedding.encode` now batches by both item count and token ceiling, and the AI index builder sends up to 128 chunks per request. This prevents an accepted corpus from repeatedly spending one request and then failing the shared one-request-per-minute gate on the next batch. For the pinned OpenRouter route `openai/text-embedding-3-small` → `openai`, the adapter accepts the exact upstream native response alias `text-embedding-3-small` while retaining the canonical model/provider in corpus identity and disabling fallback. Other model aliases remain rejected.
- AI ingestion now emits only allowlisted, non-content diagnostics for embedding contract failures and canonical quality rejection categories. It does not log prompts, document text, provider bodies, or credentials. Canonical quality thresholds and publication rules remain unchanged.
- Web document detail now derives the displayed status from the selected version’s latest job. This fixes the observed list/detail inconsistency where the library list showed `FAILED` while the source detail page still showed `PENDING`. Regression test reproduces a stale `PROCESSING` document summary with a confirmed `FAILED` version job.
- Runtime revisions: AI diagnostic image v10 served as `lumi-mvp-ai-00037-pxf` before the OFF revision; the document-status web fix is deployed in Gateway revision `lumi-mvp-gateway-00009-j7k`. OFF subsequently created AI revision `lumi-mvp-ai-00038-mxk` with external providers disabled.
- Targeted Python 3.12 AI/RAG regressions: **53 passed**; Ruff and `git diff --check`: **PASS**. Web `npm run check`: **310 passed**; targeted Document adapter: **7 passed**. PostgreSQL 16.16 local isolated tests: AI **11 passed**, Document **14 passed**, Core segmented DB/security/identity modules **255 passed**. Local synthetic PostgreSQL 16 `pg_dump`/`pg_restore` smoke restored the marker row. These are isolated local evidence, not Cloud backup/restore or a single-process Core suite claim.

### Runtime evidence and acceptance

| Gate | Status | Evidence |
|---|---|---|
| Native Document → AI index | **PARTIAL** | `Phase 6 native RAG fixture` is READY; AI worker logged artifact and generation publication. It is not shared with the demo class. |
| Mistral OCR → canonical/index | **PARTIAL / BLOCKED** | OpenRouter Mistral Small 3.2 inference completed and settled, but the accepted canonical quality gate rejected the scanned fixture (`ingestion_canonical_quality_text_rejected`). No quality threshold was lowered and no OCR version was published. |
| Tutor, citation, revocation | **BLOCKED** | TL approved sharing the READY native fixture with `Toán 6A-P6-DEMO`, but the share was not applied: current Cloud Run cap headroom is too small for further runtime operations. No student Tutor/citation/revocation claim is made. |
| Authenticated analytics | **PARTIAL** | Earlier live Teacher class and Student self analytics remain evidenced for the demo class. Admin aggregate and multi-role privacy E2E were not run in this continuation. |
| D6 / cross-class | **PARTIAL** | D6, practice feedback, analytics and outbox targeted tests: **63 passed**; additional Learning authorization/Core client tests: **5 passed**. Live D6 and multi-class Student isolation were not run. |
| Notification / worker recovery | **PARTIAL** | Live Notification worker completed and `resolve-event` returned HTTP 200; Notification worker/fencing unit tests: **7 passed**. No live duplicate-delivery, 503 recovery or injected restart/fencing test was performed. |
| PostgreSQL 16 | **PARTIAL** | Isolated local PostgreSQL 16.16 evidence above. No full Cloud Testing migration campaign or cross-service atomicity test was run. |
| Backup/restore | **PARTIAL** | Isolated local PostgreSQL marker backup/restore passed. Full service databases, GCS document objects and persistent-volume recovery were not tested. |
| 2–3 CCU / SLO / security | **NOT RUN** | No concurrency, official SLO, full Gateway threat, or Production cutover acceptance evidence. |
| Current GCP billing | **PARTIAL / runtime held** | Cloud Console was read using the already authenticated `authuser=1` account. Project total budget view: **₫3,768.12 / ₫53,870** (includes **₫9,813 savings**; budget is alert-only). MVP Cloud Run cap: **₫13,141.98 / ₫13,500** (~**97.35%**, configured; console warns cost data may lag up to 24 hours). No budget or Production setting was changed. |

### Ledger and OFF state

- AI-owned PostgreSQL ledger: cap **$2.50**, spent **$0.004182995**, reserved **$0**, `halted=false`, provider quota flag remains **false**, local caps remain **1 concurrent / 1 RPM**. Mistral settled spend is **$0.003375825**; embeddings **$0.00000722**; DeepSeek prior spend **$0.00079995**. Two rejected/no-charge reservations were reconciled only after matching provider evidence; no UNKNOWN reservation remains. OpenRouter key limit/auto-recharge settings were last dashboard-verified earlier in this session, not refreshed after the latest request.
- A Mistral HTTP 429 reservation was held UNKNOWN, then reconciled through the supported CLI as `no charge` only after OpenRouter Logs showed no Mistral transaction for that time window. No ledger reset or fail-closed bypass occurred.
- MVP was switched **OFF**: Gateway ingress `internal`; five Cloud Tasks queues and five reconcile schedules `PAUSED`; AI external approval false, LLM disabled, OCR disabled; no active worker executions remained. Production and `main` were not changed.

**Verdict: NOT READY FOR PRODUCTION / NOT READY FOR MAIN MERGE.** TL đã duyệt chia sẻ native fixture, nhưng MVP vẫn OFF vì Cloud Run cap đã dùng khoảng **97.35%** và số liệu có thể trễ; không có dư địa an toàn để bật runtime. OCR canonical quality, Tutor/citation/revocation, authenticated multi-role/cross-class/D6, Notification recovery/dedup, full service/GCS backup-restore, 2–3 CCU/SLO và Production gates remain open. Chỉ tiếp tục runtime khi có headroom sau kỳ reset hoặc quyết định budget mới từ TL.

## 35. Phase 6 runtime closeout delta (2026-12-10)

### Fixes và kiểm thử

- Document grant POST trả 422 vì `GrantCreateRequest.classroom_id` dùng strict UUID validation trong khi HTTP JSON truyền UUID string. DTO chỉ nới parse UUID string hợp lệ; extra fields vẫn bị cấm. Bổ sung route regression và cập nhật OpenAPI snapshot. Python 3.12 Document public API + contract tests: **32 passed**; Ruff và `git diff --check`: **PASS**.
- MVP Document revision `lumi-mvp-document-00011-9kz` ban đầu fail closed với `CoreIdentityConfigurationError` vì live env thiếu `DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS`; bổ sung giá trị 3 giây đã có trong runbook vào ignored Testing config và redeploy. Không thay đổi Business Rules hoặc Production.
- Learning D6 Tutor lock lấy nhầm `assessment_id` làm path `/assignments/{id}`. Web hiện dùng `assignment_id` cho đường dẫn attempt; regression test xác nhận hai ID khác nhau. `npm run check`: **310 passed**, boundary/typecheck **PASS**. Gateway revision `lumi-mvp-gateway-00010-wvd` đã phục vụ bản sửa.
- AI budget CLI giờ chỉ cho phép reconcile request limits khi đang ở `bounded-real`, billing safety được xác nhận và có provider quota verification hoặc explicit local-rate approval; local path còn yêu cầu `AI_OPENROUTER_LOCAL_RATE_LIMITS_ENFORCED=true`. Không sửa spend, reservation history hoặc cap. AI CLI tests: **4 passed**; Ruff và diff check **PASS**.

### Runtime evidence và giới hạn

- Teacher đăng nhập qua Gateway; lớp `Toán 6A-P6-DEMO` có 1 Student ACTIVE. Document fixture tổng hợp v1 được cấp quyền qua UI; grant hiển thị v1. Student thấy đúng tài liệu lớp; Document download API trả **200**. OpenRouter key hard cap đọc được **$2.50**, usage hiển thị **$0.004** (làm tròn), prepaid balance **$2.69**; Credits page chỉ yêu cầu “Add a payment method” để bật Auto Top-Up nên Auto Top-Up hiện không hoạt động.
- D6 active attempt link đã trỏ đúng assignment. Student mở `D6-P6-SMOKE`, lưu 1/1 câu qua UI và nhận receipt sau khi submit; Tutor lock được gỡ khi Learning xác nhận attempt đã kết thúc. Đây là một demo attempt E2E, không phải D6 multi-user/cross-class acceptance.
- Tutor request đầu tạo conversation nhưng không gửi message. Request tiếp theo tới AI trả HTTP **200**; Document source revalidation trả **200** và embedding được tính **$0.00000076**. Message kết thúc `FAILED`, không có LLM result hoặc citation; ledger không ghi `UNKNOWN` reservation và không có LLM charge. Điều tra xác nhận cấu hình cũ dùng shared limit **1 request/phút** trong khi một lượt Tutor cần embedding, reranking và generation. Theo cơ chế reconciler hiện có, cùng AI cap **$2.50** và concurrency **1**, local limits được nâng lên **3 RPM / 30k TPM**, các modality RPM được đồng bộ; provider rate limits vẫn **chưa xác minh** và `provider_quota_verified=false`. AI API revision `lumi-mvp-ai-00041-224` và worker job đã nhận cấu hình; chưa retest inference sau deploy vì Computer Use debugger của Brave bị unattached. Không gửi retry thêm, không bật model fallback.
- AI ledger read-only sau request: cap **$2.50**, spent **$0.004183755**, reserved **$0**, halted **false**, **32 SETTLED / 2 REJECTED / 0 UNKNOWN**. Không reset ledger. One embed charge được giữ nguyên.
- Revoke fixture grant chưa được thực hiện: action-time confirmation đã được yêu cầu cho thay đổi quyền nhưng chưa nhận câu trả lời; Browser helper cũng không còn gắn debugger. Grant còn hiệu lực đến khi thao tác thu hồi qua UI/API được xác nhận và xác minh.
- Cloud Billing Console snapshot gần nhất trước các build/deploy cuối là **₫13,141.98 / ₫40,500** (~32.45%) cho Cloud Run cap $1.50; budget project **₫3,768.12 / ₫53,870** là alert-only. Số liệu billing có thể trễ 24 giờ; không có readback mới sau các build/deploy nên chi phí GCP hiện tại **PARTIAL/UNVERIFIED**.
- MVP đã được chuyển **OFF** sau runtime: Gateway ingress `internal`, 5 Cloud Tasks queues và 5 reconciliation schedulers đều `PAUSED`, AI `LLAMA_MODE=disabled`, external approval `false`, OCR `disabled`; không có worker execution nào cần hủy. Production và `main` không bị thay đổi.

### Acceptance delta

| Gate | Trạng thái | Bằng chứng / việc còn lại |
|---|---|---|
| Document grant và Student class source access | **PARTIAL** | Grant v1 qua UI và tải tài liệu HTTP 200; chưa kiểm thử cross-class hoặc thu hồi quyền. |
| D6 attempt route/save/submission | **PARTIAL** | Đã sửa assignment identity; một test attempt 1/1 lưu và submit có receipt. Không đại diện policy matrix/cross-class acceptance. |
| Tutor, grounded LLM, citation | **BLOCKED** | AI message failed ở shared request-limit cũ; sau đổi local cap chưa retest do Browser debugger không gắn. Không có grounded answer/citation evidence. |
| Mistral OCR | **PARTIAL/BLOCKED** | Canonical quality rejection trước đó vẫn còn; không hạ threshold, không gọi thêm inference trong lượt này. |
| AI spend/ledger safety | **PARTIAL** | Ledger cap/spend/reservations xác minh read-only; provider RPM/TPM chưa xác minh; Auto Top-Up không hoạt động; key cap $2.50. |
| Teacher/Student/Admin analytics và privacy | **PARTIAL** | Trước đây có local/source evidence; live role matrix và Admin aggregate chưa chạy lại trong lượt này. |
| Cross-class isolation | **NOT RUN** | Chưa có live second-class/second-student attempt trong lượt này. |
| Notification delivery/dedup/recovery | **PARTIAL** | Không có runtime retest; worker/recovery/root cause trước đó còn mở. |
| PostgreSQL 16, fencing/restart, backup/restore | **PARTIAL/NOT RUN** | Chỉ giữ bằng chứng local/segmented đã có; không chạy lại cloud acceptance. |
| 2–3 CCU / SLO | **NOT RUN** | Chưa chạy load test. |
| GCP spend sau build và Production config/rollback | **PARTIAL/BLOCKED** | Billing readback cũ; không có Production hardening/cutover evidence. |
| MVP OFF | **PASS (current state only)** | Internal ingress, 5 queues/5 schedules PAUSED, AI external disabled, 0 active worker executions. |

**Commits:** `f17da11` Document UUID request fix; `d151239` D6 assignment link fix; `9b30617` bounded local-rate reconciliation CLI. Tất cả đã push lên `integration/team-consolidation`. Báo cáo tổng hợp được cập nhật tiếp trong commit kế tiếp.

**Verdict: NOT READY FOR PRODUCTION / NOT READY FOR MAIN MERGE.** Còn thiếu Tutor grounded response/citation, revoke verification, OCR quality path hoặc supported-format announcement, Notification runtime reliability, analytics/privacy runtime, cross-class, PostgreSQL 16/cloud recovery, backup/restore, 2–3 CCU/SLO, billing refresh và Production checklist. Production cutover chưa được phê duyệt hoặc thực hiện.

## 36. Phase 6 tiếp tục nghiệm thu Tutor và giới hạn OCR V1 (2026-12-10)

Cập nhật này thay thế trạng thái runtime hiện hành tương ứng tại §35; acceptance còn thiếu không được nâng thành PASS.

### Sửa lỗi, triển khai và kiểm thử

- Root cause làm mất telemetry Tutor là `RedactionFilter` chỉ cho phép event cố định trong `SAFE_EVENTS`; logger chẩn đoán mới trước đó bị loại bỏ. AI streaming nay kết thúc exception ngoài dự kiến thành message `FAILED` có kiểm soát và ghi một event cố định theo stage (`generation`, `enrichment`, `reauthorization`, `persistence`, `projection` hoặc `canonical_cache`). Không ghi exception text, prompt, citation hay credential. Regression xác minh status cuối, stage event được allowlist và không lộ exception text.
- Regression AI/RAG trên Python 3.12: **59 passed** (canonical/OpenAI-compatible, Document client, indexing/runtime, Tutor advanced và Postgres streaming-failure test); riêng regression filter + streaming failure chạy lại **2 passed**. PostgreSQL test dùng disposable PostgreSQL **16.16** loopback cluster; cluster/log tạm đã được dừng và dọn. Ruff trên AI source/tests và `git diff --check`: **PASS**.
- AI diagnostic image triển khai ở revision `lumi-mvp-ai-00048-4g8`, Ready. Sau đó MVP OFF tạo AI revision `lumi-mvp-ai-00049-5kl`, Ready; `LLAMA_MODE=disabled`, external provider approval `false`, OCR `disabled`.
- OCR quality gate trước đó vẫn không đạt. Không giảm gate/model; Web hiển thị giới hạn PDF scan-only V1 ở upload và upload phiên bản mới. Web image SHA `sha256:328dd05823eba2570448ad7876d04a20ff52f3c9c1609892c5b77cfbc682ce0b` build thành công và được deploy ở Gateway revision `lumi-mvp-gateway-00011-t2n`. `npm run check`: **310 passed**, typecheck và boundary checks PASS.

### Tutor, grant và chi phí

- Một lượt Tutor đã gọi external LLM nhưng kết thúc `FAILED`, không có answer/citation trong UI. Lượt đó xảy ra trên revision trước bản sửa allowlist; sau khi triển khai revision 48 chưa có lượt retest, do grant được thu hồi sau lần test được duyệt. Vì vậy stage chẩn đoán mới **chưa được xác minh bằng runtime inference**; Tutor grounded response/citation vẫn **BLOCKED**.
- Document detail ban đầu cho thấy fixture v1 đã có grant cho `Toán 6A-P6-DEMO`, dù trang thư viện tổng hợp hiển thị “Chưa chia sẻ”. Sau lượt test, Teacher UI xác nhận thu hồi thành công và hiển thị “Tài liệu này chưa được chia sẻ cho lớp nào”. Không sửa DB trực tiếp.
- AI PostgreSQL ledger read-only: cap **$2.50**, settled spend **$0.018780075**, reserved **$0**, halted `false`, **47 SETTLED / 2 REJECTED / 0 UNKNOWN**. `provider_quota_verified=false`; ledger safety không bị bypass. OpenRouter dashboard và GCP billing không được refresh sau các build/deploy cuối; chi phí GCP hiện thời **UNVERIFIED**, billing có thể trễ.
- Notification HTTP 503 lịch sử có 7 request tới `/internal/v1/events` trong batch lúc `2026-12-09 13:17Z`; Cloud Run chỉ ghi request 503 và bắt đầu instance mới, readiness xuất hiện khoảng 7 giây sau. Không có application correlation/error event để kết luận root cause hoặc chứng minh delivery/retry đã hoàn tất; không ghi nhận đây là PASS hay data loss. Gate dedup/recovery tiếp tục **PARTIAL**.

### OFF state và acceptance delta

| Gate | Trạng thái | Bằng chứng / việc còn lại |
|---|---|---|
| Tutor answer, grounding, citation | **BLOCKED** | Inference thật chưa hoàn tất; revision có stage diagnostics mới chưa được retest. |
| Document grant/revocation | **PARTIAL** | Grant v1 của lớp demo đã được thu hồi qua Teacher UI; chưa có Tutor citation/revocation round-trip đạt. |
| OCR scan-only | **PARTIAL (disabled for V1)** | Backend OCR disabled, UI nêu PDF scan-only chưa hỗ trợ; native text extraction vẫn dùng. Canonical quality của Mistral chưa đạt. |
| Notification 503/delivery/dedup | **PARTIAL** | Log cho thấy startup/cold-start trùng batch 503 nhưng chưa đủ bằng chứng xác định delivery outcome. |
| AI budget ledger | **PARTIAL** | Cap/spend/reservation snapshot trong DB đạt giới hạn; provider quota chưa xác minh, dashboard/billing không refresh sau build. |
| D6, analytics privacy, cross-class, PG16/runtime recovery, backup/restore, 2–3 CCU/SLO | **PARTIAL / NOT RUN** | Không có test mới cho các gate này; giữ nguyên evidence/trạng thái trước đó. |
| MVP OFF | **PASS (trạng thái hiện tại)** | Gateway ingress `internal`; 5 queues và 5 reconciliation schedules `PAUSED`; AI revision 49 Ready, LLM/external approval/OCR disabled; không có worker execution cần hủy. |
| Production IAM/secrets/migrations/rollback/cutover | **BLOCKED** | Production không bị thay đổi; chưa có approval cutover. |

**Verdict: NOT READY FOR PRODUCTION / NOT READY FOR MAIN MERGE.** Còn blocker thực tế ở Tutor/citation, Notification delivery evidence, analytics/cross-class, runtime database/recovery, backup/restore, 2–3 CCU, billing refresh và Production release gates. Revision 48 cần một retest Tutor được cấp quyền có thời hạn; hiện fixture đã thu hồi và MVP OFF.

## 37. Phase 6 sửa lỗi Grant UI và Notification 503 replay (2026-12-12)

Cập nhật này bổ sung hai root-cause fixes cục bộ đã kiểm thử khi MVP đang **OFF** và chưa có xác nhận cấp lại grant mới cho live Tutor retest. Không bật MVP, không build/deploy image mới, không gọi paid inference và không thay đổi Production hay `main`.

### Root causes và sửa lỗi

1. **Teacher Library UI lệch trạng thái chia sẻ (`Chưa chia sẻ` dù detail có grant active):**
   - Root cause: `apps/web/src/lib/data/live-document.ts` tải `t.library` bằng `mapDocumentRead(..., undefined)` mà không đọc `/api/v1/documents/{documentId}/grants`, khiến `sharedClassCount` luôn là `undefined` và `TeacherLibraryView` luôn hiển thị “Chưa chia sẻ”.
   - Sửa: `t.library` nay gọi song song `mappedGrants` cho từng tài liệu `ACTIVE` thuộc sở hữu giáo viên, chỉ đếm các grant chưa bị thu hồi (`revoked_at == null`) vào `sharedClassCount` và `sharedClasses`.
   - Kiểm thử: `apps/web/tests/live-document-adapter.test.ts` bổ sung regression xác minh active grant vs revoked grant; `npm run check` (`check:boundaries`, `typecheck`, `tests/*.test.ts`): **311 passed, 0 failed**. Chưa build/deploy Web image mới lên MVP Gateway.

2. **Notification HTTP 503 hàng loạt tại `/internal/v1/events` (`2026-12-09T13:17:40Z`):**
   - Root cause xác minh từ Cloud Run logs của `lumi-mvp-notification`: sau nhóm cold-start 503 lúc `13:17:30Z–31Z` (instance khởi động xong lúc `13:17:37Z`), cả 7 request retry lúc `13:17:40Z` đều ghi `Notification event dispatch unconfirmed ... cause_type=AlreadyExists provider_code=CONFLICT` rồi trả HTTP 503; khoảng 1 giờ sau (`14:17:45Z`), 7 lượt `lumi-mvp-notification-worker` chạy và thoát mã `0`. Trong `services/notification/src/notification_service/internal_api.py`, `accept_event` gọi `dispatch_notification(body.event_id)` (`attempt=0`) một cách vô điều kiện kể cả khi replay sự kiện có `NotificationJob` đã `COMPLETED`, `FAILED` hoặc đang giữ lease hợp lệ (`PROCESSING` với `lease_until > now`), gây trùng tên task tất định trong cửa sổ deduplication của Cloud Tasks (`AlreadyExists` / `CONFLICT`).
   - Sửa: `accept_event` kiểm tra trạng thái `NotificationJob` hiện có trên cả nhánh đọc có khóa và nhánh race `IntegrityError`; nếu job đã `COMPLETED`, `FAILED` hoặc đang `PROCESSING` còn hạn lease thì trả `202 EventAccepted` mà không gọi lại `dispatch_notification`. Các job `PENDING` hoặc hết hạn lease vẫn giữ nguyên cơ chế fail-closed re-dispatch.
   - Kiểm thử: bổ sung regression trong `services/notification/tests/test_inbox_api.py`; toàn bộ Notification suite (Python 3.12.16) đạt **23 passed** (bao gồm 7 test worker fencing/lease recovery/dedup trong `test_worker.py` và `test_worker_once.py`), `packages/service-auth` **9 passed, 2 skipped**; Ruff trên các file Notification thay đổi **PASS**. Chưa build/deploy Notification image mới và chưa retest runtime nên gate Notification vẫn giữ **PARTIAL**.

### Trạng thái MVP OFF và các gate còn mở

- Xác minh read-only qua `gcloud`: Gateway `lumi-mvp-gateway-00011-t2n` ingress `internal`; cả 5 Cloud Tasks queues và 5 Cloud Scheduler reconcile jobs đều `PAUSED`; AI revision `lumi-mvp-ai-00049-5kl` giữ `LLAMA_MODE=disabled`, `AI_EXTERNAL_PROVIDER_APPROVED=false`, `AI_OCR_BACKEND=disabled`. GCP billing không đọc lại qua console trong lượt này (`UNVERIFIED`).
- Các blocker còn mở không đổi: (1) live Tutor/RAG/citation retest sau revision 48 (cần xác nhận action-time mới trước khi cấp lại grant fixture 1 KB cho lớp demo và bật MVP tạm thời); (2) triển khai và kiểm chứng runtime bản sửa Grant UI và Notification replay; (3) authenticated analytics/privacy matrix, cross-class với Student thứ hai, D6 acceptance đầy đủ, PostgreSQL 16 integration đầy đủ, worker fencing/restart runtime, backup/restore toàn hệ thống, 2–3 CCU/SLO, GCP billing refresh và Production release/rollback gates.

**Verdict: NOT READY FOR PRODUCTION / NOT READY FOR MAIN MERGE.**

## 38. Preview runtime acceptance continuation (2026-12-15)

Runtime chỉ thao tác trong project MVP cô lập `lumi-mvp-se2026-20261205`; không thay đổi Production. Commit `6eb2e84` bổ sung Preview-only partial-publish policy cho canonical review-assisted; commit `ac359e8` thêm đúng một retry cho timeout/connect/503 trên dependency reads idempotent, không retry mutation. AI revision mới nhất `00067-555`; worker flag partial-publish Preview vẫn true. Source/report không giả `ingestion_auto_publish_pass=true`, default/Production vẫn giữ gate đóng.

### Evidence đã chạy trên Preview

- Student/Teacher/Admin đăng nhập qua Gateway API. Student chỉ thấy `Toán 6A-P6-DEMO`; lớp synthetic `Toán 6B-P6-CROSS-DEMO` không xuất hiện, Core class/member routes trả 404 và Learning assessments/assignments/practices cùng AI Tutor conversation trả 403.
- Learning thật: Teacher tạo/review/publish Practice; Student autosave, trả lời, hoàn tất và đọc kết quả (100%). Teacher tạo Assignment, Student tải PDF synthetic lên GCS và nộp bài, Teacher chấm 9/10; Student đọc được submission/grade. Official Assessment được publish, Student lưu đáp án và submit.
- D6 thật: trong Assessment `IN_PROGRESS`, Tutor trả `403 ASSESSMENT_LOCK_ACTIVE`; sau submit Tutor conversation trả 201. Teacher Analytics trả aggregate lớp; Student đọc được self analytics nhưng class aggregate trả 403; Admin school aggregate không chứa student IDs/names.
- Document/RAG: ingestion/indexing của native PDF v3 đã hoàn tất trước đó; Tutor trả grounded answer với 2 citations khi grant còn active. Sau đó thu hồi grant bằng API chính thức `DELETE /documents/{document_id}/grants/{grant_id}` trả 204; Student không còn thấy document và exact-version download trả 404. Tutor query sau revoke hoàn tất ở trạng thái `insufficient_evidence`, 0 claim/citation, không chứa fixture phrase hoặc document ID. Đã cấp lại grant synthetic sau test để Preview Tutor vẫn dùng được; Student list và tạo conversation trả 200/201.
- Notification: queue/schedules Core, Learning và Notification trước đó ở PAUSED nên outbox không tự chạy. Đã resume các queue/schedules trong MVP project; Learning worker ghi `outbox_dispatch_completed`, Core reconcile dispatch 4/0 unconfirmed, Core workers hoàn tất. Student inbox nhận `ASSIGNMENT_GRADED` và `PRACTICE_PUBLISHED`; Teacher nhận practice publication. Đây là runtime inbox evidence cho các event test, chưa phải kiểm thử stress/dedup diện rộng.
- OpenRouter key readback hiện tại: hard limit **$2.50**, usage **$0.09894352**, remaining **$2.40105648**. Không chạy benchmark đa model. GCP Console readback trước AI image build cuối: Cloud Run cap **$1.50/tháng**, spend khoảng **₫28.938/₫40.500 (~71,4%)**, headroom hiển thị khoảng **₫11.562**; project budget **$2/tháng**, spend khoảng **₫24.821/₫53.870 (~46,1%)**. GCP chưa refresh sau build/worker runs; billing có thể trễ tối đa 24 giờ; không thay cap.
- Latency smoke khi service đang warm: 5 GET mỗi route, tất cả HTTP 200; p50/p95 lần lượt Gateway/Core 238/308 ms, Document 416/677 ms, Learning 405/648 ms, AI conversations 433/718 ms. Ba request authenticated read-only chạy đồng thời (Admin/Teacher/Student) đều 200 trong khoảng 1 giây. Đây không phải cold-start hoặc 2–3 CCU/SLO acceptance.
- Dataset Toán 6: upload DOCX **311.692 byte** và grant lớp qua API trả 201. V1 bị `ingestion_canonical_publish_policy_rejected` vì `ingestion_auto_publish_pass=false`. Theo yêu cầu TL, đã deploy partial-publish override chỉ trên AI worker Preview; điều kiện cấu trúc, quality, review-assisted và output validation vẫn bắt buộc, không sửa giả flag `ingestion_auto_publish_pass`. Projection vẫn loại held block và không cho trích dẫn phần thiếu. Version 2 upload qua API trả 201; AI job `SUCCEEDED`, Document `ragReady=true`, active RAG version 2. Tutor query trả citation tới đúng DOCX version 2 nhưng page/section còn `null`; phần số đo chỉ có trong hình không được nêu/bịa. Grant DOCX hiện active để demo; file ZIP gốc không đổi.
- Document PostgreSQL runtime là **16**. `document.alembic_version` hiện `0002`, trong khi source TC-01 migration graph có head `0007_merge_document_schemas`; các table/column cũ còn khác model source. Không chạy migration hoặc deploy Document source mới cho tới khi có migration compatibility và backup/restore an toàn. Owner accept API của runtime legacy trả 404 cho DOCX v1; partial publish Preview đã cho phép v2 mà không cần đánh dấu held content là reviewed.
- Targeted Document source tests trên Python 3.12: **82 passed** (`test_policy_and_upload.py`, `test_block_review_approval.py`, `test_versions_idp_review.py`). Đây là local source evidence, không thay thế migration/runtime acceptance. `GET /documents/policy` của runtime legacy hiện trả 422; Web có default policy fallback cho upload.
- AI ingestion regressions trên Python 3.12: **20 passed**, Ruff **PASS**; held-block projection regressions **3 passed**. File projection rộng hơn: **15 passed, 1 failed** do venv thiếu package `tokenizers`; test lỗi không liên quan thay đổi này.
- AI retry regressions: `test_http.py` và `test_ingestion_jobs.py` **33 passed**, Ruff **PASS**. Ba read-only requests đồng thời (Student Tutor history, Teacher analytics, Admin aggregate) sau revision AI mới trả HTTP 200 trong **977 ms** tổng. Đây là warm smoke, không phải cold-start/SLO test.
- Read-only Secret Manager connection xác nhận PostgreSQL **16** trên cả năm service DB. Revision hiện có: Core `0015`, Document `0002`, Learning `0003_question_difficulty`, Notification `0001_notification_schema`, AI `0010_ai_document_ingestion_jobs`; Document revision/schema là điểm lệch source hiện tại.

### Trạng thái và giới hạn

- **PASS (scope demo):** login/class access, Practice, Assessment submit, Assignment upload/submit/grade, Analytics role/privacy checks, D6 block, cross-class denial, synthetic Document grant/revocation, Tutor grounded citations trước revoke và không disclosure sau revoke, Learning→Core inbox dispatch.
- **PARTIAL:** trước commit `ac359e8`, hai Tutor dependency reads ngay sau revoke/cold-start nhận 503 `ReadTimeout`; mã mới retry tối đa một lần cho read-only timeout/connect/503, còn mutation không retry. Warm concurrent smoke sau deploy 3/3 HTTP 200; cold-start latency chưa được retest và min instances vẫn 0. Citation gắn đúng document/version UUID nhưng page/section `null`. DOCX version 2 dùng partial publish, held blocks bị loại khỏi retrieval; Tutor trả hint có citation thay vì đọc số đo chỉ có trong hình, không bịa số liệu.
- **NOT RUN / BLOCKED:** OCR Mistral ground-truth quality acceptance trên bộ trang đại diện; backup/restore thực tế; triển khai/migration Document source hiện tại do revision/schema mismatch; PostgreSQL 16 runtime acceptance của toàn stack; worker fault injection/fencing diện rộng; 2–3 CCU/SLO; Vercel visual/UI smoke. Partial-publish override chỉ bật trong Preview worker; không bật trong Production.
- Queues và reconcile schedules của project MVP hiện RUNNING/ENABLED để luồng outbox tiếp tục xử lý; không thay đổi IAM/secret/Production. Giữ các giới hạn còn lại ở **PARTIAL/NOT RUN**, không nâng thành PASS.

**Verdict: PREVIEW CORE DEMO FLOWS VERIFIED; NOT READY FOR PRODUCTION.** Cần giải quyết migration compatibility của Document, cold-start latency trong cap đã duyệt, backup/restore, runtime database/reliability, OCR review experience, UI smoke và production security/rollback checklist trước cutover.
