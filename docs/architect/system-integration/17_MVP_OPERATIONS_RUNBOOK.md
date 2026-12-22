# Runbook vận hành Lumi MVP trên Cloud Run

Tài liệu vận hành cho project MVP cô lập `lumi-mvp-se2026-20261205` tại `asia-southeast1`; tuyệt đối không dùng project/Core staging hoặc Production. **Trạng thái mới nhất:** xem [Phase 6 Checkpoint D, Section 24](13_TEAM_CONSOLIDATION_REPORT.md#24-phase-6-checkpoint-d--runtime-gates-and-data-readiness-2026-12-06). Snapshot và inventory kế hoạch cũ bên dưới không phải as-built; không chạy lại lệnh provision/bootstrap từ trạng thái cũ.

## Trạng thái hiện tại (cập nhật 2026-12-23)

- **Public Production:** `https://lumiforbrightfuture.io.vn` (Vercel Production, `Ignored Build Step = Automatic` tự deploy từ `main`) đi qua `lumi-mvp-gateway` vào 5 Cloud Run backend services (`lumi-mvp-core`, `lumi-mvp-document`, `lumi-mvp-learning`, `lumi-mvp-notification`, `lumi-mvp-ai`) tại `asia-southeast1`. Backend direct requests không có IAM token trả `403`.
- **Auto-freeze & Tối ưu chi phí (\$0 idle):**
  - Toàn bộ 6/6 Cloud Run services cấu hình `minScale = 0` (cả cấp service lẫn revision), `cpu-throttling = true`, `--cpu-boost`.
  - 5/5 Cloud Scheduler `reconcile` jobs (`core`, `document`, `learning`, `notification`, `ai`) đang ở trạng thái `PAUSED` để tránh đánh thức Cloud Run và Neon Postgres ngoài giờ dùng.
  - `lumi-mvp-document-worker` tự đặt delayed Cloud Tasks (`schedule_time`, lần đầu +12s, tối đa 20 lần) khi ingestion `ACCEPTED/PROCESSING` nên luồng upload → OCR → `SUCCEEDED` hoàn toàn tự động theo sự kiện mà không cần bật cron.
  - **ClamAV auto-refresh:** job `lumi-mvp-clamav-refresh-schedule` (`ENABLED`, lịch `0 3 */3 * *` giờ VN — 3 ngày/lần) tự làm mới chữ ký ClamAV vào GCS (không đánh thức Neon Postgres); `DOCUMENT_MALWARE_SIGNATURES_MAX_AGE_SECONDS = 604800` (7 ngày).
- **Neon PostgreSQL 16:** 5 database riêng (`core`, `document`, `learning`, `notification`, `ai`) đã chạy đủ migrations mới nhất (bao gồm `document` migrations `0003` & `0004` cho `personal_notes` và `document_bookmarks`).
- **AI / RAG / OCR Production:**
  - **Vision OCR:** `google/gemini-3.8-flash` (Google Vertex qua OpenRouter, độ phân giải `1600px`, giữ nguyên thứ tự dòng, mô tả hình học; kết hợp LibreOffice chuyển file Office sang PDF trước khi OCR & xem trước).
  - **Tutor Chat:** `openai/gpt-5.5` (flex tier); **Embedding:** `openai/text-embedding-3-small`; **Reranker:** `cohere/rerank-5-fast`.
  - **Kiểm soát ngân sách:** OpenRouter budget ledger khóa ở trần `\$2.50` (có job `lumi-mvp-ai-budget-reconcile-tc01` xử lý hold `UNKNOWN`); GCP spend cap dự án và Cloud Run đặt ở `162,000 VND` (`\$6.00/tháng`).
- **Dữ liệu Production hiện có:** đủ 3 vai trò (`ADMIN`, `LECTURER`, `STUDENT`), năm học `2026-2027` HK1, môn Toán, các lớp khối 6 (`Toán 6`, `Toán 6A-P6-DEMO`, `Toán 6B-P6-CROSS-DEMO`) và 5 lớp khối 10–12 (`10A1`, `10A2`, `11A1`, `11A2`, `12A1`) cùng tài liệu đã OCR & lập chỉ mục sẵn sàng cho AI Tutor.

## Inventory dự kiến (planning snapshot, không phải as-built)

Đây là inventory kế hoạch ban đầu, không phải as-built và không phải bằng chứng IAM đã cấu hình. Trạng thái thực tế hiện hành được ghi ở Section 24 của consolidated report; chỉ chạy provision khi có quyết định mới.

| Loại | Tên dự kiến | Nguồn / quyền sử dụng |
|---|---|---|
| Cloud Run services | `lumi-mvp-gateway`, `lumi-mvp-core`, `lumi-mvp-document`, `lumi-mvp-learning`, `lumi-mvp-notification`, `lumi-mvp-ai` | Chỉ Gateway public; service accounts riêng và IAM invoker theo caller graph. |
| Runtime service accounts | `lumi-mvp-gateway`, `lumi-mvp-core`, `lumi-mvp-document`, `lumi-mvp-learning`, `lumi-mvp-notification`, `lumi-mvp-ai` | Identity GCP riêng; không tạo JSON private key. |
| Migration identity | `lumi-mvp-migration` | Tách runtime; quyền DB và secret chỉ cho migration đang chạy. |
| Scheduled reconciler identities | `lumi-mvp-core-scheduler`, `lumi-mvp-document-scheduler`, `lumi-mvp-learning-scheduler`, `lumi-mvp-notification-sched`, `lumi-mvp-ai-scheduler` | OAuth identity từng service; Notification ID rút gọn theo giới hạn 30 ký tự GCP. Chỉ `roles/run.invoker` trên reconcile Job tương ứng. |
| ClamAV refresh identity | `lumi-mvp-clamav-refresh` | Chỉ ghi bucket signature snapshot; Document runtime chỉ đọc snapshot. |
| DB URL secrets | `lumi-mvp-core-database-url`, `lumi-mvp-document-database-url`, `lumi-mvp-learning-database-url`, `lumi-mvp-notification-database-url`, `lumi-mvp-ai-database-url` | Secret objects đã tạo, chưa có versions. Neon credential runtime riêng; mỗi service chỉ đọc URL của mình. |
| Migration DB URL secrets | `lumi-mvp-core-migration-database-url`, `lumi-mvp-document-migration-database-url`, `lumi-mvp-learning-migration-database-url`, `lumi-mvp-notification-migration-database-url`, `lumi-mvp-ai-migration-database-url` | Secret objects đã tạo, chưa có versions. Migration roles riêng; chỉ identity `lumi-mvp-migration` được đọc. |
| Service JWT signing secrets | `lumi-mvp-core-service-jwt-key`, `lumi-mvp-document-service-jwt-key`, `lumi-mvp-learning-service-jwt-key`, `lumi-mvp-notification-service-jwt-key`, `lumi-mvp-ai-service-jwt-key` | Agent sinh 5 cặp RSA độc lập khi gates đạt; private key mount theo `*_SERVICE_JWT_PRIVATE_KEY_FILE`. Public trust map là cấu hình. |
| User JWT | `lumi-mvp-core-user-jwt-secret` | Agent sinh cryptographically secure secret, cấp riêng Core. |
| Legacy internal secret | `lumi-mvp-core-legacy-internal-secret` | Chỉ nếu legacy Core dependency còn được kích hoạt; kiểm tra caller graph và loại bỏ dependency trước khi kết luận cần provision. Không thay Service JWT. |
| SMTP | `lumi-mvp-smtp-password` | Technical Lead cung cấp qua Secret Manager khi MVP account riêng sẵn sàng; Core cần cho staff invitation/reset. |
| AI provider key | `lumi-mvp-ai-openrouter-key` | Dùng chung cho LLM, embedding, reranking và OCR; chỉ AI runtime/worker được cấp accessor. Không tạo key riêng cho từng modality. |
| Storage / registry | `lumi-mvp-documents`, `lumi-mvp-ai-artifacts`, `lumi-mvp-images`, `lumi-mvp-clamav-signatures` | Tên bucket phải kiểm tra global uniqueness; Artifact Registry repository và bucket IAM cần kiểm tra riêng. |
| Neon | `lumi_mvp_core`, `lumi_mvp_document`, `lumi_mvp_learning`, `lumi_mvp_notification`, `lumi_mvp_ai` | Project Free riêng và PostgreSQL 16 đã xác minh. Core DB/roles đã tạo; grants/URL versions chưa hoàn tất. Resume bằng `.testing/mvp-db-urls`; DB-level/schema CREATE chỉ cho migrator, runtime USAGE+DML, rồi xác minh cross-service denial. Database ownership giữ ở `neondb_owner`, không giao cho app roles. |
| Cloud Tasks queues | `lumi-mvp-core-tasks`, `lumi-mvp-document-tasks`, `lumi-mvp-learning-tasks`, `lumi-mvp-notification-tasks`, `lumi-mvp-ai-tasks` | Rate-limited queues; source service account có Enqueuer chỉ trên queue tương ứng. |
| Cloud Scheduler jobs | `lumi-mvp-core-reconcile`, `lumi-mvp-document-reconcile`, `lumi-mvp-learning-reconcile`, `lumi-mvp-notification-reconcile`, `lumi-mvp-ai-reconcile` | Hourly bounded jobs (100 rows/service/cycle); pause khi MVP OFF. Schedulers có role invoker riêng trên reconcile jobs. |

Không gửi SMTP/API secret qua chat. Các tên này phải được đối chiếu với account/quota và env files trước khi provision.

Provisioner ký số offline: `python tasks/testing/provision_service_jwt.py --output-dir <secure-local-dir> --inline-public-keys`. Nó tạo năm cặp RSA tách biệt, `core-user-jwt.secret` riêng và public trust maps inline; `testing.env` chứa nhiều credential local, **không** dùng trực tiếp làm Cloud Run env. Sau khi Secret Manager secret objects đã được tạo, `python tasks/testing/upload_mvp_signing_secrets.py --output-dir <secure-local-dir> --apply --billing-quota-and-isolation-verified` chỉ upload năm private keys và Core user secret, không log payload.

Tạo các environment profiles không chứa secret bằng `python tasks/testing/render_cloudrun_envs.py --generated-env <secure-local-dir>/testing.env --service-origins <origins.json> --web-origin <https-origin> --region <region> --document-bucket <bucket> --ai-bucket <bucket> --clamav-bucket <bucket> --output-dir <secure-config-dir>`. `origins.json` chứa URL `.run.app` thực lấy từ Cloud Run sau bootstrap revision. Profiles chỉ copy public key trust, origin, GCS/Cloud Tasks và runtime flags; database URLs, SMTP/provider payloads luôn được mount/ref riêng. Không commit các file được tạo.

`python tasks/testing/cloudrun_migration_jobs.py --service <service> --region <region> --image <artifact-registry-digest>` in Cloud Run migration Job; `--apply` cần billing/quota/isolation và migration identity/secret gates, chỉ deploy definition. Migration chỉ chạy với bước riêng sau khi DB MVP đã được provision và snapshot/backups theo acceptance policy được xác nhận.

`python tasks/testing/cloudrun_worker_jobs.py --service <service> --kind <worker-or-reconcile> --region <region> --image <artifact-registry-digest> --environment-file <worker-config.yaml>` render worker/reconciler Jobs với một task, retry 0 và giới hạn 600 giây. `python tasks/testing/cloudrun_task_queues.py --service <service> --region <region>` chuẩn bị queue rate/retry config. `python tasks/testing/cloudrun_reconciliation_schedules.py --service <service> --project-number <project-number> --region <region>` chuẩn bị hourly bounded reconciliation; Cloud Scheduler dùng OAuth service account riêng để gọi Cloud Run Jobs API. Năm schedules pause ở MVP OFF; lúc ON mỗi service reconciliation cycle mặc định tối đa 100 rows. Jobs bị giới hạn một lần dispatch mỗi giờ nên Cloud Tasks dedup key có thể dùng hourly cycle ID thay vì bị kẹt cùng identity quá 24h.

`python tasks/testing/cloudrun_clamav_job.py --image <immutable-document-image> --region <region> --environment-file <clamav-config.yaml>` prepares `lumi-mvp-clamav-refresh`, a bounded one-shot job. Sau deploy, operator triggers refresh bằng `gcloud run jobs execute lumi-mvp-clamav-refresh --project lumi-mvp-se2026-20261205 --region <region> --wait`; job tải signatures, xác minh rồi publish snapshot mới. Không cần chạy scheduler always-on.

Gateway/Web multi-container profile:

```sh
python tasks/testing/cloudrun_gateway_profile.py --project-number <project-number> --region <region> --gateway-image <nginx-digest> --web-image <next-digest> --config-file <gateway-config.yaml> --output gateway-service.yaml
gcloud run services replace gateway-service.yaml --project lumi-mvp-se2026-20261205 --region <region>
```

`tasks/testing/cloudrun_iam_bindings.py --project-number <project-number>` render backend caller, per-secret accessor, GCS bucket, queue enqueuer, Cloud Run Job invoker, Cloud Tasks agent and Scheduler identity bindings; `--apply` requires verified billing/quota/isolation. `tasks/testing/cloudrun_service_profiles.py --service <service> --image <digest> --region <region> --environment-file <service-config.yaml>` render private API deployment; `--apply` needs billing/quota/isolation and secret/IAM gates. Generated images must be immutable Artifact Registry digests. Per-service YAML keys follow actual settings env prefixes and contain no credential payloads; profile validates database secret mappings, JWT key mount path, public trust map, dispatch target and Cloud Run storage settings.

## Trước khi bật MVP

1. Project dành riêng cho MVP là `lumi-mvp-se2026-20261205`; xác nhận budget/spend cap/quota trước khi bật billing và chỉ dùng tài nguyên có prefix `lumi-mvp-`. Không chỉnh service, IAM, database hoặc secret ở project hiện hữu.
2. Tạo service accounts độc lập cho Gateway, Core, Document, Learning, Notification, AI và migration/bootstrap; quyền invocation chỉ từ caller cần thiết, Secret Accessor theo từng secret, Storage quyền bucket-scoped.
3. Tạo GCS bucket private, bật object version/retention theo owner-approved policy (không tự đặt retention), upload original/quarantine/index qua service identity; không public ACL.
4. Neon owner URL sau rotation chỉ lưu trong `.testing/neon-owner-url.txt`. Provision năm database/10 role và upload URL versions bằng `python -m tasks.testing.provision_neon_mvp_databases --owner-url-file .testing/neon-owner-url.txt --output-dir .testing/mvp-db-urls --apply --billing-quota-and-isolation-verified --upload-secret-versions`. Script chỉ target Neon `neondb_owner`/`neondb` với TLS, kiểm tra PostgreSQL 16, quyền owner, runtime DML-only, default grants và cross-service CONNECT denial; URL files được bảo vệ trong ignored Testing path. Không chạy nếu file trỏ sai project hoặc nếu role/database đã tồn tại.
5. Tạo Secret Manager versions từ local secure generation hoặc owner-provided credential flow. Private keys mount thành file, quyền đọc tối thiểu. Không log secret payload. SMTP là MVP credential riêng. Chưa provision AI secret khi exact model/budget/provider approval còn thiếu.
6. Build immutable image SHAs, scan dependencies, apply migrations bằng bootstrap identity, verify readiness/IAM before enabling public Gateway.

## MVP ON/OFF: điều khiển ingress và queues

`python tasks/testing/cloudrun_mvp_switch.py off --region <region> --queue <queue> --scheduler-job <scheduler> --worker-job <worker>` in kế hoạch mặc định; lặp flags cho năm services. `--apply` cần billing/quota/isolation gate; ingress Gateway bị đóng trước, Scheduler/queues pause, AI API/worker được chuyển sang model-disabled config, sau đó các execution worker đang chạy được cancel và durable records giữ lại tới bounded reconciliation. Cancellation không đảo side effect đã chạy và AI reservation vẫn giữ cost ceiling/UNKNOWN.

`on` resume queues, trigger mỗi bounded reconciliation job được truyền vào, resume Scheduler, và chỉ restore AI khi được truyền config đã duyệt cùng `--ai-provider-approval-verified`; cuối cùng mới mở Gateway. Config được áp dụng bằng update, giữ lại mounted secrets. Script không delete durable DB/GCS/job state. Ingress `internal` vẫn cho phép caller nội bộ đủ quyền; không chứng minh compute bằng zero. Trạng thái Scheduler/Cloud Tasks thực chưa runtime-tested.

## MVP ON (đã có controller, chưa runtime-verified)

- Giữ private backend services; chỉ expose Gateway.
- Enable Gateway ingress sau khi service invoker policy, app JWT, CSRF/session, health/readiness và database isolation test PASS.
- Enable Cloud Tasks dispatch và bounded workers chỉ khi durable outbox/recovery path đã được runtime-verified.
- Bật AI feature/provider chỉ sau approval và budget ledger/provider usage path phù hợp với đúng mọi modality.

## MVP OFF (đã có controller, chưa runtime-verified)

- Chặn request công khai mới tại Gateway bằng native traffic/config switch đã được kiểm thử; không đổi hoặc drain Production service.
- Pause Cloud Tasks queues/Scheduler nếu có; chờ active bounded jobs drain hoặc timeout theo policy được chấp thuận.
- Giữ DB rows/outbox/jobs/GCS durable state nguyên vẹn; không xóa bucket, DB hay secrets.
- Xác minh không còn task execution mới và pending jobs vẫn persisted. Restart kiểm chứng resume trước lần bật sau.

Cloud Run scale-to-zero, billing alerts, spend caps chưa xác minh, hoặc max instances không được xem là hard spending cap. Không bật tài nguyên có nguy cơ chi tiền ngoài hạn mức đã duyệt.

## Incident và recovery

- IAM/Service JWT failure: fail closed, giữ application JWT `Authorization`; Google ID token chỉ ở `X-Serverless-Authorization`. Không dùng `X-Service-Key`/Core user JWT secret để thay thế.
- GCS checksum/generation mismatch hoặc database pointer incompatibility: không serve index; giữ last-known-good pointer, enqueue recovery qua durable job sau khi owner-accepted.
- Provider timeout/usage unknown: giữ reservation UNKNOWN, kill switch khi ngân sách không thể xác minh; không retry mù.
- Malware scanner unavailable/signatures stale/timeout: reject/quarantine upload; không promote document active.
- Task enqueue failure: durable database job/outbox remains source of truth. Cloud Tasks dispatch và bounded reconciliation CLIs/schedules đã được triển khai; chúng chưa được kiểm thử trên Cloud Run/PostgreSQL 16. Giữ queues paused nếu trạng thái không rõ; chạy reconciler chỉ sau khi xác minh service/database health. Document reconciliation hold không tự release; yêu cầu operator/upstream reconciliation để xác minh remote execution trước khi resume.

## Sau khi tắt

Không xóa tài nguyên/dữ liệu để tiết kiệm chi phí nếu chưa có retention/deletion approval. Kiểm tra traffic 0, queues paused, worker executions dừng, pending jobs còn nguyên, database/GCS không có thao tác production và ghi nhận actual billing. Kiểm tra state của Scheduler, drain và reconciliation bằng gcloud; các lệnh có dry-run/apply gate nhưng cần runtime test trước acceptance.
