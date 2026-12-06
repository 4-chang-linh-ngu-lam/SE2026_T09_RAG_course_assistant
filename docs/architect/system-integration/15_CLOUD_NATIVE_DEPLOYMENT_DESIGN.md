# Thiết kế triển khai Cloud Native cho Lumi MVP

Ngày cập nhật: 2026-12-05. Tài liệu này ghi nhận DEP-D01..14 đã được Technical Lead chấp thuận; các trạng thái triển khai bên dưới phản ánh code và quyền truy cập thực tế, không thay thế runtime acceptance.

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
| OCR/VLM | Deterministic PDF text extraction hiện có; Google Document AI Enterprise OCR Processor v2 (billed/page); Gemini multimodal hoặc Vertex Gemini vision | Document AI Enterprise OCR public standard $1.50/1,000 trang, free allowance 1,000 pages only where applicable; Gemini model prices/token and image units vary by model/region | OCR only for scanned/low-quality/layout-dependent pages; full pipeline needs line/word bounding boxes and table/figure semantics. Credit eligibility must be checked against the actual billing account. |

Giá tham khảo USD, không gồm thuế, region/account tiers, egress, retries, cached/batch pricing hoặc biến động provider. Public price không chứng minh GCP credit eligibility hoặc quota tài khoản. Rerank 5 price basis/tokenization cần xác nhận trực tiếp trong account trước khi estimate/enable. Exact rates và IDs phải được revalidated trước provisioning.

### Revalidation của gói provider — 2026-12-06

Các mức dưới đây được đối chiếu lại từ trang provider; đây là dữ liệu để TL duyệt, không phải bật provider hay chấp thuận chi tiêu:

| Luồng | Model/route | Giá công khai mới nhất tra cứu | Quyết định/gate còn lại |
|---|---|---|---|
| LLM | OpenRouter `openai/gpt-5.5` (snapshot `openai/gpt-5.5-20260423`), provider `openai/flex` | Flex $2.50/M input, $15/M output, cache read $0.25/M; Standard $5/M input, $30/M output | TL-AC-04 pins Flex/no fallback. Cần provider-account spend cap ≤ ngân sách đã duyệt, auto-recharge OFF, RPM/TPM, secret provisioning và quota check trước inference. [OpenRouter model pricing](https://openrouter.ai/openai/gpt-5.5-20260423/api) |
| Embedding | OpenAI `text-embedding-3-small`, `/v1/embeddings`, mặc định 1536 chiều, max input 8192 tokens | $0.02/M input tokens | Candidate only. TL-AC-05 Decision C giữ BGE-M3 1024 chiều tới khi AI owner xác nhận corpus identity; đổi model/dimension cần owner chấp thuận và versioned re-index. [OpenAI model details/pricing](https://developers.openai.com/api/docs/models/text-embedding-3-small) |
| Reranking | Cohere `rerank-v5.0-fast` / `rerank-v5.0-pro` | $0.02/M tokens Fast; $0.05/M tokens Pro | Candidate only; cần Cohere-specific request/response adapter, billable-token limit và account quota. [Cohere Rerank 5 pricing](https://cohere.com/blog/rerank-5), [API/model announcement](https://docs.cohere.com/v2/changelog/rerank-v5) |
| OCR | Google Document AI Enterprise OCR Processor v2, exact processor `pretrained-ocr-v2.1-2024-08-07` | $1.50/1,000 pages after the listed first 1,000 free pages, where account/region eligibility applies | Candidate only; verify billing SKU/quota, enforce page cap, and implement JSON-to-hOCR/TSV conversion before enabling. [Document AI pricing](https://cloud.google.com/products/document-ai/pricing), [Enterprise OCR docs](https://docs.cloud.google.com/document-ai/docs/enterprise-document-ocr) |

Shared Lumi inference ledger target remains $2.50, separate from the GCP infrastructure budget; the prior user-supplied external API ceiling was 80,000 VND. No provider key/account cap has been verified in this runtime checkpoint, so external inference remains disabled. Do not infer account-level hard limits from the application ledger. Credentials required only after approval: OpenRouter LLM key, OpenAI embedding key if the model/dimension migration is approved, Cohere key if the adapter/model is approved, and a scoped GCP service identity/processor access for Document AI. Never put these values in the repository or reports.

### Stack đề xuất để Technical Lead phê duyệt

Recommendation cho MVP (chưa kích hoạt): giữ LLM đã pin theo TL-AC-04 OpenRouter GPT-5.5 Flex; embedding candidate `text-embedding-3-small` với dimension được chốt sau corpus-quality review; rerank candidate Cohere `rerank-v5.0-fast` chỉ sau khi bổ sung provider-specific adapter vì HTTP adapter hiện tại là generic contract, không tuyên bố tương thích Cohere; OCR candidate Google Document AI Enterprise OCR v2 (`pretrained-ocr-v2.1-2024-08-07`) cho page cần OCR, deterministic extraction cho phần native đủ chất lượng. Không được tự bật stack này: identity, budget/unit, quota, privacy/account terms và approval đều là gate. Vertex AI Gemini không được xem là dùng được GCP credits theo mặc định: từ 2026-11-16, $300 Welcome credit không chi trả Gemini platform (Vertex AI) hoặc Gemini API trong AI Studio cho trial/upgrade mới; existing account eligibility phải kiểm tra trực tiếp. Document AI credit applicability cũng phải xác minh billing SKU/account, không suy từ việc cùng thuộc Google Cloud. [Google Free Trial terms](https://docs.cloud.google.com/free/docs/free-cloud-features), [Document AI OCR processor versions](https://docs.cloud.google.com/document-ai/docs/enterprise-document-ocr), [Vertex AI embedding pricing](https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing), [Document AI pricing](https://cloud.google.com/products/document-ai/pricing).

| Nhóm | Exact candidate IDs / endpoint | Pricing unit / free quota | Ngôn ngữ, limits, privacy và integration gates |
|---|---|---|---|
| LLM (accepted candidate) | OpenRouter `openai/gpt-5.5`, snapshot `openai/gpt-5.5-20260423`, `/api/v1/chat/completions`; existing config pins provider `openai/flex` | Standard $5/M input, $30/M output; Flex $2.50/$15; no free inference quota verified | Structured JSON available; API key. Text/image input. Account RPM/TPM, privacy and spending safety not verified. Existing app token caps stricter than provider context. |
| Embedding | OpenAI `text-embedding-3-small`, `/v1/embeddings`, dimension parameter (default 1536) | $0.02/M input tokens; no free quota verified | Multilingual candidate, not a Vietnamese quality acceptance. Output vectors normalized by adapter; local tokenizer identity must match provider tokenization. Changing dimension/model requires new corpus generation. API key + dedicated spend reservation. |
| Reranker | Cohere `rerank-v5.0-fast` (Pro alternative `rerank-v5.0-pro`), Cohere Rerank API | $0.02/$0.05 per 1M tokens per current launch pricing; no free quota verified | Provider describes multilingual reranking, up to 10,000 docs/request. Existing generic HTTP adapter contract has not been shown compatible with Cohere request/response or guaranteed max billable tokens. Needs provider-specific adapter and verified quota before enable. |
| OCR/VLM | Google Document AI Enterprise Document OCR Processor v2; alternatively exact Gemini multimodal model version only after selection | Document AI $1.50/1,000 pages after applicable allowance; Gemini billed by model-specific tokens/images | Need exact page and image maxima, bbox/word/layout semantics, Vietnamese quality, request limits and privacy terms. Current IDP uses hOCR/TSV/text and threaded region/table/figure paths; adapter not integrated through all paths. |

For OpenAI API, use API data controls and terms; Gemini Developer API free tier may use prompts to improve products while paid tier states it does not; never send student/private content to free tier. Exact retention/training terms for the selected service/account must be reviewed before provisioning. Current browser access cannot verify quotas or account credits. [OpenAI data controls](https://platform.openai.com/docs/guides/your-data), [Gemini pricing and data use](https://ai.google.dev/gemini-api/docs/pricing).

### Cost envelope để ra quyết định (chỉ ước tính)

Không có document corpus/workload thực đo và không có provider approval nên đây là sizing scenario, không phải forecast billing:

| Kịch bản | Giả định minh họa | LLM OpenRouter GPT-5.5 theo public unit price |
|---|---|---:|
| Smoke | 1 document 10 trang; tối đa 100k embedding tokens; 5 tutor requests × 4k input/1k output; 2 OCR pages; 15 rerank requests × 3k tokens | ~$0.25 GPT-5.5 Standard (or ~$0.125 Flex) + ~$0.002 embedding + ~$0.003 OCR + <$0.001 rerank |
| Demo | 10 docs × 20 trang; 1M embedding tokens; 50 tutor requests × 8k/1.5k; 10 draft generations × 6k/2k; 40 OCR pages; 60 rerank requests × 3k tokens | ~$5.15 LLM + ~$0.02 embedding + ~$0.06 OCR + ~$0.004 rerank |
| Nhẹ 1 tháng | 30 docs × 20 trang; 3M embedding tokens; 300 tutor × 8k/1.5k; 50 generations × 6k/2k; 120 OCR pages; 350 rerank requests × 3k tokens | ~$30 LLM + ~$0.06 embedding + ~$0.18 OCR + ~$0.021 rerank |

Cost minh họa dùng GPT-5.5 Standard (conservative so với Flex) và request token caps tối đa. Embedding dùng OpenAI text-embedding-3-small `$0.02/M`; OCR dùng Document AI Enterprise OCR `$1.50/1,000 pages` và không trừ free allowance; rerank dùng Cohere Fast `$0.02/M tokens` với giả định 3k billable tokens mỗi request. Tỷ lệ scan pages là 20% số trang; chưa có real dataset evidence. Không gồm retry, taxes, network egress, Cloud Run, Neon, storage, signature refresh hoặc model/provider pricing drift. Đây chỉ là scenarios, không phải forecast hay approval; không có paid API call. TL-AC-04/05/06 hiện hành không bị thay thế.

## 3. Identity, databases và secrets

- Mỗi service sở hữu database và runtime credential riêng; Neon Free chỉ dùng project/branch MVP cô lập, không copy production. Không giả định Free quota còn đủ: project quota/compute/storage/egress và Postgres version chưa xác minh.
- Migration/bootstrap identity tách runtime identity; runtime không dùng superuser. Cần kiểm tra quyền tạo database/role và pooled/direct URL trên tài khoản thật.
- Cloud Run service account riêng từng service, chỉ Secret Accessor trên secret liên quan; private RS256 key mount thành file theo settings hiện hữu, public trust map là config. Không tạo service-account JSON key.
- MVP SMTP credential riêng là bắt buộc cho staff invite/reset theo Business Rules; student activation/recovery không bắt buộc email. Không dùng chung SMTP production.
- Secret provisioning và GCP resource creation đang BLOCKED cho đến khi billing credits/type/expiry và cost/quota gates được xác minh.

## 4. Storage, upload và malware

Document GCS adapter dùng ADC, immutable object create (`if_generation_match=0`), SHA-256, generation-pinned read/delete và version-specific key. AI index adapter tạo immutable object generation, manifest checksum và DB pointer chỉ publish sau khi upload; local materialization chỉ là cache. GCS fake-client tests không thay thế IAM/GCS runtime acceptance.

ClamAV signature adapter dùng GCS snapshot bất biến, generation-CAS active pointer, SHA-256, `sigtool --info`, freshness check và bounded `freshclam` refresh job. Runtime scanner fail-closed nếu cache GCS không xác minh được. Fake-GCS tests không thay thế IAM/GCS runtime acceptance.

DEP-D10 implementation chuẩn bị hướng giữ multipart hiện tại bằng HTTP/2 end-to-end. Document Cloud Run profile bật `--use-http2`, chạy Hypercorn h2c thay cho Uvicorn, và Nginx Gateway profile dùng ingress port `h2c`; Web sidecar chạy sau readiness của Nginx. Nginx proxy request buffering tắt và BFF chuyển tiếp body dưới dạng stream. Local Hypercorn h2c test đã nhận chính xác body 50,000,000 bytes; Web BFF mock test cũng xác minh giữ nguyên body 50 MB. Đây chưa phải Cloud Run acceptance: Nginx/Docker daemon không khả dụng local, Gateway manifest/deploy chưa chạy, và từng hop ở Google frontend chưa được kiểm chứng.

Cloud Run h2c được bật theo [HTTP/2 end-to-end configuration](https://docs.cloud.google.com/run/docs/configuring/http2); HTTP/1 request limit 32 MiB áp dụng cho HTTP/1 container port theo [Cloud Run quotas](https://cloud.google.com/run/quotas). Các hop dự kiến: browser HTTPS/HTTP2 → Cloud Run Gateway h2c ingress → Nginx → Next.js sidecar bằng HTTP/1.1 → BFF fetch tới Document Cloud Run HTTPS → Document Hypercorn h2c ingress. Document service profile đặt `--use-http2`. Protocol giữa BFF và Google frontend vẫn là HTTP/1 theo Node fetch nhưng request backend chuyển tới h2c container khi service bật end-to-end HTTP/2; đây là đường cần kiểm thử trên Cloud Run. Nếu body size limit vẫn áp dụng tại Google frontend hoặc Nginx image không nhận h2c, multipart 50 MB chưa đạt và cần Document owner chấp thuận resumable fallback.

Document profile đặt 4 GiB RAM và concurrency 1 sơ khởi theo ClamAV upstream khuyến nghị 3–4 GiB, do signature engine cần hơn 1.2 GiB chỉ để nạp database. Đây là sizing theo upstream, chưa đo thực tế trên Cloud Run; min instances 0 nghĩa chỉ tiêu tốn compute khi request chạy. [ClamAV RAM requirements](https://docs.clamav.net/manual/Installing/Docker.html#memory-ram-requirements).

Document có adapter `clamscan` chạy theo yêu cầu với timeout, giới hạn file và fail-closed, cùng Dockerfile chuẩn bị binary. Signature refresh/freshness, mount, tài nguyên và ClamAV thật chưa được xác minh; không coi antivirus readiness là PASS.

Contract Document hiện nhận multipart `POST /api/v1/documents` hoặc phiên bản mới và trả 201 sau scan/commit. HTTP/2 end-to-end runtime chưa xác minh nên upload acceptance còn BLOCKED. Direct/resumable chỉ là fallback cần Document owner chấp thuận contract init/finalize, bảo vệ session URI như bearer secret, giới hạn size/expiry/replay, quarantine, revalidation và concurrent finalization; cleanup orphan cần policy riêng. Không coi signed upload thành active trước scan. Tham khảo [GCS resumable upload](https://cloud.google.com/storage/docs/resumable-uploads) và [quyền ký URL](https://cloud.google.com/storage/docs/access-control/signing-urls-with-helpers).

## 5. AI và corpus compatibility

PostgreSQL budget ledger bền vững được thêm cho external LLM, embedding và reranking paths: transaction serialization/atomic reservation, settlement và UNKNOWN reservation; API và worker cùng trỏ chung AI DB. PostgreSQL integration chưa chạy nên concurrency/rollback/reconnect acceptance còn BLOCKED. OCR/VLM chưa bao phủ, do đó Cloud Run external AI profile chưa sẵn sàng.

Index object generation và checksum được persist ở GCS. Existing `profile.json` gắn embedding encoder identity, dimension, chunking version; compatibility check fail closed. Có external embedding/reranker HTTP adapters với budget chung và kiểm thử giả lập; chưa có approved identity/provider contract và chưa kiểm thử re-index thật. Re-index yêu cầu generation mới, kiểm tra compatibility, publish manifest bất biến rồi mới chuyển DB pointer; giữ last known good index.

## 6. Worker, security và deployment

Cloud Run ID-token transport adapter đã giữ `Authorization` application JWT riêng và dùng `X-Serverless-Authorization`; chỉ lấy token metadata trong Cloud Run và allowlist host HTTPS. Worker `--once` có cho năm services. Năm services có tùy chọn Cloud Tasks wake-up sau commit và CLI reconciliation giới hạn cho một số job; Learning schedule wake-up theo deadline sau commit. Cloud Tasks giới hạn lịch tối đa 30 ngày, nên deadline xa hơn hoặc enqueue không xác minh được cần reconciliation có kiểm soát; AI QuizJob độc lập và recovery tự chạy còn thiếu. Restart/fencing trên runtime chưa kiểm chứng. Database tiếp tục là nguồn trạng thái chuẩn. [Cloud Tasks quotas](https://cloud.google.com/tasks/docs/quotas).

Chưa có Cloud Run deployment profile hoàn chỉnh cho Gateway/Web multi-container, per-service service accounts, private invoker IAM, queues/jobs, secret mounts, min/max instances, resource sizing, health gates hay public network isolation; Compose hiện chỉ local integration. Có script giới hạn cho ingress và queues; Scheduler, drain, AI kill switch và reconciliation còn thủ công, chưa runtime test. Cloud Run scale-to-zero, max instances và billing alerts không phải hard spending cap.

## 7. Cloud/runtime limits và approval gates

DEP-D10 giữ giới hạn upload 50 MB và ưu tiên multipart qua HTTP/2 end-to-end; direct/resumable GCS là fallback kiến trúc cần Document owner chấp thuận API contract. DEP-D11 yêu cầu external OCR/VLM và deterministic extraction theo quality gate; không dùng local neural OCR trên Cloud Run. DEP-D12 event-driven wake-up kết hợp bounded reconciliation chỉ khi MVP ON; không polling liên tục. DEP-D13 ClamAV dùng persistent signature cache có refresh/freshness/integrity; fail-closed. DEP-D14 tách offline implementation acceptance khỏi cloud/runtime/MVP/full requirements acceptance.

Cloud Run HTTP auth truyền ID token bằng `X-Serverless-Authorization` để giữ application `Authorization`; HTTP ingress dùng `$PORT`, local filesystem không persistent. Vercel không còn là dependency của MVP mới. Neon Free public documentation đưa 100 CU-hours/project và 1GB/project (cần revalidate account quota), scale-to-zero sau idle nhưng tác vụ poll liên tục sẽ tiêu thụ CU-hours.

Reconciliation candidate chạy mỗi giờ khi MVP ON và mỗi cycle giới hạn tối đa 100 durable rows/service; Scheduler jobs được pause khi OFF. Nếu Neon compute 0.25 CU thức tối đa 5 phút mỗi giờ, ước tính là 15.2 CU-hours/tháng cho một compute dùng chung hoặc tối đa 76 CU-hours nếu 5 DB dùng compute riêng; đây là estimate chưa đo, account topology/quota cần xác minh. Cloud Scheduler có 3 jobs/tháng miễn phí ở cấp billing account, paused jobs vẫn tính; 5 schedules có list price tối đa $0.20/tháng nếu free allowance chưa dùng (đến $0.50 nếu đã dùng). [Cloud Scheduler pricing](https://cloud.google.com/scheduler/pricing).

Trước provisioning cần Technical Lead/account owner cung cấp hoặc xác minh billing type/remaining credit/expiry/currency, quota/credit eligibility, Neon Free capacity và MVP SMTP credential qua Secret Manager. Không yêu cầu gửi secret vào chat. Provider/model, reranker, OCR, budget/quota và exact corpus identity cần owner/TL acceptance. Runtime gates: PostgreSQL 16 migrations/integration; Cloud Run IAM & secret scoping; GCS; ClamAV; task delivery/recovery; real inference; staff email; 2–3 synthetic-user E2E. Không chạy 358 CCU/không tuyên bố full requirements acceptance ở MVP runtime checkpoint.

## Nguồn chính thức

- [Cloud Run service-to-service auth](https://docs.cloud.google.com/run/docs/authenticating/service-to-service?hl=en), [container runtime contract](https://docs.cloud.google.com/run/docs/container-contract), [Cloud Run workload types](https://docs.cloud.google.com/run/docs/overview-of-cloud-run).
- [Neon plans](https://neon.com/docs/introduction/plans), [compute/scale-to-zero](https://neon.com/docs/manage/computes#scale-to-zero).
- [OpenRouter GPT-5.5 route](https://openrouter.ai/openai/gpt-5.5-20260423/api), [OpenAI GPT-5.5 pricing/model IDs](https://developers.openai.com/api/docs/models/gpt-5.5), [OpenAI embedding model](https://developers.openai.com/api/docs/models/text-embedding-3-small), [embedding dimensions](https://developers.openai.com/api/docs/guides/embeddings).
- [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing), [Cohere Rerank 5](https://cohere.com/blog/rerank-5), [Cohere model IDs](https://docs.cohere.com/docs/models), [Document AI pricing](https://cloud.google.com/products/document-ai/pricing).
- [Cloud Run pricing](https://cloud.google.com/run/pricing), [Secret Manager pricing](https://cloud.google.com/secret-manager/pricing), [Vercel plans](https://vercel.com/pricing).
