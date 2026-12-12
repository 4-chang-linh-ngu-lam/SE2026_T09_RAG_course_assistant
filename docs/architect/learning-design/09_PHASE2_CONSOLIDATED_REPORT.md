# Lumi Learning MVP — Báo cáo Phase 2

**Ngày:** 29/11/2026  
**Branch:** `codex/rag-technical-discovery`  
**Baseline Learning:** `7d10034`  
**Baseline DOC-RV-409 remediation:** `c2db3f1`  
**Phạm vi:** tổng hợp trạng thái code và bằng chứng regression; không thay thế runtime acceptance.

## Tóm tắt trạng thái

Learning đã có local implementation cho Question Bank, snapshot Assessment, Assignment, Attempt, chấm điểm/công bố, Practice, D6, job AI dạng Testing mock và Notification outbox. Ba regression trong lượt này sửa D6 policy, xử lý AI HTTP 409 không xác định được remote execution và giới hạn exponential backoff.

**Không có L-AC01–L-AC32 nào được đánh dấu PASS trong báo cáo này.** Các test mới xác minh hẹp ba regression; chúng không chứng nhận end-to-end, PostgreSQL concurrency, real AI hay runtime readiness.

## Bằng chứng regression của lượt này

| Vấn đề | Thay đổi | Bằng chứng mục tiêu |
|---|---|---|
| D6 | Policy endpoint kiểm tra attempt trực tiếp trong Learning DB. BLOCK yêu cầu Assessment chính thức đã công bố, version đã công bố, attempt `IN_PROGRESS`, đã bắt đầu và chưa hết `expires_at`; đồng thời xét `opens_at`/`due_at` theo UTC server clock. Assignment đã đóng không bỏ chặn attempt đang chạy. `ASSIGNMENT_SUBMIT` chỉ là class-side gate riêng trước ALLOW, không thay quyết định D6. | `services/learning/tests/test_d6_policy.py`: active attempt bị BLOCK ngay cả khi Core không thể kiểm tra; attempt hết hạn và trạng thái/type/cửa sổ thời gian không khớp không BLOCK; class-side deny vẫn fail-closed. |
| Document HTTP 409 | Worker dùng durable reconciliation hold trong `error_code`, giữ nguyên status `PROCESSING`, execution identity và `next_action_at`; không gọi `fail_confirmed`, không đổi retry key/thời gian để tạo hold. Query claim loại trừ hold bằng so sánh null-safe. | `test_ai_idempotency_conflict_enters_durable_hold_and_keeps_execution_identity` và các test store-level; xem chi tiết DOC-RV-409 bên dưới. |
| Document exponential backoff | Giới hạn exponent trước phép lũy thừa; giới hạn cấu hình backoff/poll cũng có upper bound. | `test_exponential_delay_is_bounded_for_extremely_large_attempt_numbers` chạy với attempt number rất lớn và xác nhận delay nằm trong cap. |

## Trạng thái năng lực MVP

| Năng lực | Trạng thái | Giới hạn/bằng chứng |
|---|---|---|
| Core user introspection và Core authorization | PARTIAL | Có client và gọi từ API; test lượt này chỉ xác minh authentication fail-closed, chưa chạy integration với Core. |
| Question Bank, Assessment, Assignment | PARTIAL | Local API/model đã có; chưa có nghiệm thu PostgreSQL, concurrency và toàn bộ rule/policy. |
| Attempt, autosave, submission, grading và publication | PARTIAL | Local lifecycle có server-side time/revision/snapshot; chưa có E2E hoặc PostgreSQL integration. |
| Practice | PARTIAL | Local session/feedback có; chưa nghiệm thu end-to-end. |
| D6 policy | PARTIAL | Regression database/time có trong test suite; chưa có AI caller integration chứng minh policy được gọi trước xử lý và trước trả response. |
| AI question generation/grading | PARTIAL / BLOCKED | Chỉ Testing mock; AI HTTP transport và Document source validation chuyển Phase 4. Mock không chứng nhận real AI. |
| Notification outbox | PARTIAL / BLOCKED | Event persistence/retry primitives có; notification delivery chưa nối và chuyển Phase 3. |
| Analytics | PARTIAL | Aggregate hiện có; analytics mở rộng theo roster/topic/evidence chuyển Phase 4. |
| PostgreSQL integration | BLOCKED — runtime acceptance gate | Chưa chạy trên Testing PostgreSQL trong lượt này. Không có xác nhận từ Production. |
| Python 3.12 verification | BLOCKED — runtime acceptance gate | Máy chỉ có Python 3.11.9; targeted tests chạy với dependencies tạm trên 3.11, không xem là xác minh 3.12. |

Các trạng thái này không thay thế quyết định về workload, retention, policy còn mở hoặc review của Technical Lead. Không suy rộng test đơn vị thành acceptance PASS.

## Kiểm tra đã chạy

- Lượt trước: targeted pytest 23 passed cho Learning D6/API security và Document worker trước remediation DOC-RV-409.
- Lượt DOC-RV-409: targeted Document tests **19 passed**; Ruff **passed**; `git diff --check` **passed**. Không chạy Learning suite.
- PostgreSQL integration: **chưa chạy** vì `DOCUMENT_TEST_DATABASE_URL` không được cấu hình; unit/store-mock evidence không chứng minh PostgreSQL persistence.
- Python 3.12 verification: **chưa chạy**; targeted tests dùng Python 3.11.9.

## DOC-RV-409 — Closeout

- **Finding:** HTTP 409 khi gửi lại cùng idempotency key bị xử lý qua retry/defer với `next_action_at` hữu hạn. Lịch retry biểu diễn trạng thái chờ tạm thời, không phải hold bền vững; do đó không đủ bảo đảm không tái claim sau khi hết delay hoặc qua worker restart.
- **Root cause:** reconciliation hold không có thao tác lưu trạng thái chuyên biệt; worker dùng chung đường `defer` và timer với lỗi dependency có thể retry.
- **Implementation:** thêm `hold_for_reconciliation` cho `SqlAlchemyIngestionStore`. Thao tác giữ nguyên `idempotency_key`, `ai_job_id` nếu có, status `PROCESSING` và `next_action_at`; ghi marker `AI_IDEMPOTENCY_CONFLICT_REVIEW`, cập nhật timestamp và xóa lease đang giữ. Không gọi `fail_confirmed`, không tạo execution mới, không đặt timer rất lớn. Claim query dùng `error_code IS DISTINCT FROM marker`, nên job hold bị loại trừ bất kể `next_action_at` hay lease.
- **Release semantics:** repository hiện chưa có API reconciliation đã xác minh. Hold không tự hết hạn/không tự release; log nêu operator intervention required. Chỉ một quy trình reconciliation xác minh được remote execution state mới được phép sửa marker/tiếp tục. Không có fake success hoặc cơ chế release tự động.
- **Regression evidence:** `test_ai_idempotency_conflict_enters_durable_hold_and_keeps_execution_identity`, `test_sqlalchemy_claim_query_excludes_persisted_reconciliation_marker`, `test_sqlalchemy_hold_commits_marker_and_preserves_job_identities`, `test_reconciliation_hold_preserves_known_remote_identity` và `test_normal_dependency_failure_remains_claimable_after_its_retry_time` xác minh hold sau 409, không claim tức thời/sau `worker_backoff_max_seconds`, worker instance mới không gửi lại submission, key/remote ID không đổi, query null-safe loại trừ marker và retry bình thường vẫn tiếp tục. Đây là unit/store-mock evidence, **không phải PostgreSQL persistence/integration evidence**.
- **Schema:** không cần migration; tái sử dụng cột `error_code` và public status lifecycle hiện có. PostgreSQL integration gate vẫn mở.

## Tài liệu nguồn đã tổng hợp

- Learning design: `00_DESIGN_STATUS.md` đến `08_IMPLEMENTATION_ROADMAP.md`.
- Core authorization: [CORE-04 report](../core-design/10_CORE04_IMPLEMENTATION_REPORT.md) — report này phản ánh giai đoạn lịch sử của CORE-04; action approval hiện có được xác định từ code Core hiện hành, còn server gate vẫn chưa nghiệm thu.
- Shared Service JWT: [SYS-02 report](../system-integration/11_SYS02_IMPLEMENTATION_REPORT.md) — local scope, server gate chưa nghiệm thu.
- Document: [Document MVP report](../document-design/16_DOCUMENT_MVP_IMPLEMENTATION_REPORT.md) — scanner/server/real AI giới hạn theo report nguồn; regression 409/backoff được cập nhật trong lượt này.

Bundle review tương ứng: `LEARNING-MVP-review-bundle.zip`. Bundle chứa report này, Learning design/source/tests và các report nguồn được liệt kê; không chứa `docs/problem/` hoặc archive `stitch-rag-consistency.zip`.
