# PHẦN B — KIẾN TRÚC TRIỂN KHAI, HẠ TẦNG VÀ CẤU HÌNH MÔI TRƯỜNG

**Mã:** LUMI-DEP-002 · **Trạng thái:** `CODE-GROUNDED + PROPOSED` phải đọc theo từng mục.  
**Mốc đối chiếu:** Đồng bộ codebase ngày `2026-11-22` (`compose.yaml` + `compose.full.yaml` cho 4 backend services + 4 workers + Web + PG16; `core-ci.yml`, `ai-ci.yml`, `learning-ci.yml`). Không tự suy diễn trạng thái runtime production từ tài liệu thiết kế.

## B1. Định nghĩa ba kiến trúc cần tách biệt

1. **Kiến trúc chức năng**: hệ thống gồm các thành phần chịu trách nhiệm nghiệp vụ nào. Dùng bản đồ năng lực A02 và component A05.
2. **Kiến trúc logic theo tầng**: dữ liệu đi qua Presentation, Proxy, Application, Persistence, Operations thế nào. Dùng A03.
3. **Kiến trúc triển khai thực tế**: tại mỗi môi trường có những runtime/host/volume/network nào, có lỗi gì thì bị ảnh hưởng đến đâu. Dùng A06–A09. Không dùng mô hình `Kubernetes + Redis + RabbitMQ` chỉ vì muốn sơ đồ nhìn “enterprise”.

## B2. Sơ đồ triển khai local — Docker Compose

**A06 - Triển khai tại máy phát triển**

```mermaid
flowchart LR
  subgraph Host["Máy phát triển — Docker Compose"]
    B["Trình duyệt"] -->|localhost:3000| W["web :3000 / Next.js"]
    W -->|HTTP nội bộ| C["core :8000 / FastAPI"]
    C --> DB[("db :5432 / PostgreSQL 16")]
    K["notification-worker"] --> DB
    M["migrate / Alembic"] --> DB
    DB <--> V[("Docker volume pgdata")]
  end
```

[Nguồn sơ đồ](diagrams_arch/A06_Deployment_Local.mmd)

### B2.1. Bảng triển khai `compose.yaml` + `compose.full.yaml` đã đối chiếu

| Đơn vị | File Compose | Cổng host / container | Phụ thuộc trước startup | Dữ liệu bền vững / Ghi chú an toàn |
|---|---|---|---|---|
| `db` | `compose.yaml` | `127.0.0.1:${POSTGRES_PORT:-5432}:5432` | Không | PostgreSQL 16 + volume `pgdata`; `init-document-db.sh` tạo role/schema `document_svc` tách biệt |
| `migrate`, `core`, `notification-worker` | `compose.yaml` | Core `127.0.0.1:${CORE_PORT:-8000}:8000` | `db` healthy | Schema `core`; `read_only`, `tmpfs /tmp`, drop caps; Core cấp `/internal/v1/auth/introspect`, `/classes/{id}/access`, `/calendar/learning-deadlines`, `/notifications/learning-events` |
| `document-db-init`, `document-migrate`, `document`, `document-worker` | `compose.yaml` | Document `127.0.0.1:${DOCUMENT_PORT:-8001}:8001` | `db` healthy, `core` healthy (API) | Schema `document` + volume `document_data`; IDP worker xử lý 5 định dạng (`20 MB` / `300 trang`) bằng `SKIP LOCKED` |
| `learning-migrate`, `learning`, `learning-worker` | `compose.full.yaml` | Learning `127.0.0.1:${LEARNING_PORT:-8003}:8003` | `db` healthy, `learning-migrate` | Schema `learning` + volume `learning_blobs`; `CORE_API_URL=http://core:8000`, `AI_MODE=http` (`http://ai:8001`), **`DOCUMENT_MODE=${LEARNING_DOCUMENT_MODE:-http}` (`http://document:8001`)**; worker sweeper D6/timer + outbox deadlines & thông báo |
| `ai-migrate`, `ai`, `ai-worker` | `compose.full.yaml` | AI host **`127.0.0.1:${AI_PORT:-8002}:8001`** | `db` healthy, `ai-migrate` | Schema `ai`; `CORE_API_URL=http://core:8000`, `LEARNING_MODE=http` (`http://learning:8003`), `DOCUMENT_MODE=${DOCUMENT_MODE:-disabled}` (`http://document:8001`), `LLAMA_MODE=${LLAMA_MODE:-disabled}`; ánh xạ cổng host `8002` tránh xung đột cổng `8001` với Document |
| `web` | `compose.yaml` + `compose.full.yaml` | Web `127.0.0.1:${WEB_PORT:-3000}:3000` | `core` & `document` healthy | Next.js live adapter + 3 route proxy cô lập (`/api/v1/*` Core+Document, `/api/ai/v1/*`, `/api/learning/v1/*`) |

> **Quan trọng:** Bảng trên phản ánh cấu hình `docker compose -f compose.yaml -f compose.full.yaml` đã kiểm tra hợp lệ bằng `docker compose config --quiet`. Các dịch vụ vẫn giữ khả năng cô lập lỗi (`QAS-01`/`QAS-02`): có thể khởi chạy chỉ Core+Document+Web bằng `compose.yaml`, hoặc đầy đủ 4 service bằng `compose.yaml` + `compose.full.yaml`.

**Trạng thái triển khai liên service (`2026-11-22`):**
- Document (`compose.yaml`, `TASK-017E/G/H`): đã tích hợp và có bằng chứng E2E Docker Compose lịch sử (`13/13 PASS`).
- AI + Learning (`compose.full.yaml`, `TASK-018` / `TASK-019`): đã cấu hình migration, API, workers và kết nối mạng nội bộ (`core`, `document`, `ai`, `learning`, `web`). Khi chạy `LLAMA_MODE=local` cần gắn model GGUF + executable llama.cpp cục bộ; khi chạy full PostgreSQL runtime test suite cần truyền `TEST_DATABASE_URL` / `AI_TEST_DATABASE_URL` / `LEARNING_TEST_DATABASE_URL`.

### B2.2. Chuỗi khởi động và điều kiện thành công

1. Docker tạo volume và DB; đợi `pg_isready` healthy.
2. Job Alembic chạy `upgrade head`; nếu migration fail, không được khởi động Core ứng dụng với schema lệch.
3. Core khởi động, readiness `/health/ready` kiểm tra DB usable và schema; liveness `/health/live` chỉ xác nhận process sống.
4. Web chạy khi Core healthy; browser gọi `/api/v1` trên cùng origin với Web, không gọi SQL.
5. Worker claim sự kiện theo transaction; nếu có SMTP cấu hình hợp lệ mới gửi staff invitation/recovery.
6. Các thay đổi env/secret phải được đồng bộ cho Core API và worker dùng chung secret/token semantics.

### B2.3. Runbook mẫu local — không phá dữ liệu

```bash
# 1. Đứng ở root monorepo, xem trước cấu hình
cp .env.example .env                   # chỉ khi chưa có .env
# 2. CHỈNH trước khi chạy: SECRET_KEY và INTERNAL_SERVICE_SECRET >= 32 ký tự,
#    DATABASE_URL/POSTGRES_* nhất quán, COOKIE_SECURE=false chỉ local HTTP.
docker compose config --quiet
# 3. Build, chạy, đợi health; KHÔNG xóa volume sẵn có
docker compose up --build -d --wait
# 4. Xác minh
docker compose exec -T core python -m alembic check
curl -fsS http://localhost:8000/health/live
curl -fsS http://localhost:8000/health/ready
curl -I http://localhost:3000/
# 5. Xem trạng thái và log đã redacted
docker compose ps
docker compose logs --tail 100 core notification-worker
```

Các lệnh minh họa trên là **runbook đề xuất để thực hiện**. Chúng không được coi là đã chạy trong lần biên soạn tài liệu này. Không chạy `docker compose down -v`, `docker volume prune`, `alembic downgrade` hoặc seed lên DB có dữ liệu chưa được xác minh.

## B3. Sơ đồ triển khai CI và quy trình test tự động

**A07 - Môi trường tích hợp liên tục**

```mermaid
flowchart TB
  G["Push / Pull Request / kích hoạt thủ công"] --> T["Kiểm thử Core — PostgreSQL 16, Ruff, Alembic, pytest"]
  G --> W["Biên dịch và kiểm tra Web — Node.js 22"]
  G --> S["Khởi động thử bằng Compose — Core / Web / DB / Worker"]
  G -.-> L["Kiểm tra tải Core theo yêu cầu — 100 người dùng, 600 giây"]
  T --> E["Bằng chứng: JUnit / coverage / truy vết yêu cầu"]
  L --> E
```

[Nguồn sơ đồ](diagrams_arch/A07_Deployment_CI.mmd)

### B3.1. Các workflow CI hiện có trong `.github/workflows/`

| Workflow & Job chính | Hạ tầng | Chạy gì | Phạm vi & giới hạn |
|---|---|---|---|
| `core-ci.yml` → `core-tests`, `document-tests`, `web-build`, `compose-smoke`, `core-load` | Ubuntu runner; PostgreSQL 16; Python 3.12; Node 22 | Ruff, Alembic upgrade/check/heads, pytest Core + Document (`document_svc`), `npm run check` + `npm run build`, Compose smoke (`compose.yaml`) | Phủ Core + Document + Web + Compose base; chưa tự chạy full-stack `compose.full.yaml` E2E |
| `ai-ci.yml` → `ai-tests`, `cross-service-wire-tests`, `ai-docker-build`, `web-check-and-build` | Ubuntu runner; PostgreSQL 16; Python 3.12; Node 22 | Ruff check/format, Alembic upgrade/check/heads, AI pytest (PG16), wire tests Core ↔ Learning ↔ AI + Document payload contracts, Docker build AI, Web check/build | Phủ AI + RAG + wire Core↔Learning↔AI + Web; chưa có GGUF model thật trên CI để đo `QAS-06` |
| `learning-ci.yml` → `learning-tests`, `learning-docker-build`, `web-check-and-build` | Ubuntu runner; PostgreSQL 16; Python 3.12; Node 22 | Ruff check, Alembic upgrade/check/heads, Learning pytest (gồm `QAS-03` 1.000 concurrent/retry & PG16 migrations), Docker build Learning, Web check/build | Phủ Learning L0–L4 + PG16 + Web; chưa tự benchmark `QAS-05` TP-01 |

**Thiết kế kiểm chứng đúng:** lưu source commit, quy trình xử lý run ID, runner type, Postgres version, config pool, migration head, JUnit, `scope mismatch`, phía máy chủ p95, client p95. Không gộp client-loopback latency với phía máy chủ service time; không coi output build là bài kiểm thử E2E.

## B4. Mô hình cloud đã được báo cáo — môi trường giả lập triển khai chính thức

**A08 - Triển khai trực tuyến tại môi trường giả lập**

```mermaid
flowchart LR
  B["Trình duyệt — HTTPS"] --> V["Vercel — giao diện Next.js và chuyển tiếp API"]
  V -->|HTTPS| C["Cloud Run — dịch vụ lõi FastAPI"]
  C --> N[("Neon — PostgreSQL 16 / dữ liệu trường giả lập")]
  W["Tác vụ nền — trạng thái vận hành cần xác minh"] -.-> N
  W -.-> M["Nhà cung cấp SMTP — xác nhận thư đến còn cần kiểm thử"]
  G["GitHub main, kết quả CI, mã phiên bản"] -. "đối chiếu nguồn phát hành" .-> C
```

[Nguồn sơ đồ](diagrams_arch/A08_Deployment_Cloud_Mock.mmd)

### B4.1. Phân biệt một môi trường hoạt động và hạ tầng mục tiêu

| Vai trò | Nền tảng theo tài liệu dự án | Trạng thái | Cần xác minh khi thực nghiệm mới |
|---|---|---|---|
| Public Web | Vercel + Next.js proxy | REPORTED DEPLOYED | Deployment ID, Web origin, live data mode, browser journeys |
| Core API | Cloud Run | REPORTED DEPLOYED | Revision, image digest, health, SQL connection, concurrency settings |
| PostgreSQL | Neon PostgreSQL 16 | REPORTED DEPLOYED | DB identifier không nhạy cảm, schema head, connection safety |
| Staff email | SMTP provider đã có staging evidence | VERIFIED ON PRIOR STAGING | Sender, recipient channel, link host, received/delivered status, expiry |
| Notification worker | Core image + worker runtime theo design | PARTIAL EVIDENCE | Worker invocation/trigger/credentials/batch, inbox end-to-end |
| Production thực | Chưa có bằng chứng sẵn sàng cho dữ liệu học sinh thật | NOT APPROVED | Privacy policy, identity verification, backup, recovery, load, release acceptance |

**Lưu ý phát hành:** trong lịch sử 30/10 có image được xây dựng từ mã nguồn chưa đồng bộ với kho Git; PR #38 sau đó đã hợp nhất Core/Web. Theo cập nhật trên `main` ngày 31/10/2026, Core Production mock đã triển khai image `production-mock-a01985e`, revision `lumi-core-api-production-00002-7jm`; kết nối PostgreSQL và cấu hình `PUBLIC_WEB_URL` cho API và tác vụ nền đã được ghi nhận. Tuy nhiên, nội dung thư mời/khôi phục thực nhận **chưa được xác minh sau lần triển khai này**; cần phát sinh yêu cầu mới và kiểm tra trực tiếp. Trước mỗi lần phát hành tiếp theo vẫn phải đối chiếu image digest, mã nguồn, kết quả CI và cấu hình môi trường; không công khai đường dẫn nhạy cảm hay thông tin xác thực.

### B4.2. Luồng request thực tế cần đo trong cloud

1. Browser HTTPS → Vercel Web.
2. Browser gọi `https://<web-origin>/api/v1/*`, Next.js proxy xác định operation allowlist và kiểm tra Origin khi mutate.
3. Proxy server → Cloud Run Core qua HTTPS.
4. Core xác thực access JWT/cookie session, tìm role và trường hiện hành; sau đó truy vấn Neon PostgreSQL 16.
5. Core trả lỗi ổn định có correlation ID; Web trình bày lỗi đúng nghĩa, không chuyển sang mock.
6. Worker cập nhật inbox/SMTP theo nghiệp vụ; browser kiểm tra kết quả sau khi sự kiện thực sự được xử lý.

> **Giới hạn Cloud Proxy cho Document Service (ADR-002):** Giới hạn kích thước request body của Vercel Functions (khoảng `4,5 MB`; cần kiểm chứng lại tài liệu Vercel hiện hành khi cấu hình cloud) sẽ chặn tệp mẫu `10 MB` của `TP-01` và hạn mức `20 MB` nếu upload đi qua Next.js proxy trên Vercel. Vì vậy, **P1 demo bảo vệ chạy hoàn toàn bằng Docker Compose** (mục B2); upload trực tiếp từ trình duyệt lên **GCS qua signed URL** được hoãn sang **P2** (`TASK-017E`).

**Không mặc định** có private VPC, WAF, API gateway chuyên dụng, autoscaling nhiều replica, CDN cache nghiệp vụ, đọc DB replica hay DR region. Nếu các thành phần đó được chọn sau, phải có ADR, bản vẽ mới, test và quyết định chi phí/vận hành.

## B5. Kiến trúc mạng và vùng tin cậy

**A09 - Ranh giới bảo mật**

```mermaid
flowchart LR
  subgraph U["Vùng không tin cậy"]
    B["Trình duyệt — URL và dữ liệu gửi lên không phải quyền truy cập"]
  end
  subgraph W["Tầng web"]
    P["Chuyển tiếp API — danh sách thao tác cho phép, kiểm tra Origin"]
  end
  subgraph C["Tầng nghiệp vụ"]
    A["Core — JWT, vai trò, trạng thái, phạm vi trường/lớp"]
    K["Tác vụ nền — dữ liệu sự kiện được kiểm soát"]
  end
  subgraph D["Vùng dữ liệu"]
    DB[("PostgreSQL Core")]
  end
  B --> P --> A --> DB
  K --> DB
```

[Nguồn sơ đồ](diagrams_arch/A09_Trust_Boundaries.mmd)

| Vùng | Mức tin cậy | Tài sản | Kiểm soát phải có | Rủi ro kiểm thử |
|---|---|---|---|---|
| Browser/client | Không tin cậy | User input, token truy cập, form | Server authorization bắt buộc | IDOR, forged class_id, cached stale data |
| Web server/proxy | Tin cậy có giới hạn | Upstream URL, cookie forwarding | Operation allowlist, exact Origin, no cross-service secret | SSRF, spoofed Origin, header leakage |
| Core API | Biên authoritative | Identity, membership, role, PII, audit | JWT/session validation, scope hiện hành, transaction, error redaction | Cross-school, replay, race, 500 leak |
| Worker | Process máy chủ | Outbox, inbox, delivery secrets | Allowlist event, service secret, retry/dedup, no credentials in public logs | Delivery to wrong user, stuck retry, poison event |
| Database | Tin cậy cao | Credentials hash, audit, grades future | Connection permission, migrations, backups, data isolation | SQL injection, orphan FK, accidental delete |
| SMTP/provider | Bên thứ ba | Staff delivery only | TLS, scope recipient, no token logs, reissue/retry | Email duplicate, expired link, provider outage |

### B5.1. Biểu đồ môi trường/địa chỉ phải ghi gì?

Một bản triển khai **hoàn chỉnh** cần có: tên môi trường, vùng cloud, URL/public hostname, TCP/HTTPS port, ingress/egress, DNS, TLS termination, VPC/subnet nếu có, database port/internal network, secret store, firewall/allowlist, image digest và revision, chính sách backup, log retention. Những giá trị chưa có trong source Lumi phải được đặt là `TBD/Operator Decision`, không tự tạo subnet IP, production domain hoặc security group ID.

## B6. Ma trận môi trường chuẩn của Lumi

| Thuộc tính | Local Dev | CI Core/Web | Preview/Staging | Production Mock | Production thật |
|---|---|---|---|---|---|
| Đối tượng | Dev | CI | QA/Reviewer | Diễn tập release | Học sinh/giáo viên thật |
| DB | Compose PG16 | PG16 riêng runner | Neon staging (theo repo) | Neon mock (theo repo) | Chưa phê duyệt |
| Dữ liệu | Synthetic | Synthetic/fixture | Synthetic/staging accounts | `Lumi Mock School` | Chỉ sau policy |
| Auth | Real Core trên dev | Real tests | Live sessions | Real API, pending manual acceptance | TBD rollout |
| Email | Mock/disconnected | Fake SMTP adapter | SMTP staging đã có bằng chứng | Cần xác minh receipt | Sẵn sàng vận hành chính thức approval |
| Web | Next.js live hoặc `dev:mock` riêng | Build/test | Preview live | Vercel production live | Sau go/no-go |
| Chỉ số đo | Smoke | pytest/lint/build | Browser E2E | Browser+release verification | SLA/RPO/RTO/capacity TBD |
| Xóa dữ liệu | Không xóa volume vô cớ | DB tạo/hủy runner | Script destructive có guard | Chỉ operator cho phép | Theo runbook/retention |

## B7. Định cỡ tài nguyên và đánh giá khả năng đáp ứng tải

### B7.1. Những số **đã được định nghĩa**

- PostgreSQL 16 trong Compose và CI; `DATABASE_POOL_SIZE=5`, `DATABASE_MAX_OVERFLOW=10`, `DATABASE_POOL_TIMEOUT_SECONDS=3` ở cấu hình mẫu local.
- API Core readiness/liveness, worker; Node 22 trong Web CI, Python 3.12 trong Core CI.
- **QAS TP-01 test fixture**: 100 users đồng thời, 10 lớp, 50 học sinh/lớp, 20 tài liệu/lớp, tệp trung bình 10MB, 30 câu mỗi bài đánh giá, chạy ổn định 10 phút. Các tham số Document/Learning là target tương lai, không phải bài đo Core hiện tại.
- Core class-list benchmark lịch sử 30/10: 58.521 HTTP 200/58.521, phía máy chủ p95 ~21,84ms, client-loopback p95 ~672,04ms, 0 scope mismatch, môi trường máy chia sẻ (không đại diện production end-user SLA).

### B7.2. Những số **chưa được phép bịa**

- Cỡ VM/Cloud Run CPU/RAM, Vercel plan, Neon storage quota, autoscaling min/max, chi phí/tháng, RPO/RTO, latency ngoài Việt Nam, throughput full product hoặc 358 CCU production.
- Nguồn thiết kế cần thực nghiệm CPU/RAM, connection pool, DB locks, event lag, SMTP capacity và concurrent workflows. Không thể kết luận chỉ từ phép đo class-list đơn lẻ.

### B7.3. Quy trình đánh giá năng lực đáp ứng tải có thể tái lập

1. Xác nhận mô hình tải (lớp học, tỷ lệ login, xem feed, bình luận, import, archive, inbox; phân bố tương tác).
2. Bắt đầu 100 CCU theo Core TP-01, đo warm-up, p95/p99 server, p95 browser, error rate, DB CPU/memory/locks, queue lag.
3. Nếu yêu cầu 358 CCU vẫn có hiệu lực, xây mô hình tải riêng có phân bổ học sinh/giáo viên/Admin, không nhân kết quả 100 user bằng 3,58.
4. Theo dõi khi test 1 worker (baseline); multi-worker cần xử lý process-local idempotency/rate-limit theo Issue #20 trước khi tăng replica.
5. Đánh giá thêm production network, auth token rotation và 409 conflict khi thao tác đồng thời.
6. Chỉ đưa thông số vào bảng sizing approved sau khi đo và review.

## B8. Hai sơ đồ triển khai cần sử dụng trong báo cáo thẩm định

- **Sơ đồ “thực tại”**: Vercel → Cloud Run Core → Neon + worker/SMTP (đánh dấu phần worker chưa được xác minh), ghi commit runtime và ngày chụp bằng chứng. Không phóng đại đảm bảo sẵn sàng cao.
- **Sơ đồ “mục tiêu tương lai”**: Web + Core + Document/Learning/LI, DB riêng theo ownership; có ghi `PROPOSED`, hạ tầng/storage/message broker chưa chốt, không ép Kubernetes hay microservice đều nằm trên host riêng.

Đây là hai trang khác nhau; không dùng đường mũi tên liền từ Web đến Document khi service Document chưa có API được duyệt.