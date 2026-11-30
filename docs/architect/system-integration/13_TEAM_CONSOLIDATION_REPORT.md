# Báo cáo triển khai team consolidation

**Ngày:** 2026-11-30  
**Branch:** `integration/team-consolidation`
**Baseline:** `58d3a2fbd953a826fd516aa15db902df073d3b98`  
**Merge checkpoint:** `66188b4340384d5fc57fade8e79e9f9a8e58090c`
**Trạng thái:** IMPLEMENTED LOCALLY — chưa push; Phase 4 chưa được nghiệm thu.

## Phạm vi và bảo toàn contribution

Ba PR đã được merge trước lượt implementation này và không merge lại: PR #50 Landing (`cee6841`), PR #51 RAG/DeepDoc (`5e7ff12`), PR #52 AI/RAG/Core/Web (`53709d7`). Merge commits và lịch sử tác giả được giữ nguyên. Working tree gốc, `docs/problem/` và `stitch-rag-consistency.zip` được bảo toàn; implementation diễn ra trong isolated worktree này. Không pull `main`, truy cập Production, deploy hoặc tạo PR.

Candidate giữ Core/Document/Learning/Notification ownership baseline, shared Service JWT RS256, RAG contribution và Tutor UI chọn lọc. Các route/API frontend song song không tương thích của PR #52 được loại khỏi candidate; Tutor paths dùng BFF `/api/v1`. Landing page, Document/Learning/Notification live flows và Practice P1 protection được giữ. Tutor citations, split viewer và reasoning UI có mặt; Document hiện chưa có public authorized preview/locator contract nên preview hiển thị unavailable, không giả lập nguồn.

## Implementation

### Authentication, authorization và BFF

- AI dùng shared `lumi_service_auth` RS256 Service JWT, trusted issuer/kid/audience/scope và caller allowlist; AI không cần Core HS256 signing secret hay `X-Service-Key`.
- User bearer được introspect qua CORE-10, bao gồm trạng thái session hiện tại. Lớp/classroom access gọi CORE-04 `AI_QUERY`; từ chối và dependency failure đều fail closed. Teacher Tutor config chưa có accepted permission mapping nên không được mở.
- Internal AI routes kiểm audience/scope/caller cụ thể. BFF chỉ chuyển user Authorization qua exact allowlist; không chuyển refresh cookie hoặc service key.

### Document ↔ AI

- Có durable, idempotent ingestion submission/status với local và remote job identity, lease/fencing, worker recovery và bounded retry; Document source retrieval được giới hạn theo job.
- Worker xác minh Service JWT, job correlation, content type, size và SHA-256; kiểm tra Document classroom scope/source trước xử lý và publish. Index chỉ READY khi ingest/index compatibility và auto-publish checks thành công. AI kiểm `index_ref` hiện hành trước khi phục vụ, và citation source được revalidate.
- HTTP 409 idempotency conflict được giữ trong durable reconciliation hold, không xác nhận FAILED, không đổi idempotency/execution identity và không tự retry sau backoff. Chưa có upstream reconciliation API: hold cần operator intervention và chỉ có thể tiếp tục sau khi remote state được xác minh.
- Các route preview/canonical/locator không có trong Document contract hiện tại; adapter fail closed hoặc trả citation location tổng quát, không bịa trang/tựa đề.

### Learning ↔ AI

- Có Learning-owned durable question-generation và grading job adapters, submit/status, idempotency, Service JWT authorization, source revalidation và worker recovery.
- D6 assessment-policy check chạy trước khi chấp nhận work; AI-generated question là draft cần review. Essay grade là suggestion, yêu cầu teacher confirmation; AI không ghi official grade hoặc publish kết quả.
- Chưa có accepted mapping cho difficulty tự do sang `biet|hieu|van_dung`; SHORT_ESSAY không được engine hiện tại hỗ trợ. Các trường hợp này kết thúc bằng trạng thái FAILED rõ ràng, không tạo output giả. Tutor config và legacy public quiz/export workflow không khả dụng nếu thiếu permission/contract tương thích.

### Core/Notification và frontend

- Core/Document/Learning notification outbox và Notification inbox/job implementation baseline được giữ. Khi verify ownership boundaries, phát hiện Core Notification import trực tiếp `ClassroomRepository`; đã thêm `get_notification_recipient_ids` vào Classroom public interface và chuyển consumer sang boundary đó.
- Tutor live client/BFF được nối vào AI routes, có streaming/error unavailable state và citation grouping. Document split preview vẫn unavailable do thiếu route được ủy quyền. Không bật mock fallback trong live mode.

### RAG và dependency security

- Không rewrite algorithms. Giữ IDP, canonical text schema, chunking v8/v10, retrieval/generation và compatibility/evaluation contribution của PR #51; runtime AI dùng pipeline đã cấu hình, không bật second default pipeline. Mismatch corpus/index bị từ chối thay vì phục vụ index không tương thích.
- `npm audit` hiện báo 0 vulnerabilities sau cập nhật tương thích cùng major: Next 15.5.29, PostCSS 8.5.34 và Sharp 0.35.6. Không dùng `--force`.

## Test evidence trên candidate hiện tại

Python 3.12 chạy qua isolated uv environment tại worktree. Kết quả thực chạy:

| Nhóm | Kết quả |
|---|---:|
| Core CORE-10/CORE-04/service JWT và public contracts | 111 passed |
| Document auth/internal API/Core identity/authorization/AI client | 38 passed |
| Learning D6/OpenAPI/AI integration/client/source/JWT | 27 passed |
| AI service auth, Document ingestion/client, Learning jobs, policy, tutor/runtime | 64 passed |
| Notification worker/resolver/public/inbox + Core delivery/contracts | 36 passed |
| RAG canonical/chunking/retrieval/generation/adaptive IDP | 171 passed |
| RAG legacy multi-hop/text compatibility | 7 passed |
| Frontend `npm run check` | 286 passed; boundaries và typecheck đạt |
| Frontend production build | PASS trong lượt xác minh candidate trước đó; source frontend không đổi sau build |
| `npm audit --audit-level=low` | 0 vulnerabilities |
| `alembic history` AI migrations | tuyến tính `<base>` → `0001` → `0005` |
| Root và AI Docker Compose `config --quiet` | PASS |
| Frontend `npm run build` | PASS; compile/typecheck/static pages/release output đạt |
| Ruff changed backend/app/test scope | PASS |
| `git diff --check` | PASS |

Một lần chạy Core test ban đầu thiếu `PYTHONPATH`; chạy lại với Core package path đạt 111/111. Một lần thử RAG dùng tên file test không tồn tại; danh sách đúng được xác định bằng `rg --files` và targeted suite đạt 171/171. Hai lỗi command/collection này không phải test failure của source.

## Trạng thái acceptance và gates

**Phase 4 chưa ACCEPTED. AI/RAG vẫn BLOCKED ở integration acceptance.** Các interface phía candidate đã được cài và test locally, nhưng cần AI owner/các service owner xác nhận và chạy acceptance trên môi trường chia sẻ. Các hạn chế còn lại:

- Production/Testing Service JWT keys, trusted key JSON và key rotation cần owner provision; không đưa credential vào repo.
- AI owner cần xác nhận exact Service JWT scopes/callers, ingestion DTO/status/reconciliation, Learning question/grading job DTO và error/idempotency semantics. Unknown remote execution phải giữ durable hold cho đến khi có reconciliation API/owner xác minh.
- Document owner cần accepted authorized preview/locator/canonical read API; Learning/AI owner cần chốt mapping question type/difficulty hoặc giữ các capability tương ứng unavailable.
- Teacher `AI_QUERY`/Tutor permission chưa được Core policy cho phép theo action model hiện tại; không tự cấp quyền.
- Analytics export chưa khả dụng nếu thiếu Learning-issued scope và policy/cohort semantics được chấp thuận.
- Notification delivery/outbox atomicity qua PostgreSQL/cross-service vẫn là Phase 3 acceptance gate; local tests không thay thế runtime persistence/delivery evidence.
- PostgreSQL migration/persistence, restart/fencing/fault injection, end-to-end Core/Document/Learning/AI/Notification và real model inference chưa xác minh. Docker daemon không chạy; image build chưa xác minh. Testing server endpoint/SSH fingerprint chưa được xác nhận, vì vậy không kết nối hoặc bỏ qua host-key checks.
- Python 3.12 đã được dùng cho local tests; server-runtime Python/deployment verification vẫn là gate.

Phase 5 hiện chỉ là chuẩn bị runtime acceptance cho tới khi Phase 4 exit criteria đạt; không có gate chưa kiểm chứng nào được đánh dấu PASS. Không push candidate vì contract/runtime integration gates vẫn mở. Chưa tạo commit trong lượt này; working tree giữ nguyên để tiếp tục review.

## Git checkpoint

Merge checkpoint là `66188b4340384d5fc57fade8e79e9f9a8e58090c`; implementation/report candidate được checkpoint local tại `cd8b9c58a95075cd5f87a24e8a7533c2e5a52a2f`. Remote `codex/rag-technical-discovery` vẫn tại baseline lịch sử và không có `integration/team-consolidation` remote branch. Không có push, PR, merge vào main hoặc deploy.
