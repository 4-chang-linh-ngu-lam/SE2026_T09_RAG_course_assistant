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
- PostgreSQL được provision trong các DB/role test riêng cho Core, Document, AI và role unrelated; Document destructive tests chỉ bật cho host `127.0.0.1`. Core PostgreSQL full suite ở checkout `15bc819`: **568 passed, 3 failed, 2 errors**. Hai failure là Core tests gọi `/api/v1/notifications`, route này không thuộc Core theo contract hiện hành; một failure là outbox rollback atomicity test, còn là blocker chưa cô lập. Hai error còn lại (`test_crash_after_insert...`, classroom scope roster) chạy riêng đều pass, nhưng full-suite order interaction chưa được giải thích.
- Document PostgreSQL full suite ở checkout `3c95aca`: **177 passed, 5 failed**. Một failure là schema drift thật: model `DocumentGrant.created_at` chưa có trong migration `0001`; đã thêm revision `0002` mà không sửa migration cũ. Ba setup failures trước đó do test biến đổi `SQLAlchemy URL` thành chuỗi đã che password; đã sửa để render URL dùng đúng credential và vẫn ẩn parameters. Các thay đổi này ở commit `c84f81b` chưa được chạy lại trên Testing server vì SSH tiếp tục timeout.
- AI PostgreSQL suite **10 passed** ở checkout `4bc6786`, bao gồm migration/schema, durable AI job, worker lease và AI Postgres adapters. Suite trên candidate mới hơn chưa chạy lại sau các test-only edits.
- Cross-service E2E đầy đủ chưa chạy. Không có Docker; native stack chưa được provision. Real inference chưa chạy: `LLAMA_MODE` mặc định `disabled`, pinned local model/SHA hoặc provider quota chưa được xác minh. Không gọi AI API và không dùng mock làm bằng chứng inference.
- Load test chưa chạy: SYS-T05/S-AC21 yêu cầu workload/SLO được chốt; không tự dùng provisional workload như acceptance. Backup/restore, restart/fault injection, real notification delivery, 358-user metrics và persistent-volume recovery đều **NOT RUN/BLOCKED**.
- Không ghi nhận production acceptance. Testing-server PostgreSQL đã phát hiện blocker P1 về Core outbox rollback và schema drift Document; các runtime/owner gates khác vẫn mở.

## 6. Acceptance matrix

| Area | Trạng thái | Ghi chú |
|---|---|---|
| Core Service JWT/CORE-10/CORE-04 adapters | LOCAL PASS | Testing fingerprint được xác minh; key rotation/consumer rollout còn gate |
| Core PostgreSQL/outbox atomicity | PARTIAL — BLOCKING | 568 passed; outbox rollback test fail trong full suite, cần điều tra trước acceptance |
| Document schema/persistence | PARTIAL — BLOCKED AT CURRENT HEAD | PostgreSQL đã phát hiện thiếu `DocumentGrant.created_at`; revision 0002 đã thêm nhưng chưa chạy trên Testing server ở candidate hiện tại |
| Document ingestion/source validation/reconciliation hold | LOCAL PASS / RUNTIME BLOCKED | AI owner acceptance, concurrency/restart và PostgreSQL rerun sau migration còn mở |
| Document class preview | PARTIAL | PDF exact active version đã implement/test; structured preview format khác chưa có accepted DTO |
| Learning jobs/D6/grading ownership | LOCAL PASS / CAPABILITY PARTIAL | Difficulty/SHORT_ESSAY mapping chưa chốt |
| Notification delivery/outbox atomicity | PARTIAL — Phase 3 gate | Hai Core test cũ gọi route public Notification qua Core; route không mount đúng ownership. Cross-service Notification persistence/delivery E2E chưa chạy |
| Analytics mở rộng | PARTIAL — Phase 4 scope | Threshold/cohort/recommendation policy còn mở |
| Tutor/BFF/Frontend | LOCAL PASS | Live PDF preview nối qua BFF; real AI/RAG và owner TutorConfig policy chưa nghiệm thu |
| PostgreSQL/runtime/E2E/performance | BLOCKED / PARTIAL | Native PostgreSQL đã chạy; failures ở Core/Document nêu trên, Docker/E2E/backup/load còn NOT RUN |
| Phase 5 | NOT READY FOR MAIN MERGE | Core outbox, Document migration runtime, E2E, real inference, reliability và load gates chưa đạt |

## 7. Git closeout

Implementation source checkpoint trước lượt final acceptance là `cd8b9c58a95075cd5f87a24e8a7533c2e5a52a2f`; remediation/test/migration/report commits được push fast-forward, không rewrite original history/authorship. Current HEAD trước report-only closeout: `c84f81ba25c90dd8f5da0c58b21ca6374a821865`; working tree sạch. Không push `main`, không mở/đóng PR, không merge và không deploy.

## 8. Phase 5 targeted remediation — 2026-12-01

| Finding | Trạng thái | Thay đổi/evidence |
|---|---|---|
| INT-RV01 — Citation version identity | CLOSED locally | `source_id` (version UUID theo AI contract) được giữ thành `CitationItem.sourceVersionId`, gồm conversation history và preview target. Viewer gửi đúng immutable version; không fallback sang current version. Thiếu/sai UUID hiển thị unavailable. Frontend regression bao gồm V1 active, V2 active, missing/malformed identity và history; Document preview tiếp tục kiểm tra active version/grant. |
| INT-RV02 — Durable corpus recovery | PARTIAL — source implemented, runtime/owner acceptance open | AI có bảng `index_recovery_jobs`, migration 0006, dedupe key, lease/run fencing, retry/poll/restart recovery và chỉ báo success khi local corpus/index_ref tương thích. Corpus missing/incompatible tự xếp durable recovery. Document-owned `POST/GET /internal/v1/versions/{version_id}/index-rebuilds` tạo ingestion job mới với identity riêng; job dùng lại Document worker/job-scoped file read, revalidate active version/grant và cập nhật index_ref qua Document `finish`. Canonical JSON endpoint không được gọi. Local AI/Document tests đạt; PostgreSQL concurrency/restart và cross-owner contract approval chưa chạy/nhận. |
| INT-RV03 — Learning generation | VALIDATION CLOSED; capability PARTIAL | Learning public DTO và AI internal DTO chỉ nhận `SINGLE_CHOICE`, `MULTIPLE_CHOICE`, `TRUE_FALSE` với difficulty `biet|hieu|van_dung`; unsupported input, gồm `SHORT_ESSAY`, bị reject trước durable enqueue. Manual SHORT_ESSAY authoring/grading giữ nguyên. Mapping audit: `SINGLE_CHOICE → single_choice`, `MULTIPLE_CHOICE → multiple_choice`, `TRUE_FALSE → true_false_4` đều implemented trong AI quiz blueprint adapter. `SHORT_ESSAY` chưa có AI representation được chấp thuận; generation requirement/decision còn cần Learning/AI owner chốt. Ba difficulty `biet`, `hieu`, `van_dung` được Learning DTO và AI worker dùng trực tiếp; alias khác chưa có mapping được chấp thuận. |
| INT-RV04 — Corpus cache/test | CLOSED locally | Production writer dùng atomic replacement (`atomic_write_bytes`). Regression đổi bước rewrite cuối sang `atomic_write_text`, phản ánh đúng writer contract và tránh test phụ thuộc vào Windows timestamp collision khi ghi đè in-place. Hai full RAG runs liên tiếp đạt 332/332. Cache code không đổi. |

Targeted tests Python 3.12: AI recovery/ingestion/Document client **20 passed**; Document internal API/auth/contracts/worker **56 passed**; Learning generation contract **8 passed**. Frontend `npm run check` **292 passed**. `npm run build`, `npm audit --audit-level=low` và Ruff đều đạt ở candidate. PostgreSQL-dependent tests vẫn skip do không có URL/server; Docker daemon không chạy. INT-RV02 vẫn PARTIAL, không được coi là runtime-closed trước PostgreSQL concurrency/restart evidence và AI/Document owner acceptance.

## 9. Phase 5 autonomous server execution — 2026-12-01

Baseline trước server `15bc819`; latest local/remote candidate `c84f81ba25c90dd8f5da0c58b21ca6374a821865`, branch `integration/team-consolidation`, working tree sạch trước lần cập nhật báo cáo. Original merge commits vẫn là ancestors. Không sửa worktree gốc, `docs/problem/` hoặc `stitch-rag-consistency.zip`.

Fingerprint trong Windows `known_hosts` khớp SHA-256 người dùng xác nhận. Server preflight thật: Ubuntu 24.04.2 trong container/WSL2; 20 CPU, 23 GiB RAM, cgroup không giới hạn CPU/RAM; overlay 929 GiB, persistent storage chưa xác minh; GTX 1660 SUPER 6 GiB + RTX 2060 6 GiB, driver 621.40; Python 3.12.3, PostgreSQL 16, HTTPS internet hoạt động. Docker CLI/daemon, Compose và systemd không có. Đã chuyển sang native PostgreSQL; DBs/roles test Core, Document, AI riêng và Document destructive guard giới hạn 127.0.0.1.

Rental start theo thông tin người dùng: 10:25:33 GMT+7. Tại lần kiểm tra cuối 13:31 GMT+7, elapsed khoảng 3 giờ 6 phút. Nếu provider làm tròn từng giờ, ước tính 4 giờ × 1.750 + 30 = **7.030 VND**; billing console chưa xác minh nên đây là estimate, không phải số tiền invoice. Mức 5 giờ là 8.780 VND; mốc 15:25:33 GMT+7 sẽ vượt budget nếu tính sang giờ thứ sáu. Sau nhiều lần SSH timeout, không còn test nào chạy; đã thông báo **SERVER ENVIRONMENT BLOCKED — SAFE TO RELEASE RENTAL**. Tóm tắt và test counts được ghi ở đây; raw logs còn trên container và không đồng bộ được sau timeout. Không có artifact nguồn cần thiết nào chỉ tồn tại trên server.

Kết quả PostgreSQL được phân biệt theo checkout: Core 568 pass/3 fail/2 error ở `15bc819`; Document 177 pass/5 fail ở `3c95aca`; AI 10/10 pass ở `4bc6786`. Không được xem các kết quả này là full PASS của candidate `c84f81b`. Sửa đổi sau các checkout: cập nhật AI PostgreSQL tests theo Service JWT/Document/Learning contract; thêm Document revision `0002` khớp model timestamp và sửa URL rendering trong Document DB tests. SSH timeout ngăn việc pull/kiểm chứng các sửa đổi mới nhất trên server.

Acceptance gates ở current candidate: Core outbox rollback **BLOCKED**; Document PostgreSQL migration `0002` **NOT RUN**; AI PG suite gần nhất 10/10 ở checkout trước đó; cross-service E2E, real AI/RAG, notification delivery, backup/restore, worker fault/restart và 358-user load **NOT RUN**. Docker runtime **BLOCKED**. `LLAMA_MODE` mặc định `disabled`; model/provider/quota chưa được xác minh, không gọi API. SYS-T05/S-AC21 workload/SLO chưa được chốt.

**Final verdict: NOT READY FOR MAIN MERGE.** Current local/remote HEAD là commit `c84f81ba25c90dd8f5da0c58b21ca6374a821865`; report update sẽ tạo commit tiếp theo. No PR, merge or deployment.

## 10. Phase 5 acceptance matrix

| Criterion | Status | Evidence / remaining gate |
|---|---|---|
| SERVER-01 SSH identity | PASS | ED25519 key in Windows `known_hosts` matched user-confirmed SHA-256; all SSH commands used strict checking. |
| Testing resources | PARTIAL | Ubuntu 24.04.2 container/WSL2, 20 CPU, 23 GiB RAM, GPUs and overlay observed; persistence across restart not verified. |
| Native PostgreSQL 16 | PASS — setup | Loopback cluster accepted connections; isolated Core/Document/AI DB roles and Document safety guards were verified. |
| Core PostgreSQL suite | FAIL / BLOCKED | 568 passed, 3 failed, 2 errors at `15bc819`; outbox rollback failure is unresolved P1. Two Notification route failures are stale Core-owned API tests. Two error cases pass individually. |
| Document PostgreSQL suite | PARTIAL / NOT VERIFIED AT CURRENT HEAD | 177 passed, 5 failed at `3c95aca`. Confirmed `DocumentGrant.created_at` migration drift was fixed with additive `0002`; current candidate was not rerun on Testing. |
| AI PostgreSQL suite | PARTIAL | 10 passed at `4bc6786`; current candidate was not re-run after integration-test updates. |
| Docker images/runtime | BLOCKED | Docker, Compose and systemd are unavailable in the server container. |
| Cross-service E2E | NOT RUN | No full native service stack; no end-to-end authentication, document, learning or notification flow. |
| Real AI/RAG inference | NOT RUN | No real provider call; `LLAMA_MODE` defaults to `disabled`, pinned model/provider quota not verified. |
| Notification delivery / outbox atomicity | BLOCKED | Core outbox rollback failure; cross-service Notification delivery not exercised. |
| Worker restart/fencing/recovery | PARTIAL | Local tests and prior AI PostgreSQL coverage exist; current-candidate PostgreSQL restart/concurrency/fault evidence is absent. |
| Backup/restore | NOT RUN | No backup/restore exercise or data-integrity evidence. |
| Load/SLO 358 users | BLOCKED | SYS-T05/S-AC21 workload/SLO remain unapproved; no load run. |
| AI/Document owner acceptance | BLOCKED | No owner confirmation for proposed recovery contract. |
| Final recommendation | **NOT READY FOR MAIN MERGE** | Core atomicity, current Document migration, E2E, real inference, reliability and load gates remain open. |

Raw pytest logs remained on the rented container and could not be transferred after SSH timeouts. Test counts and identified failure names are recorded above; raw-log transfer remains **PARTIAL**. No test/benchmark process was active at the last reachable check. No application data or source fix exists only on the server.
