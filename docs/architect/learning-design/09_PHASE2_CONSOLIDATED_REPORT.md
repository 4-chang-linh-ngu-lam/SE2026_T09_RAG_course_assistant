# Lumi Learning MVP — Báo cáo Phase 2

**Ngày:** 29/11/2026  
**Branch:** `codex/rag-technical-discovery`  
**Baseline của lượt này:** `7d10034`  
**Phạm vi:** tổng hợp trạng thái code hiện có và bằng chứng kiểm thử mục tiêu; không thay thế runtime acceptance.

## Tóm tắt trạng thái

Learning đã có local implementation cho Question Bank, snapshot Assessment, Assignment, Attempt, chấm điểm/công bố, Practice, D6, job AI dạng Testing mock và Notification outbox. Ba regression trong lượt này sửa D6 policy, xử lý AI HTTP 409 không xác định được remote execution và giới hạn exponential backoff.

**Không có L-AC01–L-AC32 nào được đánh dấu PASS trong báo cáo này.** Các test mới xác minh hẹp ba regression; chúng không chứng nhận end-to-end, PostgreSQL concurrency, real AI hay runtime readiness.

## Bằng chứng regression của lượt này

| Vấn đề | Thay đổi | Bằng chứng mục tiêu |
|---|---|---|
| D6 | Policy endpoint kiểm tra attempt trực tiếp trong Learning DB. BLOCK yêu cầu Assessment chính thức đã công bố, version đã công bố, attempt `IN_PROGRESS`, đã bắt đầu và chưa hết `expires_at`; đồng thời xét `opens_at`/`due_at` theo UTC server clock. Assignment đã đóng không bỏ chặn attempt đang chạy. `ASSIGNMENT_SUBMIT` chỉ là class-side gate riêng trước ALLOW, không thay quyết định D6. | `services/learning/tests/test_d6_policy.py`: active attempt bị BLOCK ngay cả khi Core không thể kiểm tra; attempt hết hạn và trạng thái/type/cửa sổ thời gian không khớp không BLOCK; class-side deny vẫn fail-closed. |
| Document HTTP 409 | Worker defer sang trạng thái cần reconciliation, không gọi `fail_confirmed`, giữ stable idempotency key và ngăn worker tự claim lại job chờ xử lý thủ công. | `test_ai_idempotency_conflict_requires_reconciliation_and_keeps_execution_identity` kiểm tra không FAILED, identity không đổi và lần chạy tiếp không claim execution mới. |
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

- Targeted pytest: **23 passed** — Learning D6/API security và Document ingestion worker.
- Ruff check trên các file Learning/Document liên quan: **passed**.
- `git diff --check`: **passed**.
- Python 3.12 và PostgreSQL runtime/integration: **chưa chạy**.

## Tài liệu nguồn đã tổng hợp

- Learning design: `00_DESIGN_STATUS.md` đến `08_IMPLEMENTATION_ROADMAP.md`.
- Core authorization: [CORE-04 report](../core-design/10_CORE04_IMPLEMENTATION_REPORT.md) — report này phản ánh giai đoạn lịch sử của CORE-04; action approval hiện có được xác định từ code Core hiện hành, còn server gate vẫn chưa nghiệm thu.
- Shared Service JWT: [SYS-02 report](../system-integration/11_SYS02_IMPLEMENTATION_REPORT.md) — local scope, server gate chưa nghiệm thu.
- Document: [Document MVP report](../document-design/16_DOCUMENT_MVP_IMPLEMENTATION_REPORT.md) — scanner/server/real AI giới hạn theo report nguồn; regression 409/backoff được cập nhật trong lượt này.

Bundle review tương ứng: `LEARNING-MVP-review-bundle.zip`. Bundle chứa report này, Learning design/source/tests và các report nguồn được liệt kê; không chứa `docs/problem/` hoặc archive `stitch-rag-consistency.zip`.
