# Thiết kế triển khai Cloud Native cho Lumi MVP

Ngày cập nhật: 2026-12-03. Tài liệu này ghi nhận DEP-D01..09 đã được Technical Lead chấp thuận; các trạng thái triển khai bên dưới phản ánh code và quyền truy cập thực tế, không thay thế runtime acceptance.

## 1. Ranh giới và đích triển khai

Môi trường MVP mới chạy Web/BFF/Gateway công khai trên Cloud Run. Core, Document, Learning, Notification và AI là các service riêng, yêu cầu Cloud Run IAM đồng thời giữ nguyên User JWT hoặc Service JWT ở `Authorization`. Caller gắn Google ID token vào `X-Serverless-Authorization`; adapter hiện có lấy token từ metadata server, chỉ bật cho allowlist origin HTTPS và không ghi đè application token. Không tái sử dụng service/secret/IAM/db production.

```text
Internet -> lumi-mvp-gateway (Nginx + Next.js BFF, public)
                 | Cloud Run IAM token + application JWT
                 +--> Core / Document / Learning / Notification / AI (private)
                 +--> Cloud Tasks -> bounded authenticated worker endpoint/job
Services -> database riêng của service (Neon MVP) / GCS MVP bucket
AI API + workers -> PostgreSQL budget ledger + approved external provider only
```

Cloud Run container phải listen trên `0.0.0.0:$PORT`; filesystem chỉ là cache tạm, không phải nguồn dữ liệu bền vững. HTTP services scale-to-zero; worker chạy dạng request-triggered one-shot hoặc bounded Job. Cloud Tasks/trigger là tín hiệu đánh thức, còn database job/outbox là source of truth. Outbox dispatch/reconciliation chưa hoàn tất nên event-driven delivery hiện PARTIAL.

## 2. Provider discovery (giá công khai tra cứu 2026-12-03)

| Năng lực | Candidate và ID/endpoint | Giá tham khảo USD | Đánh giá / trạng thái |
|---|---|---:|---|
| LLM | OpenRouter alias `openai/gpt-5.5` (snapshot `openai/gpt-5.5-20260423`), `/api/v1/chat/completions` | Standard $5/M input, $30/M output; OpenAI Flex listed $2.50/$15 | TL-AC-04 existing config pins `openai/gpt-5.5` + `openai/flex`, no fallback; app budget/approval gates apply. Account safety/quota not verified and no inference called. |
| LLM | Gemini API `gemini-3.5-flash`, `generateContent` | $1.50/M input, $9/M output; free tier có data-use điều kiện, paid tier không dùng prompt để cải thiện sản phẩm | LOW-COST BALANCED; provider phụ thuộc Google AI API, không tự fallback. Chưa tích hợp. |
| LLM | OpenAI API model `gpt-5.5`, `/v1/responses` hoặc tương thích Chat Completions theo model docs | $5/M input, $30/M output; cached input có giá riêng | Lựa chọn trực tiếp, cùng mức niêm yết nhưng account/billing riêng. Chưa chọn. |
| Embedding | OpenAI `text-embedding-3-small`, `/v1/embeddings`, 1536 chiều mặc định, dimensions có thể yêu cầu | $0.02/M tokens | FREE-FIRST candidate nếu account có free quota; hiện giữ local encoder ở dev và chưa bật model/identity mới. Dimension/model đổi buộc re-index corpus version mới. |
| Embedding | Google `gemini-embedding-001` (text) / `gemini-embedding-2` (multimodal) | $0.15/M text tokens / $0.20/M text tokens ở Gemini Embedding 2 Standard | Free-tier data-use needs review. Chưa tích hợp/không tự chọn. |
| Reranking | Cohere `rerank-v5.0-fast` / `rerank-v5.0-pro` API | $0.02 / $0.05 trên 1M tokens theo Cohere GA post; account limit/billing basis phải xác nhận | Multilingual candidate, không cần re-index; Rerank hiện giữ local ở dev. Chưa tích hợp/chưa chọn. |
| OCR/VLM | Deterministic PDF text extraction hiện có; Google Document AI Enterprise OCR | 1,000 trang/tháng đầu miễn phí; sau đó $1.50/1,000 trang ở mức niêm yết tiêu chuẩn | Chỉ neural OCR cho scan/thiếu text; region/version và credit eligibility chưa xác minh. Gemini multimodal cũng là candidate, chưa chọn. |

Giá tham khảo USD, không gồm thuế, region/account tiers, egress, retries, cached/batch pricing hoặc biến động provider. Public price không chứng minh GCP credit eligibility hoặc quota tài khoản. Rerank 5 price basis/tokenization cần xác nhận trực tiếp trong account trước khi estimate/enable. Exact rates và IDs phải được revalidated trước provisioning.

### Cost envelope để ra quyết định (chỉ ước tính)

Không có document corpus/workload thực đo và không có provider approval nên đây là sizing scenario, không phải forecast billing:

| Kịch bản | Giả định minh họa | LLM OpenRouter GPT-5.5 theo public unit price |
|---|---|---:|
| Smoke | 1 document 10 trang; tối đa 100k embedding tokens; 5 tutor requests × 4k input/1k output | ~$0.175 LLM + ~$0.002 embedding; OCR chỉ nếu cần scan |
| Demo | 10 docs × 20 trang; 1M embedding tokens; 50 tutor requests × 8k/1.5k; 10 draft generations × 6k/2k | ~$5.15 LLM + ~$0.02 embedding; OCR phụ thuộc scan pages |
| Nhẹ 1 tháng | 30 docs × 20 trang; 3M embedding tokens; 300 tutor × 8k/1.5k; 50 generations × 6k/2k | ~$30 LLM + ~$0.06 embedding; chưa gồm rerank/OCR, retry, taxes, infrastructure |

Ước tính dùng standard GPT-5.5 public unit price (conservative vs OpenAI Flex price pinned in existing config) và giả định mọi request dùng trọn token cap: smoke = `5×(4k×$5 + 1k×$30)/1M`; demo cộng thêm 50 Tutor và 10 generation; tháng nhẹ cộng 300 Tutor và 50 generation. Đây không phải đề nghị nạp credit; API hiện disabled. FREE-FIRST: AI Studio free tier chỉ sau privacy review; deterministic OCR + hiện trạng local dev (không phù hợp Cloud Run). LOW-COST BALANCED: Gemini 3.5 Flash + embedding provider đã được đánh giá + rerank theo request; vẫn cần account/quota review. QUALITY-FIRST: GPT-5.5 + embedding/reranker đã owner-accept + Document AI cho trang scan; cost cao hơn. Đề xuất cho MVP sau approval: low-cost balanced, nhưng không tự approve provider/model; TL-AC-04/05/06 hiện là nguồn quyết định riêng và phải được đối chiếu trước khi mở inference.

## 3. Identity, databases và secrets

- Mỗi service sở hữu database và runtime credential riêng; Neon Free chỉ dùng project/branch MVP cô lập, không copy production. Không giả định Free quota còn đủ: project quota/compute/storage/egress và Postgres version chưa xác minh.
- Migration/bootstrap identity tách runtime identity; runtime không dùng superuser. Cần kiểm tra quyền tạo database/role và pooled/direct URL trên tài khoản thật.
- Cloud Run service account riêng từng service, chỉ Secret Accessor trên secret liên quan; private RS256 key mount thành file theo settings hiện hữu, public trust map là config. Không tạo service-account JSON key.
- MVP SMTP credential riêng là bắt buộc cho staff invite/reset theo Business Rules; student activation/recovery không bắt buộc email. Không dùng chung SMTP production.
- Secret provisioning và GCP resource creation đang BLOCKED cho đến khi billing credits/type/expiry và cost/quota gates được xác minh.

## 4. Storage, upload và malware

Document GCS adapter dùng ADC, immutable object create (`if_generation_match=0`), SHA-256, generation-pinned read/delete và version-specific key. AI index adapter tạo immutable object generation, manifest checksum và DB pointer chỉ publish sau khi upload; local materialization chỉ là cache. GCS fake-client tests không thay thế IAM/GCS runtime acceptance.

Upload 50MB chưa được chứng minh end-to-end qua browser → Gateway/Nginx → BFF → Document → scanner → GCS. Chưa bật signed/resumable upload; giới hạn thực tế, quarantine/finalization và cleanup orphan cần test/design. Document có adapter `clamscan` chạy theo yêu cầu với timeout, giới hạn file và fail-closed, cùng Dockerfile chuẩn bị binary. Signature refresh/freshness, mount, tài nguyên và ClamAV thật chưa được xác minh; không coi antivirus readiness là PASS.

Giới hạn Cloud Run HTTP/1 là 32 MiB/request theo [Cloud Run quotas](https://cloud.google.com/run/quotas); gateway `client_max_body_size 52m` không vượt được giới hạn upstream này. Upload 50 MB vẫn BLOCKED cho đến khi có đường HTTP/2 end-to-end được kiểm chứng hoặc direct/resumable upload giữ nguyên lifecycle authorization, quarantine, scan và finalization. Không kích hoạt upload chưa scan.

Contract Document hiện nhận multipart `POST /api/v1/documents` hoặc phiên bản mới và trả 201 sau scan/commit. Direct/resumable cần Document owner chấp thuận contract init/finalize, bảo vệ session URI như bearer secret, giới hạn size/expiry/replay, quarantine, revalidation và concurrent finalization; cleanup orphan cần policy riêng. Không coi signed upload thành active trước scan. Tham khảo [GCS resumable upload](https://cloud.google.com/storage/docs/resumable-uploads) và [quyền ký URL](https://cloud.google.com/storage/docs/access-control/signing-urls-with-helpers).

## 5. AI và corpus compatibility

PostgreSQL budget ledger bền vững được thêm cho external LLM, embedding và reranking paths: transaction serialization/atomic reservation, settlement và UNKNOWN reservation; API và worker cùng trỏ chung AI DB. PostgreSQL integration chưa chạy nên concurrency/rollback/reconnect acceptance còn BLOCKED. OCR/VLM chưa bao phủ, do đó Cloud Run external AI profile chưa sẵn sàng.

Index object generation và checksum được persist ở GCS. Existing `profile.json` gắn embedding encoder identity, dimension, chunking version; compatibility check fail closed. Có external embedding/reranker HTTP adapters với budget chung và kiểm thử giả lập; chưa có approved identity/provider contract và chưa kiểm thử re-index thật. Re-index yêu cầu generation mới, kiểm tra compatibility, publish manifest bất biến rồi mới chuyển DB pointer; giữ last known good index.

## 6. Worker, security và deployment

Cloud Run ID-token transport adapter đã giữ `Authorization` application JWT riêng và dùng `X-Serverless-Authorization`; chỉ lấy token metadata trong Cloud Run và allowlist host HTTPS. Worker `--once` có cho năm services. Năm services có tùy chọn Cloud Tasks wake-up sau commit và CLI reconciliation giới hạn cho một số job; Learning schedule wake-up theo deadline sau commit. Cloud Tasks giới hạn lịch tối đa 30 ngày, nên deadline xa hơn hoặc enqueue không xác minh được cần reconciliation có kiểm soát; AI QuizJob độc lập và recovery tự chạy còn thiếu. Restart/fencing trên runtime chưa kiểm chứng. Database tiếp tục là nguồn trạng thái chuẩn. [Cloud Tasks quotas](https://cloud.google.com/tasks/docs/quotas).

Chưa có Cloud Run deployment profile hoàn chỉnh cho Gateway/Web multi-container, per-service service accounts, private invoker IAM, queues/jobs, secret mounts, min/max instances, resource sizing, health gates hay public network isolation; Compose hiện chỉ local integration. Có script giới hạn cho ingress và queues; Scheduler, drain, AI kill switch và reconciliation còn thủ công, chưa runtime test. Cloud Run scale-to-zero, max instances và billing alerts không phải hard spending cap.

## 7. Cloud/runtime limits và approval gates

Cloud Run HTTP auth truyền ID token bằng `X-Serverless-Authorization` để giữ application `Authorization`; HTTP ingress dùng `$PORT`, local filesystem không persistent. Vercel không còn là dependency của MVP mới. Neon Free public documentation đưa 100 CU-hours/project và 1GB/project (cần revalidate account quota), scale-to-zero sau idle nhưng tác vụ poll liên tục sẽ tiêu thụ CU-hours.

Trước provisioning cần Technical Lead/account owner cung cấp hoặc xác minh billing type/remaining credit/expiry/currency, quota/credit eligibility, Neon Free capacity và MVP SMTP credential qua Secret Manager. Không yêu cầu gửi secret vào chat. Provider/model, reranker, OCR, budget/quota và exact corpus identity cần owner/TL acceptance. Runtime gates: PostgreSQL 16 migrations/integration; Cloud Run IAM & secret scoping; GCS; ClamAV; task delivery/recovery; real inference; staff email; 2–3 synthetic-user E2E. Không chạy 358 CCU/không tuyên bố full requirements acceptance ở MVP runtime checkpoint.

## Nguồn chính thức

- [Cloud Run service-to-service auth](https://docs.cloud.google.com/run/docs/authenticating/service-to-service?hl=en), [container runtime contract](https://docs.cloud.google.com/run/docs/container-contract), [Cloud Run workload types](https://docs.cloud.google.com/run/docs/overview-of-cloud-run).
- [Neon plans](https://neon.com/docs/introduction/plans), [compute/scale-to-zero](https://neon.com/docs/manage/computes#scale-to-zero).
- [OpenRouter GPT-5.5 route](https://openrouter.ai/openai/gpt-5.5-20260423/api), [OpenAI GPT-5.5 pricing/model IDs](https://developers.openai.com/api/docs/models/gpt-5.5), [OpenAI embedding model](https://developers.openai.com/api/docs/models/text-embedding-3-small), [embedding dimensions](https://developers.openai.com/api/docs/guides/embeddings).
- [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing), [Cohere Rerank 5](https://cohere.com/blog/rerank-5), [Cohere model IDs](https://docs.cohere.com/docs/models), [Document AI pricing](https://cloud.google.com/products/document-ai/pricing).
- [Cloud Run pricing](https://cloud.google.com/run/pricing), [Secret Manager pricing](https://cloud.google.com/secret-manager/pricing), [Vercel plans](https://vercel.com/pricing).
