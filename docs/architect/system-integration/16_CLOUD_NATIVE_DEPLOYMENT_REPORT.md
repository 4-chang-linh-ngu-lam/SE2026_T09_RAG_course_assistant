# Báo cáo triển khai Cloud Native — Phase 6

Cập nhật 2026-12-03. Branch `integration/team-consolidation`; baseline khi bắt đầu `22ba76c92e7f630e0c11c027af8b12bf021cb6ae`. Đây là báo cáo code/offline evidence, không phải deployment/runtime acceptance.

> Trạng thái mới nhất nằm trong mục [Checkpoint C+D — runtime triển khai riêng](#checkpoint-cd--runtime-trien-khai-rieng-2026-12-05) ở cuối tài liệu; các mục cũ được giữ làm lịch sử.

## Verdict

| Gate | Trạng thái | Evidence / lý do |
|---|---|---|
| DEP-D01..09 decisions preserved | PASS | Deployment design bám quyết định đã duyệt; không thay FRS/Business Rules hay resources production. |
| Checkpoint B offline implementation | PARTIAL | Có Cloud Run IAM transport, Document GCS, AI GCS generation, durable PostgreSQL LLM budget, bounded worker mode; external AI modalities, event dispatch, ClamAV on-demand, Cloud Run profile/run scripts còn thiếu. |
| Offline readiness | PARTIAL | Frontend check và targeted Python suites thực chạy được ghi ở closeout; static/runtime gates còn. |
| Cloud provisioning readiness | BLOCKED | GCP billing credit/type/expiry/currency và Neon quota thực tế chưa xác minh; không tạo tài nguyên/secret. |
| Cloud Run deployment readiness | BLOCKED | Chưa có full deployment profile với private IAM, task queues, Gateway/Web multi-container, secrets, sizing/startup/resource gate. |
| Controlled AI E2E readiness | BLOCKED | Provider selection/account quota/approval chưa được xác minh; không gọi API. |
| Real AI E2E readiness | NOT RUN | Không có inference thật. |
| MVP 2–3 CCU readiness | NOT RUN | Chưa deploy hay chạy runtime E2E. |
| Full requirements acceptance | NOT RUN | Không được suy ra từ unit/static checks. |
| Main merge readiness | NOT ASSESSED | Ngoài phạm vi Phase 6 hiện tại. |

## Đã triển khai trên working tree

- Shared Cloud Run IAM transport: token từ metadata server, allowlist HTTPS service origin, `X-Serverless-Authorization`, giữ nguyên User/Service JWT trong `Authorization`. Gắn vào các Python service clients và Web BFF bằng opt-in config; local mặc định off.
- Document GCS adapter: ADC, streamed write, immutable generation precondition, SHA-256, generation-pinned object operations; local backend giữ cho dev/tests.
- AI index GCS generation: object manifest/checksum, immutable upload, materialize cache có integrity validation; DB artifact path dùng `gs://...`, cleanup chỉ local temp/cache.
- Durable PostgreSQL ledger cho external LLM: migration `0008`, API và worker cấu hình cùng backend, atomic serialization/idempotency/unknown reservation semantics kế thừa; SQLite còn local only. PostgreSQL test hiện không tương đương DB runtime acceptance.
- `--once` bounded entry point cho Document, Learning, Notification; các worker Core/AI đã có one-shot. Chưa có transactional dispatch/reconciliation Cloud Tasks.
- Mở rộng generic OpenAI-compatible LLM pricing/usage accounting; mặc định provider chưa approved/disabled, không có credential/API call.
- Compose/env wiring local cho các setting trên; không được coi Compose là Cloud Run deployment profile.

## Acceptance matrix theo checkpoint

| Checkpoint | Trạng thái | Còn lại |
|---|---|---|
| B1 provider discovery | PARTIAL | Public price/model shortlist có trong design; chưa xác minh account, quotas, privacy, exact endpoint limits/rate limits; estimate chỉ minh họa. |
| B2 adapters/corpus identity | PARTIAL | LLM adapter hiện hữu và identity check cho local encoder; external embedding, hosted rerank/OCR adapters và versioned re-index approval chưa xong. |
| B3 budget ledger | PARTIAL | PostgreSQL schema/adapter/migration và LLM reservation path có; PostgreSQL concurrency/restart chưa chạy, embedding/rerank/OCR chưa qua ledger, provider account-side cap chưa có. |
| B4 event-driven workers | PARTIAL | One-shot entry points; transactional outbox dispatcher, Cloud Tasks auth/headers, commit-enqueue gap reconciler, no-loss/restart/fencing runtime evidence chưa có. |
| B5 GCS | PARTIAL | Document và AI GCS adapter + fake-client tests; GCS IAM/runtime, upload 50MB, scanner/quarantine, ingestion artifacts/canonical storage, recovery/revocation E2E chưa xác minh. |
| B6 on-demand ClamAV | BLOCKED | Fail-closed behavior hiện có nhưng Cloud Run scanner execution/signature/readiness/resource model chưa implement/accept. |
| B7 Cloud IAM transport | PARTIAL | Outbound Python/Web headers; Cloud Tasks OIDC `Authorization` coexistence và runtime invoker isolation chưa kiểm tra. |
| B8 Cloud Run profile | BLOCKED | Không có executable full stack Cloud Run profile/manifest, Gateway sidecar, private routes, service accounts, jobs/queues, resources/health config. |
| B9 DB/secrets provisioning | PARTIAL | Kế hoạch trong design; chưa có verified Neon project/quota, database/role scripts and least-privilege migration/runtime setup; không sinh/ghi secrets. |
| B10 cost & ON/OFF | PARTIAL | Ledger LLM cap code; no account-side hard cap and no ON/OFF executable control/runbook validation. Billing alerts/max instances are not hard caps. |

## Provider and account state

Public source prices, model candidates, cost scenarios, assumptions and recommendations are recorded in [15_CLOUD_NATIVE_DEPLOYMENT_DESIGN.md](15_CLOUD_NATIVE_DEPLOYMENT_DESIGN.md). No provider/model activated and no paid inference called. GCP billing is enabled but remaining credits, expiry, currency and eligibility unknown; Neon plan/quota unverified. Browser permission to the billing dashboard was denied and was not bypassed. No resource, database, secret, bucket, key, or deployment created.

## Verification

Actual local results in a temporary Python 3.12.16 environment (not PostgreSQL-backed):

| Command scope | Result |
|---|---|
| AI index storage/indexing/runtime/OpenAI-compatible + PostgreSQL-marked subset | 31 passed, 10 skipped (no `AI_TEST_DATABASE_URL`) |
| Shared Service Auth Cloud Run transport | 3 passed |
| Document GCS/local storage + bounded worker | 31 passed |
| Document Core identity/authorization + AI clients | 22 passed |
| Learning bounded worker | 1 passed |
| Learning Document/AI clients | 6 passed |
| Notification worker + one-shot mode | 7 passed |
| Core Notification contract + internal auth | 27 passed |
| Core Notification delivery + contract | 20 passed (overlaps `test_contract.py`; not additive) |
| Testing JWT provisioning script | 30 passed |
| Testing database provisioner | 1 skipped (requires PostgreSQL URL) |
| Ruff over changed Python source/tests | PASS |
| Docker Compose config parse | PASS |
| Alembic heads: AI/Core/Document/Learning/Notification | PASS; heads 0008 / 0014 / 0002 / 0003 / 0001 |
| Frontend `npm run check` | PASS; boundaries + TypeScript + 296 tests |
| `git diff --check` | PASS |

The first local Python 3.11 attempt could not collect tests because pytest was missing; this was corrected by installing test dependencies into an isolated temporary Python 3.12.16 venv outside the repository. An initial assertion in the new LLM accounting regression used the wrong generator result shape; it was corrected to the actual `{text, finish_reason}` contract. Compose static validation exposed duplicated Document GCS variables, which were removed before the final config parse PASS. PostgreSQL 16, Cloud Run, GCS, ClamAV, email, paid AI, E2E/load/backup/restore runtime tests remain NOT RUN. Skipped PostgreSQL tests are not counted as PASS.

## Cost and production isolation

Actual cloud spend for this work: $0; no cloud resources/API inference provisioned. Existing Production/Vercel/Core resources, DBs, IAM and secret versions were not modified. Neon/Cloud Run estimates are public-price scenarios only; no forecast or budget-hard-cap claim. Continue to require account evidence and cost approval gates before provisioning.

## Required actions before provisioning

1. Account owner verifies GCP billing account, remaining credit/type/expiry/currency, relevant quotas, and credit eligibility.
2. Account owner provides Neon Free quota/region/PostgreSQL version/compute and egress evidence; confirm isolated MVP project and five separate DBs/roles.
3. Technical Lead selects/approves exact LLM, embedding, reranker, OCR/VLM IDs, budgets, quota, privacy and acceptable re-index identity; SMTP credential supplied through Secret Manager flow.
4. Complete transactional task dispatch/reconciliation, ClamAV on-demand strategy, Cloud Run private deployment profile and integration tests.
5. Execute migrations/tests on isolated PostgreSQL 16, then controlled deployment and 2–3 synthetic user E2E; do not claim full acceptance or 358 CCU.

No changes to `docs/problem/` or `stitch-rag-consistency.zip`.

## Phase 6 offline remediation closeout — 2026-12-05

Phần này thay thế trạng thái triển khai offline ở checkpoint 2026-12-04. Trạng thái runtime, provider, quota và owner acceptance vẫn là các gate riêng; không có tài nguyên cloud hay AI API trả phí được sử dụng.

| Finding | Trạng thái | Implementation/evidence offline | Gate còn mở |
|---|---|---|---|
| DEP-RV01 — event-driven execution | PARTIAL | Cloud Tasks post-commit dispatch, stable task IDs theo chu kỳ, authenticated worker triggers, queue profiles, bounded reconciliation CLIs/schedules cho năm service; MVP switch pause/resume queues và schedules. | Cloud Scheduler/Tasks và DB transaction/restart/lease/fencing chưa chạy trên Cloud Run/PostgreSQL 16; AI QuizJob và Document reconciliation hold vẫn cần owner-approved recovery. |
| DEP-RV02 — AI adapters | PARTIAL | External embedding/rerank HTTP adapters; provider-neutral OCR adapter qua IDP Tesseract-compatible seam; ledger reservation theo token/page, provider request harness và mocked tests. | Provider/model/contract chưa được duyệt; upstream thật, privacy/quota và cloud calls NOT RUN. Không tuyên bố generic reranker là Cohere-compatible. |
| DEP-RV03 — corpus compatibility/re-index | PARTIAL | Embedding/index identity và corpus compatibility gate giữ fail-closed; immutable generation/index metadata được bảo toàn. | Chưa chạy versioned re-index và citation/revocation E2E trên corpus thật; chưa có owner acceptance cho identity transition. |
| DEP-RV04 — global budget | PARTIAL | AI migration `0009_external_ai_billing_units` thêm billing unit, billable units và per-unit price cho token/page; các modality dùng chung durable-ledger contract. | Migration/concurrency/restart trên PostgreSQL 16 và provider-side hard quota chưa xác minh; unknown external charge vẫn cần operator reconciliation. |
| DEP-RV05 — ClamAV | PARTIAL | On-demand scanner fail-closed; GCS signature snapshots immutable, checksum/build/freshness validation, bounded `freshclam`, active-pointer generation check; có refresh Cloud Run Job profile. | GCS, ClamAV engine/signatures và 4 GiB/1 concurrency runtime chưa chạy. |
| DEP-RV06 — Cloud Run services/storage | PARTIAL | Per-service private profiles, migration/worker/refresh jobs, Gateway + Web sidecar manifest, HTTP/2 h2c Gateway→Document, streamed BFF upload; local Hypercorn test nhận multipart body 50,000,000 byte. | Docker daemon/Nginx binary và Cloud Run không khả dụng local; end-to-end 50 MB, GCS/IAM, cold start và runtime readiness NOT RUN. |
| DEP-RV07 — IAM caller graph | PARTIAL | Rendered backend caller, Secret Manager accessor, scoped GCS, queue enqueuer, Cloud Tasks/Scheduler agent and Job invoker bindings; separate signing keys/trust metadata. | Không apply IAM bindings; project number, account/quota và live principal graph chưa xác minh. |
| DEP-RV08 — secrets/bootstrap | PARTIAL | Scripts tạo secret objects và upload private signing keys từ protected file paths; secret-free per-service Cloud Run env rendering, migration and smoke/bootstrap scripts. | Chưa tạo secret versions/cloud resources; Neon roles, Secret Manager IAM và end-to-end bootstrap chưa chạy. |
| DEP-RV09 — MVP ON/OFF/cost | PARTIAL | `cloudrun_mvp_switch.py` dry-run/apply-gated OFF/ON điều khiển ingress, queues, schedules, bounded reconciliation, AI disable/restore; có tùy chọn dừng worker executions. | Dry-run tests không chứng minh cloud state; billing hard cap, verified credits/quotas và drain/recovery thực tế còn mở. |
| DEP-RV10 — hygiene/docs | PARTIAL | Dùng generated `packages/service-auth/build/` theo `.gitignore`, ghi lại config/runbook và giữ credential values ngoài Git. | Cần owner review secret inventory/least privilege và xác minh clean deployment artifact trong cloud build. |

### Test evidence mới

Python 3.12.16 trên local, không dùng PostgreSQL 16 hoặc cloud runtime:

| Nhóm lệnh | Kết quả thực chạy |
|---|---|
| `pytest tasks/testing/test_cloudrun_*.py` theo danh sách tường minh, secret/provisioning/JWT profiles | 87 passed |
| `pytest services/ai/tests` | 169 passed, 10 skipped (PostgreSQL URL không được cấu hình) |
| `pytest services/rag/tests` | 353 passed, 1 PyMuPDF deprecation warning |
| `pytest services/document/tests` từ `services/document` | 202 passed, 14 skipped (PostgreSQL integration) |
| Learning worker/outbox + Notification inbox/worker | 11 passed; 11 passed |
| Core Cloud Tasks dispatch | 5 passed |
| Service Auth Cloud Tasks + external consumer | 7 passed |
| Frontend `npm run check` | boundary check + TypeScript + 298 passed |
| Alembic heads | AI `0009`, Core `0014`, Document `0002`, Learning `0003`, Notification `0001` |
| `docker compose config --quiet` | PASS (chỉ kiểm tra cấu hình; không có daemon/build/runtime) |
| `git diff --check` | PASS |

Ruff 0.17.6 PASS trên các Python file thay đổi ngoài IDP legacy; module/test OCR mới và deployment scripts đều PASS. Ruff trên bảy IDP files hiện hữu báo 42 finding ở các dòng legacy đã tồn tại trước thay đổi OCR; không chỉnh hàng loạt các finding ngoài phạm vi. Một test teardown AI `app.state.core` được tái hiện riêng, sửa lifecycle mock để hoàn nguyên trước khi đóng TestClient; sau sửa AI suite đạt 169/10.

Một lần collect Document tests từ monorepo root lỗi `ModuleNotFoundError: tests` do import root khác; chạy lại từ đúng `services/document` thành công 202/14. Không tính lỗi invocation ban đầu là test pass. Không chạy PostgreSQL 16, Docker image/runtime, Cloud Run, GCS, external AI, notification delivery E2E, backup/restore hay load test trong lượt local này.

### Acceptance closeout

- Offline implementation: **PARTIAL** — các remediation khả thi offline đã được thêm, nhưng một số contract cần provider/owner acceptance và một số paths (AI QuizJob/automatic recovery) chưa được hoàn tất.
- PostgreSQL 16/runtime acceptance: **NOT RUN**. Local Docker daemon không có; chỉ PostgreSQL 18 service hiện diện và không được khởi động/nhầm thành PG16 evidence.
- Cloud deployment/IAM, 50 MB full-stack upload, GCS/ClamAV, real AI, cross-service E2E, backup/restore, notification delivery và load: **NOT RUN/BLOCKED**.
- Chi phí cloud/AI lượt này: **$0 đã phát sinh**; không kiểm chứng account-specific credit hoặc quota và không gọi paid AI.
- Production, `docs/problem/` và `stitch-rag-consistency.zip` không bị thay đổi.
- **READY FOR CHECKPOINT C: NO** cho tới khi runtime gates, account/billing/quota checks và owner actions được hoàn tất. Không đánh dấu acceptance criteria runtime là PASS.
- Implementation commit `d92206dec69cd4ce543073d8bc9358d1887cdfe9` đã được push lên `origin/integration/team-consolidation`; local và remote SHA khớp tại thời điểm xác minh.

## Phase 6 pre-deployment gate — 2026-12-05

### Blocking finding được sửa

Review budget-ledger phát hiện `_PostgresBudgetConnection._COLUMNS` không phản ánh ba cột `billing_unit`, `billable_units`, `unit_price_usd` của migration AI `0009`. Vì adapter mô phỏng `PRAGMA table_info`, PostgreSQL startup xem các cột đã migrate là thiếu rồi chạy `ALTER TABLE ADD COLUMN` trùng tên; constructor fail-closed trước inference. Mapping đã được đồng bộ và regression test khóa contract giữa adapter introspection và migration. Targeted `services/ai/tests/test_openrouter_budget.py`: **25 passed**; Ruff hai file thay đổi PASS; `git diff --check` PASS. PostgreSQL 16 persistence/integration vẫn chưa chạy. Fix commit `d0a92c30a8f027631f89939d25b7748097079760` đã push.

### Ruff classification

So sánh Ruff 0.17.6 trên bảy IDP files với pre-OCR parent `bb2c7e7`: baseline có 53 finding; hiện còn 42. Per-file, code và message không có finding nào tăng; **42 hiện hữu đều là legacy**, không có Ruff finding mới. 11 finding đã được loại bỏ khi sửa/import sắp xếp trong OCR seam. Hai file OCR mới và deployment scripts lint PASS. Các legacy findings không phải lỗi runtime quan sát được nên không mở rộng remediation ở gate này.

### Billing và quota quan sát thực tế

- GCP Billing UI: một billing account dạng Direct/Paid đang Active; Credits view không có credit nào; Budgets & caps không có budget được cấu hình. Dashboard có spend hiện hữu nên tài khoản không phải môi trường miễn phí. CLI xác nhận account open, hai project ACTIVE và project ứng viên được mô tả trong runbook tồn tại với billing enabled; metadata không có label hoặc parent chứng minh project đó dành riêng cho MVP. `gcloud beta billing budgets` chưa cài command component nên phần kiểm tra CLI budgets không dùng làm evidence; UI là evidence thực tế. Không thay đổi billing, project, budget hay IAM.
- Neon Console: organization đang ở Free plan ($0/tháng), có 5 project hiện hữu và không có project MVP riêng. Dashboard ghi usage tháng hiện tại; metrics có thể trễ một giờ và không cập nhật project inactive. No project/branch/database được tạo. Free limits công khai là 100 CU-hours/project/tháng, 1 GB Postgres/project, 20 GB tổng storage, 5 GB public transfer/project, 10 branches/project và autoscale tối đa 2 CU. Neon hỗ trợ PostgreSQL 16; PG16 test vẫn cần chạy trên project cô lập mới. [Neon Free quotas](https://github.com/neondatabase/website/blob/main/content/faqs/free-plan-limits-and-quotas.md), [PostgreSQL 16 support](https://neon.com/blog/json-features-pg-16).
- GCP có thể chạy Cloud Run về mặt project/billing linkage, nhưng no credits + no budget + isolation chưa chứng minh khiến provisioning **BLOCKED** cho tới khi owner phê duyệt spend ceiling, project isolation và stop procedure. Cloud Billing budget alerts không phải hard spend cap. Neon Free có khả năng làm DB cho bounded PG16 acceptance, nhưng chỉ sau khi tạo/duyệt project MVP riêng; không dùng project production/staging hiện có.

### AI stack và credentials cần TL duyệt/đối chiếu

| Capability | Khuyến nghị | Budget/credential và gate |
|---|---|---|
| LLM | Giữ accepted OpenRouter `openai/gpt-5.5` snapshot `openai/gpt-5.5-20260423`, provider `openai/flex`, không fallback. | Flex: $2.50/M input, $15/M output, cache $0.25/M theo catalog hiện tại. App ledger cap $2.50, concurrency 1, 1 RPM trong smoke; TL cap vẫn 80.000 VND. Cần API key qua Secret Manager, xác minh prepaid balance, key/account spending limit, auto-recharge OFF và RPM/TPM trước request có phí. Không dùng key từ repository/chat. [OpenRouter GPT-5.5](https://openrouter.ai/openai/gpt-5.5-20260423/api). |
| Embedding/reranking | Giữ BGE-M3 ONNX 1024 chiều và reranker artifact hiện có theo accepted TL-AC-05 Decision C; không tự đổi sang OpenAI/Cohere. | Không cần provider credential/chi phí API. AI owner còn phải xác nhận checksum, tokenizer, pooling, normalization, chunk/index identity trước runtime corpus test. |
| OCR | Candidate exact version là Document AI Enterprise OCR `pretrained-ocr-v2.1-2024-08-07`, chỉ xử lý trang cần OCR; native extraction tiếp tục deterministic. | Public list: $1.50/1,000 trang (first 1,000 listed free, eligibility không suy từ billing account); cần DocAI access/quota, page cap, per-page ledger ceiling và service identity role. Adapter hiện chấp nhận Tesseract-compatible output; Document AI JSON cần converter/provider-specific adapter nên chưa sẵn sàng để bật. [Document AI pricing](https://cloud.google.com/products/document-ai/pricing), [OCR processor/version limits](https://docs.cloud.google.com/document-ai/docs/processors-list). |
| Cohere rerank (candidate only) | `rerank-v5.0-fast`, không nằm trong launch profile trước khi adapter đổi sang Cohere v2 request/response. | Cohere API key và per-token ceiling cần thiết nếu TL chọn; generic adapter hiện không chứng minh compatibility. Public price $0.02/1M tokens. [Cohere Rerank 5](https://docs.cohere.com/v2/changelog/rerank-v5), [Cohere pricing](https://cohere.com/pricing). |

Không có paid AI call trong gate. LLM usage $2.50 là app-local ledger, không giới hạn việc key bị sử dụng bên ngoài Lumi. Cần kết luận về OpenRouter balance/auto-recharge/key-level cap, AI-owner corpus identity, OCR provider mapping, SMTP MVP credential và service-account/Secret Manager bindings trước Checkpoint C.

### Deployment/runtime sequence (chưa thực thi)

Sau khi đạt provisioning gates và nhận TL phê duyệt, dùng các script hiện có ở chế độ dry-run trước, không gọi deploy trực tiếp từ command dưới đây:

1. Tạo local signing keys trong thư mục được bảo vệ bằng `python tasks/testing/provision_service_jwt.py --output-dir <secure-local-dir> --inline-public-keys`; sau khi secret objects/permissions được owner kiểm tra mới dùng `upload_mvp_signing_secrets.py --apply`.
2. Render Cloud Run env từ safe origins bằng `render_cloudrun_envs.py`; render migration/jobs, task queues, reconciliation schedules và `cloudrun_iam_bindings.py` rồi review mọi principal/role.
3. Build immutable image digests; render private service profiles cho Core, Document, Learning, Notification, AI; render Gateway+Web manifest riêng.
4. Provision isolated Neon PG16 project/databases, apply migrations bằng migration identity, kiểm tra không cross-service CONNECT/ownership, persistent ledger/outbox và backups.
5. Chỉ sau health/IAM/JWT smoke thành công mới apply Cloud Run IAM/services/jobs/queues/GCS/Secret Manager; Gateway ingress mở cuối cùng.
6. Runtime acceptance tuần tự: auth/classroom → Document upload/ingestion/version → Tutor citation/revocation → Learning/D6/submission/grading → Notification/outbox → restart/fencing/recovery → backup/restore. Real inference chạy riêng, một request smoke, sau khi provider spending/auto-recharge/quota gates được xác minh. Full cross-service E2E, PostgreSQL 16, DocAI/Cohere, budget safeguards và stop/rollback chưa được chạy.

Verdict **NOT READY FOR CHECKPOINT C+D**: code blocker budget-ledger đã sửa; GCP account/project/budget, provider billing, OCR adapter contract và PG16 runtime gates còn mở. Không có resources tạo/đổi, plan upgrade, paid inference hoặc Production access.

## Tiếp tục remediation — 2026-12-04

Mục này cập nhật các trạng thái implementation của báo cáo trước; các runtime gates chưa xác minh vẫn giữ nguyên.

| Finding | Trạng thái | Kết quả và phần còn thiếu |
|---|---|---|
| DEP-RV01 | PARTIAL | Năm services có Cloud Tasks wake-up sau commit và lệnh reconciliation giới hạn cho một số job; Learning schedule deadline nhưng giới hạn Cloud Tasks 30 ngày và enqueue failure vẫn cần reconciliation. AI QuizJob độc lập và recovery tự động chưa bao phủ. Document reconciliation loại trừ HTTP 409 hold. |
| DEP-RV02 | PARTIAL | Embedding OpenAI-compatible và reranker HTTP có budget và tests giả lập; provider contract chưa được duyệt, OCR/VLM chưa nối. Cloud Run ingestion bị giữ pending trước claim để ngăn OCR local, kể cả native text. |
| DEP-RV03 | PARTIAL | Encoder identity/dimension/normalization được đưa vào profile và compatibility check hiện có; versioned re-index thực tế, citation/revocation sau đổi model chưa chạy. |
| DEP-RV04 | PARTIAL | LLM/embedding/rerank dùng ledger chung, reservation làm tròn lên và giữ UNKNOWN; OCR/VLM chưa được bao phủ, PostgreSQL concurrency/restart chưa chạy. |
| DEP-RV05 | PARTIAL | `OnDemandClamAVScanner` chạy subprocess giới hạn, fail-closed; chưa kiểm tra scanner thật, signature refresh/freshness hoặc Cloud Run volume. |
| DEP-RV06 | PARTIAL | Có gateway Cloud Run image/config, Document scanner image và script migration job; thiếu full private service profile, IAM wiring và upload 50 MB. Docker daemon không khả dụng. |
| DEP-RV07 | PARTIAL | GCS kiểm checksum khi đọc, cố định generation và giới hạn kích thước; tests fake, runtime IAM/recovery chưa chạy. |
| DEP-RV08 | PARTIAL | Inventory secret/identity trong runbook và script migration job có dry-run; Neon roles, scoped IAM và provisioning end-to-end chưa hoàn tất. |
| DEP-RV09 | PARTIAL | Script ingress/queue có dry-run và project cố định; Scheduler, drain, AI kill switch, resume reconciliation chưa tự động và chưa runtime test. |
| DEP-RV10 | PASS | `packages/service-auth/build/` là bản sao package sinh ra khi build; đã thêm ignore riêng, giữ nguyên thư mục có sẵn. |

Kiểm thử offline Python 3.12: shared Service Auth Cloud Tasks + IAM 9 passed; Core notification contract/delivery/dispatch 25 passed; Notification inbox/worker 17 passed; Document scanner/GCS/local storage 44 passed, Document dispatch/ingestion 18 passed; Learning outbox/worker 11 passed; AI budget/embedding/rerank/LLM/indexing 61 passed, AI Cloud Run ingestion gate 6 passed, AI dispatch 5 passed; deployment scripts 18 passed. Các con số là theo từng bộ thực chạy, không cộng chéo các lần chạy có overlap. Ruff trên file thay đổi được các nhóm chạy đạt; `git diff --check` cần chạy lại cho diff cuối. GCP/Neon, PostgreSQL 16, Docker image, ClamAV thật và AI inference thật NOT RUN. Không tạo resources, không gọi paid API.

## Checkpoint C+D — runtime triển khai riêng — 2026-12-05

### Tài nguyên và phạm vi

- Project MVP riêng: `lumi-mvp-se2026-20261205`, region `asia-southeast1`; không sửa project Core đang chạy `pelagic-cat-492008-i2`, staging hay Production.
- Đã tạo budget alert toàn project `$2/tháng` và Cloud Run spend cap riêng `$0.25/tháng`. Budget toàn project chỉ cảnh báo; Cloud Run cap không bao gồm GCS, Secret Manager, Artifact Registry, Cloud Tasks/Scheduler, Cloud Build hay AI provider. Actual billing export chưa cập nhật/xác minh; không khẳng định actual spend.
- Đã tạo 13 service identities, 18 Secret Manager objects (database/SMTP/provider objects chưa có payload), 6 active versions cho 5 Service JWT keys và Core user JWT, 3 private GCS buckets, 5 Cloud Tasks queues, Artifact Registry `lumi-mvp`; đã gắn 37 bucket/queue/task/scheduler/secret access bindings scoped theo service. Mọi lệnh nhắm project MVP riêng.
- Đã đọc lại metadata của cả 3 buckets: `ASIA-SOUTHEAST1`, uniform bucket-level access `true`, public access prevention `enforced`. Bucket IAM không cấp public principal.
- Năm Cloud Tasks queues đã xác minh ở trạng thái `PAUSED`, mỗi queue rate/concurrency cap `1/1`; hiện chưa có Cloud Scheduler job, Cloud Run service/job hoặc queue task. Ba bucket dữ liệu đều 0 bytes.
- Cloud Build tạo image thành công cho Core, Document, Learning, Notification, AI, Web và Gateway. Gateway build đầu thiếu `gateway/cloudrun.conf` do `.dockerignore`; đã bổ sung allowlist và build lại thành công. Web build đầu bị dừng khi context 588 MiB; `apps/web/.gcloudignore` thu nhỏ context thực chạy còn 2.5 MiB, sau đó build thành công. Build identity thiếu quyền source bucket đã được giới hạn bằng bucket-scoped `objectViewer`; Artifact Registry writer gắn vào repo MVP và Cloud Logging writer gắn trong project MVP.
- Chưa deploy Cloud Run service/job/revision; Gateway ingress chưa mở. Chưa có database/role/connection từ Neon trong GCP. Chưa chạy migration, health/readiness, runtime smoke, E2E, backup/restore hoặc performance test.

### Core hiện hữu và AI stack

- Core staging hiện hữu trả health/readiness và OpenAPI, nhưng `/internal/v1/auth/introspect` và `/internal/v1/authorization/check` trả 404 trong read-only probe. Integration HEAD cần hai contract này; do đó không dùng Core staging trong MVP hiện tại và không sửa staging/Production. Cần deploy Core từ integration source vào project MVP hoặc AI/Core owner thống nhất contract.
- Đề xuất LLM ngắn gọn để TL duyệt: OpenRouter `openai/gpt-5.5-20260423`, provider `openai/flex`, không fallback; application ledger cap `$2.50` riêng. Embedding/reranking/OCR giữ provider-specific adapters và corpus identity theo DEP-D11/owner decisions; không bật local neural inference, không gửi paid inference trong checkpoint này.
- Chưa provision AI provider secret, chưa xác minh account hard limit/auto-recharge/quota trong lượt này, chưa phát sinh inference.

### Acceptance gates

| Gate | Trạng thái | Evidence / việc còn lại |
|---|---|---|
| Billing/project isolation | PARTIAL | Project, budget alert và Cloud Run cap đã tạo riêng; actual spend/late billing và dịch vụ ngoài cap chưa đo. |
| Secret/IAM/GCS/Queues | PARTIAL | Resource metadata và scoped bindings tạo thành công; cần kiểm tra effective access trong Cloud Run. |
| Immutable image builds | PASS | Bảy image có SHA-256 digest; không chứng minh readiness/runtime behavior. |
| Neon PG16 runtime | BLOCKED | Project Free riêng PG16 tồn tại; owner URL và 28 unit tests sẵn sàng. Provisioner resume đã tạo Core DB owner `neondb_owner` và roles. Migration role cần DB-level CREATE để tạo schema, rồi USAGE+CREATE trong schema; runtime chỉ USAGE+DML. Chưa có URL versions/migration; còn retest provisioning/resume. |
| Core staff invitation bootstrap | BLOCKED | `.testing/mvp-smtp.env` đã tạo dạng template nhưng chưa có giá trị. Business Rules/API yêu cầu SMTP cho staff invitation/reset; không dùng credential staging/Production. |
| AI external inference | BLOCKED | Chưa bật provider key hoặc kiểm tra account cap, auto-recharge, RPM/TPM; cần provider safety gate. |
| Cloud Run deployment/readiness | NOT RUN | Không deploy service/job; không claim health/readiness. |
| Cross-service E2E / 2–3 users | NOT RUN | Chưa có stack runtime, database, seed/SMTP. |
| Actual costs | NOT VERIFIED | GCP billing lag; `$2` là alert, `$0.25` chỉ Cloud Run cap, không phải hard all-in cap. |
| Overall MVP | BLOCKED | Neon owner URL hiện có; SMTP credential riêng còn thiếu. Cần hoàn tất resume Neon provisioning, nạp DB URLs, chạy migrations; tiếp tục private services/IAM smoke rồi mới Gateway. |

Image digests gắn tag source/runtime tương ứng với code ở `df1c738` (không thay đổi application source sau các build; commits `f035423`/`df1c738` chỉ sửa build ignore/context):

| Component | SHA-256 digest |
|---|---|
| Core | `sha256:8295dbac1a7e471ac925ea23d9b475cbdd3045f6466fc9e8a1e8c09b3c8dfa59` |
| Document | `sha256:04e6626c7d2f7cc98b0fc8fe414c58be3b8ba22f8b63f78bfa520e79a24d649d` |
| Learning | `sha256:5ea50e33d9ac7ef6588a3fa80809fb354f8851e64aa1dc205b8caf8b0edd5545` |
| Notification | `sha256:d93d5350511d34e5229d4b29bb851b78bc97b62434c5ba0a01ca5e1fbcf84ab5` |
| AI | `sha256:93f653a0e38d15d2608faada4a0eea6404bf9f3102cf87352a9c8dfad0f1e72f` |
| Web | `sha256:60378789c0254ec8c3ecdb59b8803bd5ac0ea33a8a8ac1471e694e49c4111dd9` |
| Gateway | `sha256:04e6857436fee753ce4818165e90bfe0ce74037672ea180d3099846097ec6ca3` |

Narrow local evidence lượt này: kết hợp provisioning/gcloud Windows, Service JWT Windows ACL, bucket provisioning và Neon provisioner **116 targeted tests PASS trên Python 3.12.16**. Đây là unit/config/script evidence, không phải PostgreSQL integration. Gateway profile 4 tests PASS; Web source scan không thấy `.testing`, `.env`, `.key` hoặc `.pem`; Docker daemon local không khả dụng. Git commits đã push trong lượt này gồm `5ff31d3`, `dda2cc4`, `f035423`, `df1c738`, `431fb70`, `6169371`.

## Checkpoint D — runtime acceptance update (2026-12-06)

Git baseline `e78422c77cc3ac5115577e148987f13038858bc1` was fetched and pulled with `--ff-only`; local branch was current. The latest runtime evidence, detailed acceptance matrix and continuation requirements are in [13_TEAM_CONSOLIDATION_REPORT.md, Section 24](13_TEAM_CONSOLIDATION_REPORT.md#24-phase-6-checkpoint-d--runtime-gates-and-data-readiness-2026-12-06).

**Verified:** isolated MVP services Ready; Admin and one active synthetic Student sign-in; Student-to-Admin route denial; notification-list retrieval (empty); actual MVP ON/OFF controls. ON exposed Gateway (HTTP 200), resumed five queues and five reconcile schedules. OFF set internal Gateway ingress (external HTTP 404), paused all queues/schedules and kept AI external provider false/LLM disabled. Current temporary test state is Gateway public, queues RUNNING, periodic schedules PAUSED, AI inference disabled. No paid AI request or Production change.

**PARTIAL/BLOCKED:** there are two student accounts (one active demo and one pending), one Admin and no active Teacher, academic year, homeroom, course class or subject catalog. Therefore upload/index/citation, Teacher Tutor, assignment, D6 assessment, grading, analytics, notification delivery, revocation/cross-class isolation and two-student E2E were not run. Teacher invitation requires an approved recipient and user activation. AI Tutor with real citation remains blocked on provider credential/quota approval. PostgreSQL 16 test suites, recovery/fencing, backup/restore, load and actual billing cost remain open. **Checkpoint D partial; MVP NOT READY for acceptance.**
