<div align="center">

# Lumi — Trợ Lý Học Tập AI Gắn Với Lớp Học Chính Khóa

**Nền tảng học tập thông minh ứng dụng RAG & Gia sư Socratic dành cho học sinh THCS và THPT (khối 6–12)**

[![Production](https://img.shields.io/badge/Production-lumiforbrightfuture.io.vn-0f766e?style=flat-square)](https://lumiforbrightfuture.io.vn)
[![Landing](https://img.shields.io/badge/Gi%E1%BB%9Bi%20thi%E1%BB%87u-%2Fgioi--thieu-14b8a6?style=flat-square)](https://lumiforbrightfuture.io.vn/gioi-thieu)
[![Next.js](https://img.shields.io/badge/Web%2FBFF-Next.js%20%2B%20TypeScript-111827?style=flat-square)](apps/web)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20Microservices-009688?style=flat-square)](services)
[![PostgreSQL](https://img.shields.io/badge/Database-PostgreSQL%2016-336791?style=flat-square)](docs/architect/microservices-v1/ARCHITECTURE.md)

*Dự án môn Công nghệ Phần mềm — Nhóm SE2026-T09 (Monorepo, 5 Microservices + Next.js Web/BFF)*

</div>

---

## Tổng quan sản phẩm

**Lumi** là nền tảng trợ lý học tập và quản lý lớp học chính khóa dành cho trường THCS/THPT (khối 6–12). Thay vì trả lời chung chung từ kiến thức Internet hoặc giải hộ bài tập, Lumi hoạt động theo 4 nguyên tắc cốt lõi:

1. **Bám sát tài liệu của chính giáo viên (Grounded RAG):** Mọi câu trả lời đều truy xuất từ tài liệu đã được chia sẻ trong lớp, kèm trích dẫn căn cứ rõ ràng và tự động ẩn nội dung nếu giáo viên thu hồi quyền truy cập tài liệu.
2. **Gia sư Socratic từng bước:** Ở chế độ *Gợi ý từng bước*, Lumi dẫn dắt học sinh tự tư duy qua từng bước nhỏ và khóa tiết lộ đáp án cho đến khi học sinh có đủ lượt thử hợp lệ.
3. **Đọc hiểu đề thi Toán & tài liệu học thuật:** Hỗ trợ giữ nguyên định dạng PDF gốc để xem trực tiếp, đồng thời kết hợp Vision OCR + KaTeX để nhận diện chính xác công thức MathType, ký hiệu toán học và hình vẽ hình học.
4. **An toàn thi cử & Riêng tư mặc định:** Tự động khóa Trợ lý AI khi học sinh đang làm bài kiểm tra chính thức; lịch sử hội thoại, ghi chú cá nhân và đánh dấu trang là dữ liệu riêng tư của từng học sinh (kiểm tra quyền fail-closed ở Backend).

---

## Tính năng theo 3 vai trò

| Vai trò | Chức năng chính |
|---|---|
| **Học sinh (`STUDENT`)** | • **Hỏi Lumi (AI Tutor):** Chế độ *Gợi ý từng bước* & *Hỏi đáp nhanh*, trích dẫn nguồn theo từng tài liệu, đổi tên nhanh & xóa lịch sử hội thoại.<br>• **Tài liệu lớp:** Xem PDF giữ nguyên định dạng gốc, tải tài liệu, lưu **Ghi chú cá nhân** và **Đánh dấu trang (Bookmarks)**.<br>• **Học tập & Đánh giá:** Làm bài luyện tập, nộp bài tập, làm bài kiểm tra chính thức (khóa Tutor tự động), theo dõi tiến độ & gợi ý học tập cá nhân.<br>• **Tương tác lớp:** Bảng tin, Lịch lớp học, Trung tâm thông báo. |
| **Giáo viên (`LECTURER`)** | • **Quản lý lớp & Thư viện tài liệu:** Upload tài liệu (`.docx`, `.pdf`, `.pptx`, `.txt`, `.md`), quản lý phiên bản, chia sẻ / thu hồi quyền theo lớp.<br>• **Exam Studio:** Tạo đề kiểm tra & ngân hàng câu hỏi dựa trên nguồn tài liệu của lớp theo ma trận độ khó.<br>• **Chấm bài & Thống kê:** Hàng đợi chấm bài, phúc khảo / điều chỉnh điểm có kiểm soát, thống kê kết quả lớp.<br>• **Cấu hình Gia sư AI:** Tùy chỉnh chính sách gợi ý, số lượt thử trước khi mở lời giải và giới hạn kiến thức cho từng lớp. |
| **Quản trị viên (`ADMIN`)** | • **Quản lý tài khoản:** Tạo tài khoản, cấp mã kích hoạt học sinh một lần, khóa/mở khóa, nhập danh sách học sinh hàng loạt qua CSV/Excel.<br>• **Danh mục & Ghi danh:** Quản lý năm học, học kỳ, môn học, lớp hành chính, lớp môn học, phân công giáo viên và đồng bộ ghi danh `AUTO` / `MANUAL`.<br>• **Quản trị & Kiểm toán:** Nhật ký kiểm toán (`Audit Events`), xử lý yêu cầu dữ liệu cá nhân, thống kê toàn trường. |

---

## Kiến trúc hệ thống

Lumi được tổ chức theo mô hình **một GitHub Monorepo gồm 5 Microservices độc lập** (mỗi service sở hữu schema PostgreSQL, API và worker riêng) kết hợp **Gateway** và **Next.js Web/BFF**:

```mermaid
flowchart LR
  User["Trình duyệt (Học sinh / Giáo viên / Admin)"] --> Web["Next.js Web & BFF (Vercel)"]
  Web --> GW["API Gateway (Cloud Run)"]
  GW --> Core["Core Service\nIdentity · Classroom · Feed · Calendar"]
  GW --> Doc["Document Service\nStorage · PDF Preview · Notes · Bookmarks"]
  GW --> Learn["Learning Service\nAssignments · Assessments · Practice · Analytics"]
  GW --> AI["AI / RAG Service\nTutor · Exam Studio · Vision OCR · Hybrid Retrieval"]
  GW --> Notif["Notification Service\nEvent Inbox · Fan-out"]

  Core --> PG[("PostgreSQL 16\n(Tách schema theo service)")]
  Doc --> PG
  Learn --> PG
  AI --> PG
  Notif --> PG

  Doc --> GCS[("Google Cloud Storage\nTài liệu & RAG Indexes")]
  AI --> GCS
  Doc --> Tasks["Cloud Tasks\nEvent-driven Workers"]
  AI --> Tasks
```

### Phân định sở hữu module (Ownership Boundaries)

| Thành phần | Đường dẫn | Trách nhiệm |
|---|---|---|
| **Web & BFF** | [`apps/web`](apps/web) | Giao diện Next.js (App Router, TypeScript), BFF proxy kiểm soát origin/allowlist, KaTeX, đồng bộ trạng thái real-time. |
| **Core Service** | [`services/core`](services/core) | Xác thực JWT, RBAC & kiểm tra quyền theo lớp/tài nguyên, quản lý trường/lớp/sĩ số, bảng tin, lịch, thông báo in-app, audit log. |
| **Document Service** | [`services/document`](services/document) | Quản lý thư viện tài liệu, quét mã độc ClamAV, chuyển đổi PDF giữ nguyên định dạng (LibreOffice), chia sẻ/thu hồi quyền, ghi chú cá nhân & bookmark. |
| **Learning Service** | [`services/learning`](services/learning) | Bài tập, bài kiểm tra chính thức (kèm cơ chế khóa Tutor), bài luyện tập, chấm điểm, ngân hàng câu hỏi và phân tích tiến độ học tập. |
| **AI & RAG Service** | [`services/ai`](services/ai), [`services/rag`](services/rag) | Pipeline xử lý tài liệu (Vision OCR + chunking + hybrid retrieval BM25/Dense + reranker), Gia sư Socratic, Exam Studio. |
| **Notification Service** | [`services/notification`](services/notification) | Nhận sự kiện bất đồng bộ qua inbox, chống trùng lặp và điều phối gửi thông báo. |
| **Gateway & Shared** | [`gateway`](gateway), [`packages`](packages) | Định tuyến tập trung và thư viện xác thực nội bộ giữa các service (`service-auth`). |

---

## Công nghệ & Triển khai Production

- **Frontend:** Next.js, React, TypeScript, font `Be Vietnam Pro` (`next/font`), KaTeX, triển khai trên **Vercel** (`https://lumiforbrightfuture.io.vn`).
- **Backend Services:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2, đóng gói Docker triển khai trên **Google Cloud Run** (`asia-southeast1`).
- **AI / RAG / OCR:** Truy xuất kết hợp BM25 + Embedding + Reranker; Vision OCR đọc công thức toán & hình vẽ qua OpenRouter; tự động chuyển đổi Office sang PDF bằng LibreOffice.
- **Lưu trữ & Vận hành tiết kiệm chi phí:** **Neon PostgreSQL**, **Google Cloud Storage**, **Cloud Tasks** (xử lý tài liệu bất đồng bộ theo sự kiện), cấu hình auto-freeze về `minScale = 0` khi không có người dùng.

---

## Cấu trúc thư mục Monorepo

```text
SE2026_T09_RAG_course_assistant/
├── apps/
│   └── web/                  # Next.js Web UI & BFF API routes
├── services/
│   ├── core/                 # Identity, Classroom, Feed, Calendar, Admin
│   ├── document/             # Document Library, PDF Preview, Notes, Bookmarks
│   ├── learning/             # Assignments, Assessments, Practice, Analytics
│   ├── ai/                   # AI Tutor API, Exam Studio API, Ingestion Worker
│   ├── rag/                  # IDP/OCR, Indexing, Hybrid Retrieval, Socratic QA
│   └── notification/         # Event Inbox & Notification Worker
├── gateway/                  # API Gateway configuration
├── packages/                 # Shared internal libraries (service-auth, ...)
├── docs/                     # Business Rules, ADR, Architecture, DeepDoc
├── tasks/                    # Handover & task tracking
├── compose.yaml              # Docker Compose stack mặc định (Core + PG + Web)
└── compose.full.yaml         # Full microservices stack cho tích hợp
```

---

## Chạy và kiểm thử Local

### 1. Chạy Frontend (`apps/web`)
```bash
cd apps/web
npm ci
npm run check      # Kiểm tra boundaries + TypeScript (tsc --noEmit) + toàn bộ unit tests
npm run dev        # Khởi chạy local tại http://localhost:3000
```

### 2. Chạy Backend với Docker Compose
1. Tạo file `.env` cục bộ từ `.env.example` và điền các biến môi trường cần thiết *(không commit credentials hoặc secret thật vào Git)*.
2. Khởi chạy stack cơ bản (PostgreSQL + Core + Web):
```bash
docker compose up --build
```
3. Hoặc khởi chạy đầy đủ các microservices (`compose.full.yaml`):
```bash
docker compose -f compose.full.yaml up --build
```

---

## Tài liệu kỹ thuật & Quy chuẩn

| Tài liệu | Nội dung |
|---|---|
| [Business Rules](docs/architect/BUSINESS_RULES.md) | **Nguồn chuẩn nghiệp vụ** — quyền hạn, vòng đời lớp học, thi cử và bảo vệ dữ liệu |
| [ADR-001](docs/architect/microservices-v1/ADR-001.md) & [Architecture](docs/architect/microservices-v1/ARCHITECTURE.md) | Quyết định kiến trúc Microservices trong Monorepo và phân tách database |
| [Core Design](docs/architect/microservices-v1/core/DESIGN.md) & [Core API Contract](docs/architect/microservices-v1/core/API_CONTRACT.md) | Thiết kế chi tiết và hợp đồng API của Core Service |
| [Hồ sơ thiết kế Lumi (2.1)](docs/architect/lumi-design/00_INDEX.md) | Tổng hợp yêu cầu, kiến trúc phân tầng, triển khai và kiểm thử |
| [DeepDoc & RAG Pipeline](docs/deepdoc/README.md) | Kiến trúc trích xuất tài liệu, OCR và đánh giá truy xuất |
| [UI/UX Refinement](apps/web/docs/UI_UX_REFINEMENT.md) | Chuẩn giao diện và trải nghiệm người dùng trên `apps/web` |
| [Contributing Guide](docs/CONTRIBUTING.md) | Quy ước nhánh, commit, kiểm thử và review PR |
