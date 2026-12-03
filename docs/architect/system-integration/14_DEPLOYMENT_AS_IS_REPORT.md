# Báo cáo đánh giá môi trường triển khai hiện trạng (AS-IS)

**Ngày xác minh:** 2026-12-03 (Asia/Saigon)  
**Repository:** `4-chang-linh-ngu-lam/SE2026_T09_RAG_course_assistant`  
**Branch đánh giá:** `integration/team-consolidation` · **HEAD:** `47c8e217bed28d269dba6a4f688f2c952c0ec8aa`  
**HEAD `origin/main` đọc đối chiếu:** `dc0671c36bf750ef914ac34d22e6ff2cf685287a`

## 1. Tóm tắt điều hành

Technical Lead xác nhận các triển khai cloud cũ vẫn hoạt động và được phát hành từ `main`. Bản đồ trong tài liệu dự án là Vercel cho Web/BFF, Cloud Run cho Core API và Neon PostgreSQL 16. Vì không có dashboard credentials hoặc URL runtime được xác thực, trạng thái được ghi **DEPLOYED — owner-confirmed; VERIFIED RUNNING — chưa kiểm tra độc lập**. Mốc lịch sử Cloud ghi ngày 2026-10-31 và không đủ để xác nhận artifact runtime hiện hành. `origin/main` hiện ở `dc0671c36bf750ef914ac34d22e6ff2cf685287a`; tree của commit này có `services/core`, `services/rag`, Web và Compose Core/Web/DB, nhưng không có các service độc lập `services/document`, `services/learning`, `services/notification` hoặc `services/ai` như integration branch. Điều này khớp với ranh giới cần lưu ý: cloud từ main không được coi là đã chạy full stack integration. Nguồn: `docs/architect/lumi-design/22_ENVIRONMENTS_DEPLOYMENT.md` B4/B6 (snapshot `55324dc`, 2026-10-31), cây Git của `origin/main`, và xác nhận hiện trạng/branch `main` của Technical Lead ngày 2026-12-03.

Branch `integration/team-consolidation` hiện có Compose cấu hình được cho Core, Document, Learning, Notification, AI/RAG, PostgreSQL, Next.js, Nginx Gateway, workers và ClamAV. Đây là **CONFIGURED**, không phải trạng thái đang chạy. Các dịch vụ mới ngoài bản đồ cloud cũ chưa có bằng chứng đang deploy. Local Windows có Docker CLI nhưng Docker daemon không truy cập được, PostgreSQL 18 service đang dừng, không thấy listener trên các cổng ứng dụng được kiểm tra.

Chưa có Production được phê duyệt để chứa dữ liệu học sinh thật. MVP demo cho 2–3 người đồng thời có thể tiết kiệm bằng cách xác minh rồi tái sử dụng cloud đang tồn tại. Nếu cloud không còn phù hợp, một VPS CPU-only chạy Compose là phương án sơ bộ; sizing dưới đây là ước tính, không phải benchmark hoặc quyết định được phê duyệt. Yêu cầu **358 CCU** vẫn được giữ nguyên trong acceptance: `docs/architect/system-integration/13_TEAM_CONSOLIDATION_REPORT.md` TL-AC-01 và `docs/architect/lumi-design/16_Test_Plan.md`; chưa có bằng chứng đạt.

## 2. Nguồn bằng chứng và giới hạn khảo sát

Đã đọc cấu hình và tài liệu tại commit `47c8e21`: `compose.yaml`, `compose.testing.yaml`, `compose.testing.real-ai.yaml`, `.env.example`, Dockerfiles, `gateway/nginx.conf`, `.github/workflows/`, `tasks/testing/`, `docs/architect/system-integration/04_DEPLOYMENT_ENVIRONMENTS.md`, `08_MASTER_IMPLEMENTATION_PLAN.md`, `13_TEAM_CONSOLIDATION_REPORT.md`, `docs/architect/lumi-design/22_ENVIRONMENTS_DEPLOYMENT.md`, README của Web/services/RAG và AI/RAG configuration. Đọc read-only `origin/main` tại `dc0671c`; file deployment map trên main tự ghi mốc `55324dc` ngày 2026-10-31. GitHub Actions API cho push của HEAD `47c8e21` trả về không có workflow run; commit đó chỉ cập nhật báo cáo, nên đây không phải bằng chứng workflow thất bại.

Local Windows preflight (read-only): 16 logical CPUs, 7.7 GiB RAM; ổ D có khoảng 6.5 GiB free và ổ C khoảng 239 GiB free; Docker CLI 29.8.2 có, daemon unavailable; Python hệ thống 3.11.9, Node 24.14.0/npm 11.9.0; PostgreSQL client 18.3, service `postgresql-x64-18` đang Stopped; Nginx không có. Không có listener ở các cổng 3000, 8000–8002, 8080, 8100, 8200, 8300, 5432 tại thời điểm kiểm tra. Đây là thông số máy cục bộ, không phải tài nguyên cloud.

Không SSH vào Testing server cũ, không gọi health endpoint chưa được xác thực, không đọc `.env`/secret store hoặc dữ liệu người dùng, không chạy dịch vụ, migration hay API có phí. Không truy cập Vercel/Google Cloud/Neon billing hoặc runtime dashboards. Vì vậy current deployment IDs, health, branch-to-image mapping và chi phí cloud chỉ có thể xác nhận bởi Technical Lead/operator. Không ghi giá trị credential hoặc URL nhạy cảm.

**Trạng thái dùng trong báo cáo:** DESIGNED = có trong thiết kế; CONFIGURED = có cấu hình/script trong repo; DEPLOYED = có bằng chứng deploy hoặc xác nhận của owner; VERIFIED RUNNING = đã kiểm tra runtime hiện tại; UNKNOWN = chưa có bằng chứng; HISTORICAL = bằng chứng cũ, không khẳng định hiện tại.

## 3. Danh mục môi trường

| Môi trường | Mục đích / quản lý | Nền tảng và tài nguyên | Branch/commit, dịch vụ và dữ liệu | Cơ chế, chi phí, trạng thái |
|---|---|---|---|---|
| Local Development | Dev cá nhân; owner máy cục bộ chưa gắn với một nhóm cụ thể | Windows, 16 logical CPU, 7.7 GiB RAM, D: còn 6.5 GiB và C: còn 239 GiB; Docker client 29.8.2 nhưng daemon không sẵn sàng; global Python 3.11.9, Node 24.14.0, PG client 18.3 / PG service dừng | Source hiện diện tại integration worktree; không thấy service listener. Compose **DESIGNED/CONFIGURED** dùng PG16 và các named volumes; actual local container/DB không chạy | Không thấy mức phí riêng. Tài nguyên local có thể chia sẻ với tác vụ khác; không dùng làm runtime evidence |
| GitHub Actions CI | Kiểm thử tự động; GitHub quản lý runner | `ubuntu-latest`; PostgreSQL `16-alpine`; Python 3.12; Node 22 theo workflow | `core-ci.yml` có RAG, Core/PG, Web build, Compose smoke, Core load; `document-ci.yml` có Document/PG16, lint/migration/Compose validation. Không thấy workflow deploy. Main hiện có `core-ci.yml`; integration có thêm `document-ci.yml` | Usage/billing quota UNKNOWN. Là CI, không phải môi trường người dùng. Không có workflow run cho commit báo cáo `47c8e21` |
| Shared Development | Dùng chung cho dev | UNKNOWN | Không có deployment, URL, branch, DB hoặc owner được xác nhận | UNKNOWN; chưa có cấu hình riêng được tìm thấy |
| Preview / Staging | QA/reviewer | Tài liệu ghi Vercel Preview và Neon staging theo mô hình; không tìm thấy live deployment evidence hiện hành | Owner/URL/revision/dữ liệu đang có UNKNOWN | HISTORICAL/DESIGNED; không xác minh còn tồn tại hoặc phát sinh chi phí |
| Cloud Production Mock (theo owner đang hoạt động) | Demo/diễn tập release; owner/operator cụ thể UNKNOWN | Tài liệu ghi Vercel + Next.js, Cloud Run Core API, Neon PostgreSQL 16 | Technical Lead xác nhận deployment còn hoạt động và thuộc `main`; exact deployed SHA/image hiện UNKNOWN. Bằng chứng lịch sử nêu image tag `production-mock-a01985e`, Cloud Run revision `lumi-core-api-production-00002-7jm`, cập nhật trên `main` ngày 2026-10-31. `origin/main` ngày 2026-12-03 không có standalone Document/Learning/Notification/AI services | **DEPLOYED — owner-confirmed; VERIFIED RUNNING: UNKNOWN.** Không có provider dashboard/health verification trong lượt này. Billing/plans/storage quota UNKNOWN. Không suy rộng thành deployment full integration stack |
| Production thật | Phục vụ học sinh/giáo viên thật | Chưa phê duyệt theo deployment design | Không có release/branch/DB/data evidence | **NOT APPROVED / UNKNOWN**; không được dùng dữ liệu thật dựa trên các bằng chứng hiện có |
| CKey Testing rental gần nhất | Kiểm thử ngắn hạn, không phải Production | Ubuntu 24.04.2, 12 vCPU, khoảng 32 GB RAM, khoảng 377 GB overlay storage (364 GB trống), RTX 3050 6 GB; Python 3.12.3, PostgreSQL 16.15; Docker không có | Checkout `12fb5a2` theo Phase 5 evidence; Core segmented 574, Document PG16 194, AI PG16 10. PG đã dừng sau kiểm thử | HISTORICAL/đã kết thúc; an toàn để chủ thuê release. Ước tính lượt thuê đã ghi tại Section 19 consolidated report; không phải phí hàng tháng/Production. Không SSH hoặc thuê lại trong khảo sát này |

## 4. Danh mục deployment theo thành phần

| Thành phần | Vị trí / trạng thái hiện tại | Build, entrypoint, phụ thuộc và dữ liệu bền vững | Giới hạn / nguồn |
|---|---|---|---|
| Next.js Web/BFF | Cloud Vercel **owner-confirmed deployed**, current runtime UNKNOWN; Compose `web` CONFIGURED trên local | `apps/web/Dockerfile` Node 22 multi-stage; `npm run start`, port 3000. Upstreams Core/Document/Learning/Notification/AI qua env; `NEXT_PUBLIC_DATA_MODE=live` trong image. BFF có proxy routes theo `apps/web` | Không có `vercel.json`, deployment ID, domain hoặc commit mapping trong repo. File upload lớn qua serverless proxy là rủi ro; lumi-design 22 B4.2 ghi giới hạn body proxy Vercel cũ cần xác minh lại, signed upload GCS là phạm vi hoãn, không được giả định đã có |
| Nginx Gateway | Chỉ CONFIGURED trong Compose profile `gateway`; chưa có runtime evidence | `nginx:1.27-alpine`; `gateway/nginx.conf`, listen 8080; proxy tất cả request tới Web, chặn `/internal`, thêm request/correlation IDs. Host bind loopback theo Compose | Không có TLS termination trong nginx config; HTTPS/certificate phải ở lớp upstream/operator nếu public. Không direct route đến service |
| Core | Cloud Run Core **owner-confirmed deployment**, current revision/health UNKNOWN; Compose CONFIGURED | `services/core/Dockerfile`, FastAPI port 8000, migrate one-shot, Core background/notification worker. Riêng DB role/database `lumi_core` được provision trong PG cluster | Lịch sử Cloud revision/image chỉ là snapshot 2026-10-31; chưa xác minh worker trigger, scaling, DB connectivity hoặc logs hiện nay |
| Document | CONFIGURED theo Compose profile `document`; không có bằng chứng deployed từ main hoặc integration | Dockerfile Python 3.12; API port 8100, worker, migrations; Document-owned DB credentials và `document-files` volume; ClamAV profile/dependency | Không có GCS/S3 bucket config hoặc Cloud Storage signed-upload deployment evidence trong integration repo. Runtime malware signature/scanner readiness chưa xác minh |
| Learning | CONFIGURED theo profile `learning`; deployment status UNKNOWN | API port 8200 + worker + migration; DB `lumi_learning`. API/worker dùng Service JWT, gọi Core/AI/Document/Notification theo config | Không có independent hosted runtime hoặc deployed branch SHA evidence |
| Notification | CONFIGURED theo profile `notification`; deployment status UNKNOWN | API port 8300 + in-app worker + migration; DB `lumi_notification`. Core legacy notification worker vẫn xuất hiện riêng | Outbox/inbox delivery runtime/atomicity chưa được nghiệm thu ở host cloud |
| AI service / job worker | CONFIGURED theo profile `ai`; deployment status UNKNOWN | Python 3.12 image `services/ai/Dockerfile` cài shared Service Auth + package RAG; API/worker, migration, `ai-index` volume. Internal service API port 8001 | Không có exact model files/revisions, external service runtime hay production inference evidence |
| RAG engine | Library được đóng gói trong AI image, không phải process/deployment độc lập; production index status UNKNOWN | IDP → canonical/chunking → embedding/retrieval/reranking/generation. Defaults/config ở `services/rag`, `services/ai/app/config.py`, Compose | Corpus/index không có evidence rằng đang active trên cloud. Index identity phụ thuộc hash model/tokenizer và chunk profile |
| Background workers | Core, Document, Learning, Notification, AI worker services CONFIGURED; cloud worker hiện hữu chỉ được tài liệu cũ mô tả PARTIAL | Cùng image với API hoặc service image riêng; job state ở DB riêng, dữ liệu index/file ở volume riêng | Process chỉ hoạt động khi scheduler/worker thực sự được deploy. Không kết luận queue được xử lý từ việc có command trong Compose |
| PostgreSQL | Neon PostgreSQL 16 **owner-confirmed deployment**, current cluster/major version/config UNKNOWN; Compose/CI PG16 CONFIGURED | Compose có một PostgreSQL server cho stack với DB và role tách theo service; named volume `pgdata`. CI dùng ephemeral PostgreSQL 16 theo job | Neon backup, connection limit, pooler, HA, retention, PITR và schema head không được xác minh. Không có bằng chứng một DB riêng cho mỗi host/service deployment |
| Document storage | Compose `document-files` named volume CONFIGURED; cloud storage UNKNOWN | `DOCUMENT_STORAGE_ROOT=/var/lib/lumi-document/files`; upload giới hạn hiện tại trong source/config 50 MB cùng overhead | Restart container bảo toàn volume, mất host/volume có thể mất file. Không có offsite backup/runtime evidence |
| RAG corpus/index storage | Compose `ai-index` volume CONFIGURED | `AI_INDEX_ROOT=/var/lib/lumi-ai-index`, chứa corpus/index và budget state theo config | Chưa xác minh cloud storage; không được đặt trên filesystem ephemeral của Cloud Run nếu không dùng persistent store |
| ClamAV | Compose `clamav/clamav:1.4.7_base-debian` + `clamav-db` CONFIGURED; deployed status UNKNOWN | Document API phụ thuộc healthy ClamAV khi profile bật; giới hạn mẫu 2 CPU/4 GiB RAM | Cài package trong Testing không đồng nghĩa signature DB hoặc scanner được xác minh hoạt động |
| External LLM | OpenRouter configuration path có trong settings/templates; mặc định AI `LLAMA_MODE=disabled`, không xác minh provider production | Testing profile pin `openai/gpt-5.5` + `openai/flex`, key file, local budget guard USD 2.50, concurrency/RPM caps. Local mode có thể dùng llama.cpp loopback | Không có API call trong Testing; account usage, model access, quota và spending configuration UNKNOWN. Không bao gồm chi phí AI trong estimate hạ tầng |

## 5. Sơ đồ deployment AS-IS

Sơ đồ ghép từ owner confirmation và snapshot tài liệu, không phải kiểm tra health hiện tại. Nét liền chỉ luồng được tài liệu mô tả; nét đứt thể hiện liên hệ hoặc thành phần chưa xác minh.

```mermaid
flowchart LR
  subgraph CLOUD["Cloud demo/mock — owner xác nhận còn hoạt động; runtime chưa kiểm tra"]
    B["Browser"] -->|"HTTPS; tài liệu 2026-10-31"| V["Vercel\nNext.js Web/BFF\nDEPLOYED — owner-confirmed"]
    V -->|"HTTPS API proxy"| C["Cloud Run\nCore API\nDEPLOYED — owner-confirmed"]
    C -->|"SQL; trạng thái hiện tại chưa xác minh"| N[("Neon\nPostgreSQL 16 theo tài liệu\nDEPLOYED — owner-confirmed")]
    W["Core worker\nPARTIAL evidence"] -.-> N
    W -.-> SMTP["SMTP provider\nprior staging evidence"]
  end
  subgraph INTEGRATION["integration/team-consolidation — CONFIGURED, không chứng minh đang chạy"]
    NG["Nginx Gateway\noptional Compose profile"] --> WEB["Next.js Web/BFF"]
    WEB --> CORE["Core"]
    WEB --> DOC["Document"]
    WEB --> LRN["Learning"]
    WEB --> NTF["Notification"]
    WEB --> AI["AI API + worker / RAG"]
    CORE --> DB[("PostgreSQL 16\nservice DB/role riêng")]
    DOC --> DB
    LRN --> DB
    NTF --> DB
    AI --> DB
    DOC --> FILES[("document-files volume")]
    AI --> INDEX[("ai-index volume")]
    DOC --> AV["ClamAV profile"]
  end
  CLOUD -. "Không có runtime commit/image mapping" .-> INTEGRATION
  classDef node fill:#fff,stroke:#555,color:#111;
  class B,V,C,N,W,SMTP,NG,WEB,CORE,DOC,LRN,NTF,AI,DB,FILES,INDEX,AV node;
```

## 6. Audit cấu hình deployment

| Phần | Trạng thái | Nhận định từ repo |
|---|---|---|
| `compose.yaml` | CONFIGURED | Cấu hình chính theo profiles; PostgreSQL 16, service images, one-shot database bootstrap/migrations, healthchecks, `restart` policy, loopback host bindings. Full stack cần profiles `document`, `learning`, `notification`, `ai`, `gateway`; không có bằng chứng dịch vụ đã chạy. Cấu hình này nằm trong integration branch; `origin/main` chỉ có `db`, `core`, Core notification worker và `web` trong Compose |
| `compose.testing.yaml`, `compose.testing.real-ai.yaml` | Testing-only CONFIGURED | Overrides cho isolated Testing, controlled AI/secret mount. Không phải Production overrides; không dùng key/test mode làm Production configuration |
| `services/ai/compose.yaml` | Module fragment CONFIGURED/HISTORICAL candidate | Compose AI riêng có thể lệch cấu hình root Compose hiện tại; xác minh invocation/use trước khi coi là active. Root Compose đã chứa AI service |
| Production/Preview Compose và IaC | Không tìm thấy | Không có `compose.prod*`, Terraform, Cloud Build, Render/Railway/Fly config hoặc Vercel project config tracked trong worktree |
| Dockerfiles | CONFIGURED | Core, Document, Learning, Notification, AI và Web có Dockerfiles; không chứng minh image đã build/deploy. AI build context lấy shared package và `services/rag`; Web dùng Node 22 |
| Nginx | CONFIGURED | `gateway/nginx.conf` chỉ listen 8080 và route đến `web`; không cấu hình TLS certificate, public DNS, WAF hay upstream Core/service |
| Environment files | Template CONFIGURED | `.env.example` là local template với placeholders; Testing env/key generation được đặt trong ignored `.testing`. Không thấy production/staging env templates riêng. Không đọc các file secret |
| Database bootstrap/migrations | CONFIGURED | `*-db-init`/`*-migrate` Compose jobs; CI migrations; production orchestration/approval/rollback chưa tìm thấy |
| GitHub Actions | CI CONFIGURED | Tại integration có `core-ci.yml`, `document-ci.yml`; main checkout hiện chỉ có `core-ci.yml`. Workflow files chạy tests/build/Compose smoke; không có deployment workflow hoặc deploy trigger được tìm thấy |
| Hosting provider config | UNKNOWN / ngoài repo | Vercel, Cloud Run, Neon được mô tả trong tài liệu main, nhưng project IDs, domain, revision, image digest và provider settings không có ở source |

Tài liệu `docs/architect/lumi-design/22_ENVIRONMENTS_DEPLOYMENT.md` tự ghi mốc 2026-10-31 và nhắc `compose.yaml + compose.full.yaml`; `compose.full.yaml` không tồn tại ở HEAD đánh giá. Hiện full stack được thể hiện bằng service profiles trong root `compose.yaml`. `docs/architect/system-integration/04_DEPLOYMENT_ENVIRONMENTS.md` là đề xuất chung về `compose.dev/test/prod.yaml`, không phải cấu hình hiện diện. Cần tránh dùng hai tài liệu cũ này như danh sách artifact hiện hành.

## 7. Database và dữ liệu bền vững

- **Compose/Testing:** một PostgreSQL 16 server/cluster cho mỗi stack; từng service có database/role riêng (Core, Document, Learning, Notification, AI) và migration riêng. Đây là database separation logic trong cùng PG, không phải năm server DB riêng. Host port mặc định bind loopback; `pgdata` là volume Docker.
- **Cloud:** Neon PostgreSQL 16 được owner xác nhận đang deploy; version/cluster, DB topology, network policy, pooler, connection quota, backup/PITR và current migrations chưa xác minh. Tài liệu cũ nói Neon staging/mock nhưng không cung cấp evidence hiện hành cho từng DB.
- **Connection pools:** Core Compose defaults `DATABASE_POOL_SIZE=5`, `DATABASE_MAX_OVERFLOW=10`, timeout 3 giây (lumi-design 22 B7.1). Cộng qua nhiều process/replica có thể vượt DB connection limit; actual Cloud Run concurrency/replicas và Neon limits UNKNOWN.
- **File/index:** `document-files`, `ai-index`, `clamav-db` là named volumes trong Compose; backup/restore scripts hiện thuộc Testing harness và chỉ chạy khi isolated Docker stack healthy. Không tìm thấy lịch backup Production hoặc external backup storage.
- **Rủi ro restart/redeploy:** restart container không xóa Docker named volume; xóa volume, mất host/disk hoặc redeploy sang host mới có thể làm mất local-only Document files/index. Cloud Run filesystem không được coi là persistent. Neon có thể giữ SQL state nhưng không bảo vệ file corpus/index nếu chúng không được lưu vào một storage bền vững khác. Không thấy GCS/S3 persistence configuration trong integration tree.
- **Retention:** lifecycle/deletion/retention decisions ở Document/Notification có open items trong consolidated report; không tự chọn retention period. Không xuất hoặc đọc dữ liệu thật.

## 8. Networking và security

- Compose service discovery dùng private default network; Core/Web/Notification/Learning host binds loopback. Document/AI endpoints được gọi qua private service DNS theo config. PostgreSQL không publish ra public interface trong Compose. Gateway profile cũng bind local host interface; Nginx không tự cấp HTTPS.
- Web/BFF có allowlisted proxy behavior và các API origin nội bộ trong Compose. Public DNS/TLS, Cloud Run ingress restrictions, Vercel origin/CORS, Neon network restrictions, CDN/WAF/firewall/egress allowlist và custom domains không được cung cấp/kiểm chứng.
- User session auth thuộc Core; service-to-service mới dùng RS256 Service JWT signer/trust maps qua env/file mounts. Không dùng Core HS256 session secret thay Service JWT. `.env.example` để trống các issuer/key/trust settings cần provision; Legacy `X-Service-Key` chỉ còn comment cho compatibility route cũ, không phải credential cho endpoint mới. Key rotation/runtime trust rollout chưa được chứng minh ở cloud.
- Secrets: template yêu cầu inject ngoài Git; Testing generator tạo key vào ignored `.testing` và Compose mount. Secret manager/provider vault cho Vercel/Cloud Run/Neon chưa có source evidence. Không ghi giá trị secret vào báo cáo.
- Upload malware scan: Document profile phụ thuộc ClamAV healthy; scanner private network only trong Compose. Bật service mà chưa có signature database mới/ready thì upload phải fail closed; hiện runtime cloud chưa xác minh.
- OpenRouter: chỉ khi mode `openai_compatible` mới cần API key file; settings pin model/provider và cap nội bộ. Defaults là disabled. Key, account controls, quota, billing/auto-recharge chưa xác minh; không gọi API.

## 9. CI/CD và branch provenance

Trên integration checkout hiện có hai workflow: Core và Document. Core workflow sử dụng PostgreSQL 16/Python 3.12/Node 22 và có Compose smoke, nhưng không build hoặc chạy profile full-stack mới như một release deployment. Document workflow chạy tests PG16, migration/lint và Compose config. Main ở HEAD `dc0671c` hiện có `core-ci.yml`; Compose trên main chỉ định nghĩa PG, Core (kèm worker nội bộ) và Web. Snapshot `lumi-design/22` mốc `55324dc` ghi Web/Cloud Run Core/Neon mock được triển khai từ `main`, và một image history không đồng bộ đã xuất hiện trước đó.

Không thấy workflow tự động deploy, release manifest, registry image digest mapping hoặc CD infrastructure trong tree đã khảo sát. GitHub báo không có push workflow run gắn với `47c8e21` (report-only commit); không dùng kết quả đó để kết luận trạng thái CI của các commit application trước. `main` HEAD `dc0671c` là source branch hiện tại, **không chứng minh** Cloud Run/Vercel đang chạy đúng commit đó. Cần lấy deployment ID, immutable image digest, revision/build SHA và CI run liên kết từ provider console. Không phát hiện bằng chứng một service đang chạy từ branch riêng thành viên; exact runtime provenance vẫn UNKNOWN.

## 10. AI/RAG runtime và cấu hình mô hình

- AI service image dùng Python 3.12 và cài `services/rag` qua `[rag]` optional dependency; API và background worker là processes riêng. Root Compose mặc định 2 RAG workers + 1 background worker; app config fallback mặc định là 4 + 2 khi không override. Các số đó là cấu hình, không phải sizing benchmark.
- Dense embedding trong RAG adapter là **BAAI/bge-m3 ONNX**, 1024 chiều, `cls_l2`, CPUExecutionProvider; giới hạn input mặc định 512 tokens, threads default 2. Model và tokenizer path/repo/revision/variant được cấu hình qua env và fingerprint SHA. (Sources: `services/rag/embedding/bge_embedding.py`, `services/rag/search/text_reranking.py`, `docs/architect/microservices-v1/rag/DESIGN.md` §embedding/retrieval.)
- Reranking là tùy chọn ONNX cross-encoder trên CPU, provenance bắt buộc qua repo/revision/variant; model identity và artifact size không được pin thành một giá trị cụ thể trong env template. Khi chưa cấu hình, không được giả định reranker đang chạy.
- IDP gồm native PDF/Office parsing CPU, Tesseract/OpenCV OCR CPU; PP-DocLayoutV3 có CPU/GPU path; selective PaddleOCR-VL 1.6 GGUF đi qua llama.cpp loopback GPU on-demand theo RAG README/DESIGN. Không tải hoặc dò model artifacts trong khảo sát này; kích thước, hash, revision, license, load footprint và throughput hiện tại **UNKNOWN**.
- Local compose `.env.example` để `LLAMA_MODE=disabled`. Local ONNX CPU là thiết kế và không tạo GPU requirement bắt buộc; GPU chỉ hữu ích cho IDP/VLM path cụ thể. Không có bằng chứng local model generation hoặc external OpenRouter provider được bật ở current cloud. OpenRouter test budget guard `$2.50` chỉ là Testing config, không phải billing balance/production monthly budget.
- **Ước tính tải 2–3 người:** CPU-only có thể đủ nếu query trên corpus đã index, concurrency nhỏ, embeddings ONNX/optional reranker nhẹ và generation dùng provider được duyệt hoặc giữ disabled. Ingestion OCR/VLM và local LLM có mức RAM/VRAM khác biệt lớn. Chưa có real inference, QAS-06 hoặc mixed-workload benchmark để bảo đảm thời gian đáp ứng/capacity; không được nâng suy đoán này thành PASS.

## 11. Chi phí

| Khoản | Trạng thái bằng chứng ngày 2026-12-03 |
|---|---|
| Vercel frontend | Owner xác nhận đang chạy; plan, request/build quota, monthly amount UNKNOWN |
| Cloud Run Core | Owner xác nhận đang chạy; min/max instances, CPU/memory, billing, egress UNKNOWN |
| Neon PostgreSQL | Owner xác nhận đang chạy; plan, storage, compute, backup/restore add-ons, overage UNKNOWN |
| Domain/DNS/TLS | Provider, renewal date và giá UNKNOWN |
| Document/object storage | Không có cloud bucket được xác nhận; nếu có billing thì UNKNOWN |
| OpenRouter/LLM | Không gọi API trong Testing evidence gần nhất; account balance, paid use và production spending cap UNKNOWN. Local config `$2.50` guard không chứng minh usage/cost thực |
| CKey Testing rental | Chi phí một lần, không phải vận hành hằng tháng. Report Phase 5 ước tính khoảng 5.234 VND pro-rata / 5.262 VND nếu làm tròn 3 giờ cho phiên gần nhất; vượt hard deadline khoảng 9 phút và provider billing cuối cùng chưa xác minh |
| Tổng chi phí cloud hiện tại | **UNKNOWN** — không có billing dashboard evidence; không thể suy ra free tier hoặc giá từ cấu hình |

## 12. Đánh giá các phương án triển khai tiết kiệm

Các sizing sau là estimate để lập kế hoạch, dựa trên service profiles/ClamAV bounds và 2–3 concurrent users mà Technical Lead cung cấp; không phải benchmark. Chúng không thay đổi FRS hoặc ngưỡng 358 CCU.

| Phương án | Reuse / complexity | Tài nguyên và chi phí | Security, persistence, AI/RAG | Nhận định sơ bộ |
|---|---|---|---|---|
| **A. Tận dụng cloud hiện có** | Reuse cao nhất; ít vận hành nếu còn đúng workload | Hạ tầng đã owner-confirmed; monthly cost/quota UNKNOWN, không estimate giá | Cần verify Vercel upload limits, Cloud Run ingress/concurrency/ephemeral FS, Neon quota/backup, worker trigger và Service JWT. RAG files/index phải persistent; 2–3 users likely low load but unmeasured | Ưu tiên kiểm kê bill/revision/health trước mọi mua mới. Nếu stack hiện tại chỉ có Core/Web, không giả định Document/Learning/AI đã tích hợp |
| **B. Một VPS CPU-only, Docker Compose** | Reuses root Compose; complexity vừa phải; single host/SPOF | **Estimate demo 2–3 users:** 4 vCPU, 8 GiB RAM, 80 GiB SSD nếu không local LLM/GPU OCR. **Safer full stack + ClamAV + CPU RAG:** 8 vCPU, 16 GiB RAM, ≥100 GiB SSD trống. Giá phụ thuộc provider/region, chưa xác minh | PG16 + named volumes đơn giản; bắt buộc off-host backup, firewall/TLS/secret provisioning. GPU không bắt buộc cho CPU ONNX/query-only; ingestion VLM/local LLM có thể vượt tài nguyên estimate | Fallback hợp lý nếu cloud cũ không còn phù hợp; thử acceptance trước khi đưa dữ liệu thật |
| **C. Hybrid: Web hosting riêng + backend VPS + managed PG** | Có thể reuse Web host; nhiều trust/network/provider configs hơn | VPS theo estimate B; managed PG và frontend bills UNKNOWN | Upload qua Vercel proxy có thể giới hạn body; backend database egress/TLS, backup, CORS/cookie same-site, object/index storage phải xử lý. Không có cấu hình integration hiện hành chứng minh hybrid hoạt động | Chỉ chọn khi Web host còn hiệu quả và upload/data paths đã kiểm chứng |
| **D. Local/self-hosted demo** | Reuse workstation, gần như không thêm provisioning; maintenance thủ công | Không có hosting bill thêm; điện/Internet/domain cost UNKNOWN. Workstation hiện có 7.7 GiB RAM và Docker daemon unavailable, nên không đủ bằng chứng có thể chạy full Compose hiện tại | Không high availability, host phải bật và mở mạng an toàn; local Compose binds loopback. GPU/LLM không xác minh | Có thể dùng trình diễn cục bộ sau khi Docker ổn định; không phù hợp deployment public hoặc lưu trữ lâu dài |

Không đề xuất chuyển microservices thành monolith, cũng không yêu cầu GPU mặc định. Các phương án B/C cần operator vận hành backup, patch, key rotation, incident response và cost monitoring; một VPS không tự tạo HA.

## 13. Khoảng trống deployment hiện tại

1. Không có inventory hiện hành của project/deployment IDs, domain, Cloud Run revision, Vercel deployment ID, Neon cluster/schema head hay mapping tới Git SHA/image digest.
2. Owner nói cloud từ `main` còn hoạt động, nhưng chưa có runtime health evidence mới hơn snapshot 2026-10-31; integration services Document/Learning/Notification/AI chưa được xác nhận deploy.
3. Không có Production-specific Compose/IaC/CD workflow trong repo. Deployment/release/migration/rollback và secret rotation runbook chưa thể hiện end-to-end.
4. Không xác minh TLS/DNS, ingress allowlist, CORS, Cloud Run min/max instance, Vercel plan/body limits, Neon network/connection limits hoặc secret stores.
5. Không có evidence backup schedule, restore test, offsite Document files/RAG index, retention hoặc RPO/RTO.
6. Không có ClamAV signature freshness/readiness hay Document malware-scan runtime evidence trên cloud.
7. AI artifacts/model revisions/hashes/sizes, corpus/index identity, worker replicas/concurrency và actual LLM provider/budget/quota chưa biết. Real inference và 358 CCU acceptance vẫn **NOT RUN** theo consolidated report Section 19.
8. Chi phí monthly/free-tier và billing guard hiện hành chưa xác minh. Mức Testing rental trước đây không được cộng vào Production monthly cost.

## 14. Thông tin cần Technical Lead / owner cung cấp

| Cần cung cấp | Mục đích |
|---|---|
| Vercel project/deployment ID, production branch, domain, live health/release SHA, plan/billing summary | Xác minh Web/BFF còn chạy, exact branch/image, chi phí và upload path |
| Cloud Run service/revision, region, image digest, source SHA, ingress/auth, CPU/RAM/concurrency/min-max instances, worker trigger | Xác minh Core/worker runtime, security, persistence và phí |
| Neon project/branch/major version, DB separation, connection limits/pooler, network restrictions, backup/PITR/restore evidence, schema heads | Đánh giá integrity, capacity, recovery và chi phí mà không đọc dữ liệu |
| Có/không deploy Document, Learning, Notification, AI/RAG; provider/project/revision/branch/commit/owner cho mỗi thành phần | Xác định phạm vi MVP thật, không suy diễn từ Compose |
| Deployment identities/runtime service keys, secret manager references và key rotation owner (không gửi secret values) | Đánh giá Service JWT trust provisioning và rotation |
| Domain/DNS/TLS owner, CORS origins, ingress firewall, Cloud Storage bucket/index storage và backup policy | Đóng network/data-persistence gaps |
| ClamAV service/definitions readiness, RAG model repo/revision/hash/size, index/corpus identity, inference location | Xác định điều kiện ingestion/query thực tế |
| Current billing period, monthly costs/quotas/limits cho frontend, compute, DB, storage/domain/AI (chỉ summary, không credentials) | So sánh option tiết kiệm và đặt guard rails |
| Xác nhận phân biệt demo 2–3 users với acceptance workload 358 CCU; không thay đổi FRS | Lập plan kiểm thử đúng scope; 358 CCU vẫn target cho tới quyết định chính thức |

## 15. Khuyến nghị sơ bộ (chưa được phê duyệt)

1. **Không mua thêm server hoặc thay kiến trúc ngay.** Owner xác nhận Vercel/Cloud Run/Neon còn hoạt động; trước tiên lấy revision, image digest/source SHA, health, DB backup status và billing summary. Chỉ cần thông tin read-only, không cần gửi credential.
2. Nếu cloud đó chỉ hỗ trợ Web/Core, ghi rõ MVP capability gaps; không tuyên bố full-stack Learning/Document/AI/Notification đã deploy. Đối chiếu integration branch với `main` bằng deployment plan riêng, không tự deploy.
3. Nếu cần một môi trường demo mới và existing cloud không sử dụng được, ưu tiên thử Compose trên một VPS 4 vCPU/8 GiB/80 GiB cho 2–3 users CPU-only khi corpus đã index; chọn 8 vCPU/16 GiB/≥100 GiB cho full stack + ClamAV/CPU RAG. Xem đây là **ước tính thử nghiệm**; giữ GPU optional cho path OCR/VLM cụ thể.
4. Trước dữ liệu học sinh thật: hoàn tất owner/policy decisions, Service JWT provisioning/rotation, HTTPS/ingress review, persistent files/index, off-host backup và restore drill, malware scanner readiness, real E2E và security checks. Mọi tiêu chí chưa test giữ NOT RUN/BLOCKED.
5. Giữ nguyên requirement 358 CCU ở FRS/acceptance; tách acceptance này khỏi mục tiêu sử dụng demo 2–3 người. Không dùng sizing 2–3 người hoặc kiểm thử service-level làm bằng chứng đạt 358 CCU.

**Kết luận:** A là hướng kiểm chứng đầu tiên vì tận dụng triển khai owner xác nhận đang hoạt động và tránh phát sinh hạ tầng; đây không phải quyết định triển khai. Hiện trạng được khảo sát không đủ bằng chứng để tuyên bố toàn bộ MVP stack đang chạy hoặc Production thật an toàn cho dữ liệu học sinh. `READY FOR FULL REQUIREMENTS ACCEPTANCE` vẫn **NO/NOT ESTABLISHED**; acceptance 358 CCU, runtime gates và backup/recovery giữ nguyên trạng thái trong `13_TEAM_CONSOLIDATION_REPORT.md`.
