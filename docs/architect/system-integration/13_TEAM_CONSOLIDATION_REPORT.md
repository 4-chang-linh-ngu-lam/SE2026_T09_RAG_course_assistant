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

- Testing SSH endpoint/fingerprint chưa được xác minh. Engineering notes hiện có ghi nhận host key mismatch; không kết nối endpoint chưa tin cậy, không sửa `known_hosts`, không bypass strict verification.
- Docker CLI có nhưng daemon không chạy. Compose syntax đã kiểm; Docker image build chưa chạy.
- PostgreSQL migration upgrade, existing-data compatibility, transaction/outbox atomicity, DB isolation/ACL, worker fencing/restart/fault injection và SQLite-vs-PostgreSQL timestamp semantics chưa được runtime verify.
- Không chạy cross-service E2E (login→class, upload→AI index, Tutor/citation/revoke race, Learning approval/grading, Notification delivery) hoặc real AI provider. Không dùng mock success làm bằng chứng.
- Không chạy workload 358 users, AI/RAG benchmark, latency/error/resource metrics, backup/restore hay HTTPS/internal-network verification.
- Không ghi nhận production acceptance. Không có source finding P0/P1 mới xuất hiện trong các test/review cục bộ; external/runtime gates vẫn mở.

## 6. Acceptance matrix

| Area | Trạng thái | Ghi chú |
|---|---|---|
| Core Service JWT/CORE-10/CORE-04 adapters | LOCAL PASS | Key provisioning/rotation, Testing verification và consumer rollout còn gate |
| Document ingestion/source validation/reconciliation hold | LOCAL PASS / RUNTIME BLOCKED | PostgreSQL durability/restart và AI owner confirmation chưa có |
| Document class preview | PARTIAL | PDF exact active version đã implement/test; structured preview format khác chưa có accepted DTO |
| Learning jobs/D6/grading ownership | LOCAL PASS / CAPABILITY PARTIAL | Difficulty/SHORT_ESSAY mapping chưa chốt |
| Notification delivery/outbox atomicity | PARTIAL — Phase 3 gate | Unit tests pass; cross-service PostgreSQL persistence/delivery chưa kiểm |
| Analytics mở rộng | PARTIAL — Phase 4 scope | Threshold/cohort/recommendation policy còn mở |
| Tutor/BFF/Frontend | LOCAL PASS | Live PDF preview nối qua BFF; real AI/RAG và owner TutorConfig policy chưa nghiệm thu |
| PostgreSQL/runtime/E2E/performance | BLOCKED | SERVER-01 và isolated Testing infrastructure chưa xác nhận |
| Phase 5 | PREPARATION ONLY | Không đạt Phase 4 gates nên chưa bắt đầu final acceptance |

## 7. Git closeout

Implementation source checkpoint trước lượt final acceptance là `cd8b9c58a95075cd5f87a24e8a7533c2e5a52a2f`; final acceptance, PDF preview và test/document updates được commit sau khi verification đạt. Remote backup `integration/team-consolidation` được cập nhật sau source checks. Không push `main`, không mở/đóng PR, không merge và không deploy. Final local/remote SHA được báo trong closeout chat.

## 8. Phase 5 targeted remediation — 2026-12-01

| Finding | Trạng thái | Thay đổi/evidence |
|---|---|---|
| INT-RV01 — Citation version identity | CLOSED locally | `source_id` (version UUID theo AI contract) được giữ thành `CitationItem.sourceVersionId`, gồm conversation history và preview target. Viewer gửi đúng immutable version; không fallback sang current version. Thiếu/sai UUID hiển thị unavailable. Frontend regression bao gồm V1 active, V2 active, missing/malformed identity và history; Document preview tiếp tục kiểm tra active version/grant. |
| INT-RV02 — Durable corpus recovery | PARTIAL — source implemented, runtime/owner acceptance open | AI có bảng `index_recovery_jobs`, migration 0006, dedupe key, lease/run fencing, retry/poll/restart recovery và chỉ báo success khi local corpus/index_ref tương thích. Corpus missing/incompatible tự xếp durable recovery. Document-owned `POST/GET /internal/v1/versions/{version_id}/index-rebuilds` tạo ingestion job mới với identity riêng; job dùng lại Document worker/job-scoped file read, revalidate active version/grant và cập nhật index_ref qua Document `finish`. Canonical JSON endpoint không được gọi. Local AI/Document tests đạt; PostgreSQL concurrency/restart và cross-owner contract approval chưa chạy/nhận. |
| INT-RV03 — Learning generation | VALIDATION CLOSED; capability PARTIAL | Learning public DTO và AI internal DTO chỉ nhận `SINGLE_CHOICE`, `MULTIPLE_CHOICE`, `TRUE_FALSE` với difficulty `biet|hieu|van_dung`; unsupported input, gồm `SHORT_ESSAY`, bị reject trước durable enqueue. Manual SHORT_ESSAY authoring/grading giữ nguyên. Mapping audit: `SINGLE_CHOICE → single_choice`, `MULTIPLE_CHOICE → multiple_choice`, `TRUE_FALSE → true_false_4` đều implemented trong AI quiz blueprint adapter. `SHORT_ESSAY` chưa có AI representation được chấp thuận; generation requirement/decision còn cần Learning/AI owner chốt. Ba difficulty `biet`, `hieu`, `van_dung` được Learning DTO và AI worker dùng trực tiếp; alias khác chưa có mapping được chấp thuận. |
| INT-RV04 — Corpus cache/test | CLOSED locally | Production writer dùng atomic replacement (`atomic_write_bytes`). Regression đổi bước rewrite cuối sang `atomic_write_text`, phản ánh đúng writer contract và tránh test phụ thuộc vào Windows timestamp collision khi ghi đè in-place. Hai full RAG runs liên tiếp đạt 332/332. Cache code không đổi. |

Targeted tests Python 3.12: AI recovery/ingestion/Document client **20 passed**; Document internal API/auth/contracts/worker **56 passed**; Learning generation contract **8 passed**. Frontend `npm run check` **292 passed**. `npm run build`, `npm audit --audit-level=low` và Ruff đều đạt ở candidate. PostgreSQL-dependent tests vẫn skip do không có URL/server; Docker daemon không chạy. INT-RV02 vẫn PARTIAL, không được coi là runtime-closed trước PostgreSQL concurrency/restart evidence và AI/Document owner acceptance.

## 9. Phase 5 autonomous server attempt — 2026-12-01

Candidate exact HEAD `63ddcf8699ec6325ccd58b9e951412eeccc7cc6b`; local/remote integration branch khớp và working tree sạch trước lần kiểm thử. Kiểm tra `StrictHostKeyChecking=yes` dừng vì không có host key ED25519 đã tin cậy cho `[n2.ckey.vn]:1417`; không đăng nhập, không gửi credential, không chấp nhận key thu được ngoài băng. Rental start time và billing/rounding chưa được xác minh nên không thể tính elapsed rental time hoặc actual cost. Theo giá được cung cấp, tối đa năm giờ tính tròn từng giờ cộng phí khởi tạo là 8.780 VND; không thể xác nhận chi phí thực tế/còn trong budget khi chưa biết giờ bắt đầu và billing model. CPU/RAM/disk/GPU thực cấp và persistence cũng chưa được kiểm chứng.

Do chưa xác minh host identity, Testing server không được sử dụng. PostgreSQL tests 176 Core + 13 Document + 9 AI tiếp tục là **SKIPPED/BLOCKED**, không tính PASS. Docker Compose config pass nhưng Docker daemon không hoạt động local; Docker runtime, migration trên PostgreSQL, E2E, real inference, recovery/fault/restart, backup/restore và load 358 users đều **BLOCKED/NOT RUN**. Candidate exact HEAD được chạy lại local: Core 395 passed/176 skipped; Document 169 passed/13 skipped; Learning 78 passed; Notification 16 passed; AI 113 passed/9 skipped; RAG 332 passed; frontend 292 passed, production build PASS; targeted recovery 20 AI, 56 Document, 8 Learning và 46 RAG cache tests passed. Không có bằng chứng server-side hay real AI inference.

Phase 5 verdict remains **NOT READY FOR MAIN MERGE**. Server rental elapsed time/cost and release readiness are **UNKNOWN** until provider start/billing data and a trusted fingerprint are supplied. No server session was opened and no rented resources were terminated.
