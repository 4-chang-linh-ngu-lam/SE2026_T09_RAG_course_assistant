# RAG Course Assistant — SE2026-T09

Dự án trợ giảng học tập sử dụng **Microservices trong một GitHub Monorepo**, nhóm 4 thành viên.

**Services:** Core, Document, Learning, Notification, AI/RAG và Learner Intelligence. Core sở hữu Identity/classroom; Document, Learning, Notification và AI/RAG có database/schema, API và worker riêng theo ownership contract.

**Stack:** Next.js (Web/BFF), FastAPI services, PostgreSQL 16 và Docker Compose. Root Compose có Core/PostgreSQL/Web mặc định; service profiles bật Document, Learning, Notification, AI và Gateway. Các mô hình AI/provider, key provisioning và runtime acceptance vẫn cần cấu hình Testing riêng; không dùng mẫu `.env.example` như credentials triển khai.

## Đọc tài liệu

- [DeepDoc và RAG tài liệu](docs/deepdoc/README.md) mô tả pipeline, cách chạy kiểm thử, kết quả đã kiểm chứng và các phụ thuộc model local.
- [Cải thiện UI/UX](apps/web/docs/UI_UX_REFINEMENT.md) và [sửa lỗi trải nghiệm live](apps/web/docs/UX_LIVE_FIXES.md) ghi phạm vi giao diện, dữ liệu Classroom và kiểm thử. Các mục chờ tích hợp được ẩn khỏi điều hướng live.

**Bộ hồ sơ yêu cầu và thiết kế hệ thống Lumi (2.1, dự thảo):** [Mục lục hồ sơ](docs/architect/lumi-design/00_INDEX.md) — yêu cầu nghiệp vụ, đặc tả, kiến trúc phân tầng, triển khai, kiểm thử và các quyết định còn mở. Business Rules và hợp đồng Core hiện hành vẫn là nguồn chuẩn.

**Bàn giao backend TV4 (2026-10-19):** [task 001–015, phần đã làm, kiểm thử và toàn bộ vấn đề còn mở](tasks/TV4_BACKEND_HANDOVER.md).

1. [Business Rules](docs/architect/BUSINESS_RULES.md) — nguồn nghiệp vụ.
2. [ADR](docs/architect/microservices-v1/ADR-001.md), [Architecture](docs/architect/microservices-v1/ARCHITECTURE.md) — kiến trúc.
3. [Core Design](docs/architect/microservices-v1/core/DESIGN.md), [Core API](docs/architect/microservices-v1/core/API_CONTRACT.md), [Folder Structure](docs/architect/microservices-v1/core/FOLDER_STRUCTURE.md) — triển khai Core.
4. [Danh mục task](tasks/README.md) — hiện trạng, việc cần sửa và phụ thuộc của TASK-001–020 (rà soát 2026-10-16).
5. [Roadmap](docs/architect/microservices-v1/IMPLEMENTATION_ROADMAP.md), [Quality Attributes](docs/architect/microservices-v1/QUALITY_ATTRIBUTES.md), [Contributing](docs/CONTRIBUTING.md).

**Trạng thái (2026-10-31):** Core và Web MVP được hợp nhất vào `main` qua PR #38. CI của commit merge đã đạt Core PostgreSQL tests, Web build và Compose smoke. Core email link template sau đó được deploy lên Cloud Run Production mock từ commit `a01985e`; nội dung email thật chưa được kiểm tra bằng một lần gửi mới. Đây chưa phải nghiệm thu full mixed-service TP-01: Document, AI, Learning và Learner Intelligence chưa có live backend; data request DELETE/retention còn deferred. Xem [Hồ sơ thiết kế Lumi](docs/architect/lumi-design/00_INDEX.md) và [Core README](services/core/README.md) để biết trạng thái, bằng chứng và giới hạn.

## Phạm vi sản phẩm Lumi
Lumi phục vụ **học sinh THCS và THPT (khối 6–12)** trong **lớp học chính khóa**. Tiểu học, đại học và lớp học thêm không thuộc phạm vi MVP. Giao diện hướng đến học sinh phổ thông, giữ phong cách sáng, gọn, không game hóa hoặc trang trí quá mức.

**Stakeholder/role không mở rộng:** Admin, Lecturer (hiển thị là **Giáo viên**) và Student (hiển thị là **Học sinh**); nhà trường nhận báo cáo thông qua Admin, không có tài khoản riêng. Các enum `LECTURER`/`STUDENT` hiện hành tiếp tục được giữ để tương thích với code và API. Không mặc định có vai trò Phụ huynh hay Admin theo trường.

**Nguồn quyết định:** 20 quyết định đã được hợp nhất vào `docs/architect/BUSINESS_RULES.md`; API/schema mới phải được phân biệt rõ với Identity legacy đã triển khai. Không suy ra tính năng đã hoàn thành chỉ từ tài liệu.


## Phạm vi nghiệp vụ Lumi (baseline 2026-10-14)
MVP dành cho lớp chính khóa THCS/THPT khối 6–12 tại một trường, chuẩn bị school_id cho mở rộng; giữ 5 service và ba role ADMIN/LECTURER/STUDENT. Admin tạo lớp môn học liên kết lớp hành chính, phân công giáo viên và quản lý ghi danh AUTO/MANUAL; không có join code hoặc tự đăng ký Student trong MVP. Student nhận username và mã kích hoạt một lần từ Admin. Dữ liệu học tập cá nhân và chat lịch sử được bảo vệ khi chuyển lớp; nguồn tài liệu vẫn kiểm tra quyền hiện hành. Quản trị MVP có nhập CSV/Excel, yêu cầu dữ liệu xử lý có kiểm soát. **Đây là baseline mục tiêu, không phải tuyên bố mọi chức năng đã triển khai.** Xem `docs/architect/BUSINESS_RULES.md`.
