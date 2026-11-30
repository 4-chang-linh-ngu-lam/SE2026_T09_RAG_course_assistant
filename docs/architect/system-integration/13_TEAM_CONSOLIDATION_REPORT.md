# Báo cáo team consolidation — checkpoint merge có kiểm soát

**Ngày:** 2026-11-30  
**Baseline:** `58d3a2fbd953a826fd516aa15db902df073d3b98`  
**Branch local:** `integration/team-consolidation`  
**Merge HEAD checkpoint:** `53709d775608434c074728c4a65f400da874d5bf`  
**Verdict:** **BLOCKED — chưa đủ điều kiện push hoặc Phase 4 acceptance**

## Kết quả merge

Đã fetch và xác minh lại các source heads, không có head mới so với preflight:

| Nguồn | Head | Merge commit |
|---|---|---|
| Baseline | `58d3a2fbd953a826fd516aa15db902df073d3b98` | Ancestor của HEAD |
| PR #50 — Landing | `27b0057d5d235eff328e0a6c8cce7862d9e6e8ee` | `cee6841` |
| PR #51 — RAG/DeepDoc | `5ca6e9ab7554ba5cd19890f94a2e65d47a485d5c` | `5e7ff12` |
| PR #52 — AI/RAG/Core/Web | `4d71c93a9dcc9f86531eefc586e1fbcebc34f228` | `53709d7` |

Các PR được kết hợp bằng merge commits, không squash/rebase. `git merge-base --is-ancestor` đã xác minh baseline và cả ba PR heads đều là ancestors của integration HEAD. Original commits/authors do đó được giữ trong lịch sử; không tạo commit giả.

## Conflict và contribution reconciliation

- **PR #50:** merge sạch, giữ landing page, mascot/mockup, Brand href, metadata và responsive styles. Frontend check chưa chạy được do thiếu dependency.
- **PR #51:** `services/rag/README.md` lấy nội dung Unified Adaptive Hybrid IDP/chunking v10 từ PR #51. File orchestration cũ bị xóa theo refactor của PR #51; implementation chuyển sang `services/rag/idp/pipeline/`. Cần tiếp tục xác minh callers và regression suite trên môi trường Python phù hợp.
- **PR #52:** conflicts được giải quyết theo ownership, không dùng blanket strategy: Core files xung đột và `BUSINESS_RULES.md` khôi phục về baseline; Document/Learning/Notification workflows xung đột giữ baseline; shared RAG paths chọn PR #52 làm ứng viên để giữ các cập nhật canonical/retrieval/generation; AI Service được giữ trong merge commit. Frontend PR #52 tree không typecheck được, nên working tree hiện tại chọn lại apps/web baseline `5e7ff12`; Tutor live UI của PR #52 chưa được tích hợp vào candidate tree.
- Core migration `0015_outbox_aggregate_type` và thay đổi Core notification recipient resolution không được giữ; chưa xác định accepted consumer yêu cầu `aggregate_type`. Core-10/CORE-04 và shared Service JWT baseline vẫn là authority.
- Các RAG utilities chỉ có ở PR #51 như late-interaction MaxSim, E5 alternative embedding, citation verification, legacy answer adapters, IDP publish/Marker/Vision compatibility và evaluation Docker/tools còn hiện diện trong merge tree. Chúng không được cấu hình làm default thứ hai. Cần audit imports, test coverage và corpus/index compatibility trước khi runtime acceptance. Cùng nhãn `idp-text-chunking-10` không đủ chứng minh canonical/encoder bundle tương thích.

## Blockers sau source review

Các điểm sau được xác minh trực tiếp trong source của branch, không phải giả định:

1. **AI Service authentication chưa đạt accepted contract:** `services/ai/app/common/auth.py` tự decode user JWT bằng HS256/Core secret và bảo vệ internal endpoints bằng `X-Service-Key`. Outbound Core/Document/Learning clients cũng gửi service keys. Cần chuyển sang shared `lumi_service_auth`, Service JWT RS256, đúng issuer/audience/scope/caller, dùng CORE-10 introspection và CORE-04 authorization. Không được provision Core HS256 secret cho AI.
2. **Document ↔ AI mismatch:** AI client gọi active-grants/locate/canonical routes và DTO khác Document baseline `rag-scope`, `rag-scope/validate`, job-scoped file. AI indexing routes không khớp Document durable ingestion submit/status/409 reconciliation contract. Source authorization/revocation và unknown remote execution vì vậy chưa đạt; phải fail closed.
3. **Learning ↔ AI mismatch:** AI Learning client dùng GET active-assessment và quiz export. Accepted Learning contract là POST D6 assessment-policy check với JWT audience/scope/caller, cùng Learning-owned generation/grading jobs. Không được xem quiz export là tương đương; Learning phải sở hữu official grades/teacher approval.
4. **Gateway/BFF:** PR #52 additions tạo route families `/api/ai/v1` và `/api/learning/v1` song song với baseline `/api/v1`. Chưa xác minh chúng đáp ứng single exact allowlist, cookie/Origin isolation và user-token-only forwarding. Cần port Tutor paths vào BFF được chấp thuận và loại bỏ parallel proxy contract trước acceptance.
5. **WIP reuse:** Workspace gốc còn nguyên các thay đổi Phase 4 AI integration chưa commit và `docs/problem/`, `stitch-rag-consistency.zip`; không sửa/reset/stash. Bản sao WIP được áp dụng vào isolated working tree dưới dạng candidate chưa commit cho Document JWT auth tests, Learning D6/AI adapters, Compose và contract docs; backend chưa chạy test. Tutor adapter WIP bị bỏ khỏi isolated tree sau khi frontend regression chỉ đạt 285/286; workspace gốc vẫn giữ nguyên nguồn WIP. Bản sao dự phòng phần WIP liên quan được giữ ngoài repository.

Các điểm này là P1 về service trust, source authorization và lifecycle ownership. Do đó branch được giữ local và **không push**.

## Test evidence và giới hạn

- `git diff --check --cached` trước merge commit và `git diff --check` sau cập nhật report/candidate files: **PASS**.
- Python launcher không tìm thấy Python 3.12 runtime (`py -3.12 --version`: “No suitable Python runtime found”); không chạy backend/RAG tests trên Python 3.12.
- `npm --prefix apps/web run check` trên PR #52 merged frontend: **FAIL** tại `tsc --noEmit`, do BFF exports/adapters/UI DTOs không khớp; unit tests không được bắt đầu. Sau khi chọn lại frontend baseline `5e7ff12`, boundary/typecheck/tests **PASS, 282/282**. Đây không phải evidence cho Tutor UI #52, hiện chưa được tích hợp.
- Một thử nghiệm với WIP Tutor adapter đạt typecheck nhưng có **1 test fail / 286**: test unavailable-state cũ nhận connection error thay vì 503 contract. Adapter đó đã được bỏ khỏi isolated candidate, không sửa/đổi yếu test. Current baseline frontend check sau đó đạt 282/282.
- `npm ci` theo lockfile hoàn tất; npm báo 3 audit advisories (2 high, 1 critical). Không chạy `npm audit fix`.
- Không có targeted Core, Document, Learning, Notification, AI hoặc RAG backend test nào được chạy trên integration tree. Ruff chưa chạy vì Python runtime không có sẵn. Không dùng test claims do PR authors báo cáo làm evidence độc lập.
- PostgreSQL, migrations, worker restart/fencing, cross-service E2E, Testing server, SSH fingerprint, load/backup/restore chưa xác minh. Không có database operation, Production access, deployment, PR hoặc merge vào main.

## Readiness

- **Phase 4:** BLOCKED, chưa đạt system exit criteria.
- **Phase 5:** chỉ được dùng để chuẩn bị runtime acceptance khi các Phase 4 blockers còn mở; không có acceptance nào được đánh dấu PASS.
- **Push:** bị giữ lại cho tới khi Service JWT/CORE-10/CORE-04, Document source/ingestion và Learning D6/job contracts được căn chỉnh, BFF boundary được kiểm tra, rồi targeted tests chạy thành công trên môi trường có dependencies.

`docs/architect/system-integration/08_MASTER_IMPLEMENTATION_PLAN.md` đã được cập nhật để phản ánh checkpoint này. Báo cáo Phase 4 trước đó là historical evidence; trạng thái consolidation hiện hành được ghi trong tài liệu này.

**Working tree sau merge:** HEAD nêu trên là ba merge commits; có local, chưa commit changes để chọn lại frontend baseline và candidate WIP cho Document/Learning, cùng báo cáo/contract docs. Không push các changes này. Cần review diff và chạy backend/Ruff trên Python 3.12 trước khi quyết định commit.
