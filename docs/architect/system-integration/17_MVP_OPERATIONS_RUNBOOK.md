# Runbook vận hành Lumi MVP trên Cloud Run

Tài liệu trạng thái chuẩn bị. Môi trường MVP chưa provision; không chạy các lệnh này với project/credentials production. Cloud provisioning chỉ được bắt đầu sau khi billing/quota gates trong `16_CLOUD_NATIVE_DEPLOYMENT_REPORT.md` đạt.

## Trạng thái hiện tại

- Chưa có Cloud Run MVP services, GCS bucket, Task queues, Neon MVP databases hoặc MVP secrets.
- Không có deploy/ON/OFF script đã được xác minh; thao tác Cloud Console/CLI dưới đây là nguyên tắc vận hành, không phải lệnh chạy sẵn.
- Cloud Run IAM transport implementation chưa chứng minh permission bindings thực tế.

## Trước khi bật MVP

1. Xác nhận project `pelagic-cat-492008-i2` và billing credits/quota/cost; chỉ dùng tài nguyên có prefix `lumi-mvp-`. Không chỉnh service, IAM, database hoặc secret hiện tại.
2. Tạo service accounts độc lập cho Gateway, Core, Document, Learning, Notification, AI và migration/bootstrap; quyền invocation chỉ từ caller cần thiết, Secret Accessor theo từng secret, Storage quyền bucket-scoped.
3. Tạo GCS bucket private, bật object version/retention theo owner-approved policy (không tự đặt retention), upload original/quarantine/index qua service identity; không public ACL.
4. Tạo isolated Neon MVP project/branch/databases và runtime roles; kiểm tra Postgres version, extensions, TLS, connection limit, pooling, migration grants, cross-database denial. Không copy production data.
5. Tạo Secret Manager versions từ local secure generation hoặc owner-provided credential flow. Private keys mount thành file, quyền đọc tối thiểu. Không log secret payload. SMTP là MVP credential riêng. Chưa provision AI secret khi exact model/budget/provider approval còn thiếu.
6. Build immutable image SHAs, scan dependencies, apply migrations bằng bootstrap identity, verify readiness/IAM before enabling public Gateway.

## MVP ON (chưa executable)

- Giữ private backend services; chỉ expose Gateway.
- Enable Gateway ingress sau khi service invoker policy, app JWT, CSRF/session, health/readiness và database isolation test PASS.
- Enable Cloud Tasks dispatch và bounded workers chỉ khi durable outbox/recovery path đã được runtime-verified.
- Bật AI feature/provider chỉ sau approval và budget ledger/provider usage path phù hợp với đúng mọi modality.

## MVP OFF (chưa executable)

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

Không xóa tài nguyên/dữ liệu để tiết kiệm chi phí nếu chưa có retention/deletion approval. Kiểm tra traffic 0, queues paused, worker executions dừng, pending jobs còn nguyên, database/GCS không có thao tác production và ghi nhận actual billing. Việc bật/tắt MVP hiện cần operator thao tác thủ công; trước runtime acceptance phải thay phần trạng thái này bằng script an toàn có dry-run, explicit MVP project allowlist, timeout, structured output và tests.
