# Runbook vận hành Lumi MVP trên Cloud Run

Tài liệu trạng thái chuẩn bị. Môi trường MVP chưa provision; không chạy các lệnh này với project/credentials production. Cloud provisioning chỉ được bắt đầu sau khi billing/quota gates trong `16_CLOUD_NATIVE_DEPLOYMENT_REPORT.md` đạt.

## Trạng thái hiện tại

- Chưa có Cloud Run MVP services, GCS bucket, Task queues, Neon MVP databases hoặc MVP secrets.
- Có script giới hạn để chuẩn bị migration jobs và điều khiển Gateway ingress/queues; chỉ được kiểm tra offline, chưa xác minh cloud runtime.
- Cloud Run IAM transport implementation chưa chứng minh permission bindings thực tế.

## Inventory dự kiến cho MVP

Các tên dưới đây là inventory dành riêng cho MVP, chưa được tạo và chưa phải bằng chứng IAM đã cấu hình. Dùng cùng project được duyệt, region và resource IDs xác nhận trước khi provision.

| Loại | Tên dự kiến | Nguồn / quyền sử dụng |
|---|---|---|
| Cloud Run services | `lumi-mvp-gateway`, `lumi-mvp-core`, `lumi-mvp-document`, `lumi-mvp-learning`, `lumi-mvp-notification`, `lumi-mvp-ai` | Chỉ Gateway public; service accounts riêng và IAM invoker theo caller graph. |
| Runtime service accounts | `lumi-mvp-gateway`, `lumi-mvp-core`, `lumi-mvp-document`, `lumi-mvp-learning`, `lumi-mvp-notification`, `lumi-mvp-ai` | Identity GCP riêng; không tạo JSON private key. |
| Migration identity | `lumi-mvp-migration` | Tách runtime; quyền DB và secret chỉ cho migration đang chạy. |
| DB URL secrets | `lumi-mvp-core-database-url`, `lumi-mvp-document-database-url`, `lumi-mvp-learning-database-url`, `lumi-mvp-notification-database-url`, `lumi-mvp-ai-database-url` | Neon credentials riêng; mỗi runtime chỉ đọc URL của mình. Migration URL/role riêng cần xác minh hỗ trợ Neon. |
| Migration DB URL secrets | `lumi-mvp-core-migration-database-url`, `lumi-mvp-document-migration-database-url`, `lumi-mvp-learning-migration-database-url`, `lumi-mvp-notification-migration-database-url`, `lumi-mvp-ai-migration-database-url` | Neon migration roles riêng; chỉ identity `lumi-mvp-migration` được đọc. Chưa provision. |
| Service JWT signing secrets | `lumi-mvp-core-service-jwt-key`, `lumi-mvp-document-service-jwt-key`, `lumi-mvp-learning-service-jwt-key`, `lumi-mvp-notification-service-jwt-key`, `lumi-mvp-ai-service-jwt-key` | Agent sinh 5 cặp RSA độc lập khi gates đạt; private key mount theo `*_SERVICE_JWT_PRIVATE_KEY_FILE`. Public trust map là cấu hình. |
| User JWT | `lumi-mvp-core-user-jwt-secret` | Agent sinh cryptographically secure secret, cấp riêng Core. |
| Legacy internal secret | `lumi-mvp-core-legacy-internal-secret` | Chỉ nếu legacy Core dependency còn được kích hoạt; kiểm tra caller graph và loại bỏ dependency trước khi kết luận cần provision. Không thay Service JWT. |
| SMTP | `lumi-mvp-smtp-password` | Technical Lead cung cấp qua Secret Manager khi MVP account riêng sẵn sàng; Core cần cho staff invitation/reset. |
| AI | `lumi-mvp-ai-provider-key` | Chỉ tạo sau khi owner/TL duyệt provider, model, quota, privacy và budget; nếu nhiều provider cần secret riêng theo provider. |
| Storage / registry | `lumi-mvp-documents`, `lumi-mvp-ai-artifacts`, `lumi-mvp-images` | Tên bucket phải kiểm tra global uniqueness; Artifact Registry repository và bucket IAM cần kiểm tra riêng. |
| Neon | `lumi_mvp_core`, `lumi_mvp_document`, `lumi_mvp_learning`, `lumi_mvp_notification`, `lumi_mvp_ai` | Năm database và roles riêng dự kiến; quyền tạo database/role và quota chưa xác minh. |

Worker Jobs, Cloud Tasks queues, migration Jobs và bindings cụ thể còn phụ thuộc implementation dispatcher và deployment profile; không suy luận rằng inventory trên đã đủ để triển khai an toàn. Không gửi SMTP/API secret qua chat.

`python tasks/testing/cloudrun_migration_jobs.py --service <service> --region <region> --image <artifact-registry-digest>` chỉ in lệnh Cloud Run Job definition. `--apply` yêu cầu xác nhận billing/quota/isolation và chỉ triển khai definition, không execute migration. Script dùng project cố định và secret migration riêng; image build, working directory, quyền, Neon và Job runtime chưa kiểm tra. Không dùng `--apply` trước khi toàn bộ gates Checkpoint C đạt.

`python -m tasks.testing.cloudrun_service_profiles --service <service> --region <region> --image <artifact-registry-digest> --environment-file <config.yaml>` chỉ in lệnh backend private với secret references và service account MVP. File YAML chỉ chứa configuration, không chứa secret; cần cung cấp URL nội bộ, trust map, GCS, budget và key file path phù hợp. Profile chưa thiết lập IAM bindings hoặc worker, chưa deploy hay runtime test.

## Trước khi bật MVP

1. Xác nhận project `pelagic-cat-492008-i2` và billing credits/quota/cost; chỉ dùng tài nguyên có prefix `lumi-mvp-`. Không chỉnh service, IAM, database hoặc secret hiện tại.
2. Tạo service accounts độc lập cho Gateway, Core, Document, Learning, Notification, AI và migration/bootstrap; quyền invocation chỉ từ caller cần thiết, Secret Accessor theo từng secret, Storage quyền bucket-scoped.
3. Tạo GCS bucket private, bật object version/retention theo owner-approved policy (không tự đặt retention), upload original/quarantine/index qua service identity; không public ACL.
4. Tạo isolated Neon MVP project/branch/databases và runtime roles; kiểm tra Postgres version, extensions, TLS, connection limit, pooling, migration grants, cross-database denial. Không copy production data.
5. Tạo Secret Manager versions từ local secure generation hoặc owner-provided credential flow. Private keys mount thành file, quyền đọc tối thiểu. Không log secret payload. SMTP là MVP credential riêng. Chưa provision AI secret khi exact model/budget/provider approval còn thiếu.
6. Build immutable image SHAs, scan dependencies, apply migrations bằng bootstrap identity, verify readiness/IAM before enabling public Gateway.

## MVP ON/OFF: điều khiển ingress và queues

`python tasks/testing/cloudrun_mvp_switch.py off --region <region> --queue lumi-mvp-<queue>` in kế hoạch mặc định; `on` in kế hoạch khôi phục. Có thể lặp `--queue` cho từng queue MVP. Khi `--apply` cùng `--billing-quota-and-isolation-verified`, script cố định project MVP, chặn ingress Gateway trước rồi pause queues; ON resume queues trước rồi khôi phục ingress Gateway. Mỗi lệnh có timeout; lỗi dừng chuỗi, operator cần kiểm tra trạng thái từng resource trước khi thử lại. Không chạy khi gates chưa đạt.

Script chỉ điều khiển ingress và các queue được chỉ định. Scheduler, task dispatch trước enqueue, active job drain, AI kill switch và bounded reconciliation sau ON phải được vận hành riêng; chưa có automation đầy đủ và chưa được runtime-verified. Ingress `internal` vẫn cho phép caller nội bộ đủ quyền, không chứng minh không có compute. Không xóa state.

## MVP ON (chưa hoàn chỉnh)

- Giữ private backend services; chỉ expose Gateway.
- Enable Gateway ingress sau khi service invoker policy, app JWT, CSRF/session, health/readiness và database isolation test PASS.
- Enable Cloud Tasks dispatch và bounded workers chỉ khi durable outbox/recovery path đã được runtime-verified.
- Bật AI feature/provider chỉ sau approval và budget ledger/provider usage path phù hợp với đúng mọi modality.

## MVP OFF (chưa hoàn chỉnh)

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
- Task enqueue failure: durable database job/outbox remains source of truth; reconciliation dispatcher chưa được triển khai nên operator giữ queue paused và yêu cầu xử lý có kiểm soát.

## Sau khi tắt

Không xóa tài nguyên/dữ liệu để tiết kiệm chi phí nếu chưa có retention/deletion approval. Kiểm tra traffic 0, queues paused, worker executions dừng, pending jobs còn nguyên, database/GCS không có thao tác production và ghi nhận actual billing. Operator vẫn phải xử lý Scheduler, drain và reconciliation; cần runtime test trước acceptance.
