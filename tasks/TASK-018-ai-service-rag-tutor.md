# TASK-018: AI Service & Grounded RAG Tutor (G3)

- **Mã Task:** `TASK-018`
- **Giai đoạn:** `G3 — Document + AI`
- **Owner chính:** Phụ trách Service AI
- **Trạng thái:** `IMPLEMENTED — CODE & WIRE VERIFIED (QAS-06 GGUF EVAL & OUTBOX CONSUMER OPEN)`
- **Business Rules liên quan:** `C1`, `C2`, `C3`, `C4`, `C5`, `C6`, `D6`, `E5`, `F3`, `H4`, `H5`, `QAS-06`
- **Tài liệu thiết kế & hợp đồng (`2026-11-22`):** [ai/DESIGN.md](../docs/architect/microservices-v1/ai/DESIGN.md), [ai/API_CONTRACT.md](../docs/architect/microservices-v1/ai/API_CONTRACT.md), [ai/FOLDER_STRUCTURE.md](../docs/architect/microservices-v1/ai/FOLDER_STRUCTURE.md), [services/ai/API_CONTRACT.md](../services/ai/API_CONTRACT.md)
- **Tài liệu căn cứ:** [BUSINESS_RULES.md](../docs/architect/BUSINESS_RULES.md#c-ai-tutor), [QUALITY_ATTRIBUTES.md](../docs/architect/microservices-v1/QUALITY_ATTRIBUTES.md#qas-06--chất-lượng-rag-rag-quality), [ARCHITECTURE.md](../docs/architect/microservices-v1/ARCHITECTURE.md)

## Rà soát đồng bộ — 2026-11-22

**Hiện trạng:** Đã có AI Service (`services/ai/`) kết nối Core, Document, Learning và Web (chi tiết ở Mục 4); bộ tài liệu kiến trúc [docs/architect/microservices-v1/ai/](../docs/architect/microservices-v1/ai/DESIGN.md) đã được đồng bộ đầy đủ với codebase và `services/document/` (`ADR-002`, [Document API Contract](../docs/architect/microservices-v1/document/API_CONTRACT.md), [TASK-017F](TASK-017F-doc-ai-event-and-report-sync.md)). `HttpDocumentClient` trong `services/ai` đã hỗ trợ chuẩn `ActiveGrantsResponse` (`items` với `serving_version_id` và `school_id`) lẫn `GrantSnapshot` legacy, fail closed `503` khi lệch lớp/trường hoặc trùng nguồn. Web `s.tutor` (`apps/web/src/lib/data/live-ai.ts`) đã nối trích dẫn tới `s.reader?page=...` và đọc `classHasSources` / `quickNotes` thật từ Document với cô lập lỗi `503` / giữ nguyên `401`.

**Cần sửa/bổ sung theo ADR-002:**
- **Ranh giới IDP vs Lập chỉ mục:** Document Service kết thúc ở `SUCCESS` (Canonical artifact đã lưu bền vững và phát outbox event `document.version.published`). AI Service tiêu thụ bất đồng bộ `document.version.published`, gọi `GET /internal/v1/documents/{document_id}/versions/{version_id}/canonical` (`X-Service-Key`) để tự chunking, nhúng vector và lập chỉ mục BM25. **Chỉ phục vụ truy hồi phiên bản mới khi bundle chỉ mục hoàn chỉnh (`complete: true`, đúng `QAS-10 / FT-05`).**
- **Canonical schema thực tế:** `services/rag/idp/canonical.py` hiện xuất `idp-canonical-1`, trong khi `services/rag/retrieval/canonical_harness.py` hỗ trợ cả `idp-canonical-1` và `idp-canonical-2`. AI Service đọc trường `canonical_schema_version` trong sự kiện/API của Document.
- **Xác thực người dùng & quyền kép (`B7`, `QAS-04`):** AI Service có thể xác thực Bearer JWT qua Core `POST /internal/v1/auth/introspect` (`TASK-017A`, tránh chia sẻ `SECRET_KEY`), gọi Core `GET /internal/v1/classes/{class_id}/access?action=use_ai_tutor` (hoặc quyền đọc lịch sử riêng) và gọi Document `GET /internal/v1/classes/{class_id}/documents/active-grants` để lọc đúng `(document_id, serving_version_id)` đang có grant hiện hành.
- **Thu hồi tức thì (`B6`, `B7`):** Lắng nghe `document.grant.changed` và `document.deleted`, đồng thời kiểm tra lại `active-grants` ở thời điểm truy hồi và trước khi trả trích dẫn; fail closed khi Core hoặc Document không khả dụng.
- Tách quyền hỏi mới (lớp hiện hành + grant + assessment policy) và đọc lịch sử chat owner được phép sau transfer/archive. Không dùng membership ACTIVE làm điều kiện duy nhất cho mọi lần đọc.
- Chat riêng tư mặc định; chia sẻ một hội thoại cụ thể chỉ khi người dùng chủ động và theo contract được duyệt. Không thêm Admin read-all hoặc gửi nguyên văn chat qua audit/notification/analytics.
- Khi source bị thu hồi, giữ lịch sử hợp lệ nhưng che quote/nguồn không còn quyền; không truy hồi mới từ index stale. Phân biệt kiến thức chung, citation đáng tin và thiếu căn cứ.
- Triển khai đủ hỏi đáp nhanh/hướng dẫn từng bước phù hợp khối 6–12; hướng dẫn giáo viên không vượt policy hệ thống.
- TASK-019 sở hữu trạng thái Assessment; chốt hợp đồng chặn AI Tutor tích hợp khi làm bài chính thức trước tích hợp G4. Khi chưa có Learning, ghi pending cho E2E D6, không suy ra từ flag browser hoặc tuyên bố ngăn AI ngoài hệ thống.

**Phụ thuộc và nghiệm thu bổ sung:**
- [ ] Core G2 + Document contracts được review, quyền lịch sử/owner/source revoke/LOCKED/cross-school được kiểm thử.
- [ ] QAS-06 đo ít nhất 100 câu hỏi theo phương pháp đã duyệt; báo cấu hình/model và số liệu thật, không khẳng định KPI từ unit tests.
- [ ] Test hai chế độ, archive/transfer, grant revoke giữa pipeline, private-chat/share, fail-closed và QAS-01/02 cô lập lỗi.

---

## 1. Mục tiêu
Thiết kế và triển khai AI Service (`services/ai/`) độc lập trong monorepo, quản lý hội thoại AI Tutor, xây dựng pipeline Grounded RAG với cơ chế trích dẫn tài liệu tin cậy, kiểm tra quyền truy cập nguồn kép (Core + Document), và tuân thủ các quy tắc bảo mật riêng tư.

---

## 2. Bản nháp kỹ thuật — cần thiết kế và review trước triển khai

### 2.1. Mô hình dữ liệu tham khảo — chưa chốt schema vật lý
- `AIConversation`:
  - `id: UUID`, `user_id: UUID`, `class_id: UUID` (Hội thoại luôn gắn với 1 lớp cụ thể, Rule C5)
  - `mode: Enum` (`QUICK_QA`, `STEP_BY_STEP`, Rule C4)
  - `created_at`, `updated_at: datetime`
- `AIMessage`:
  - `id: UUID`, `conversation_id: UUID`, `role: Enum` (`USER`, `ASSISTANT`)
  - `content: str`, `citations_json: Optional[list]` (Chứa danh sách trích dẫn: doc_id, doc_name, page, slide)
  - `grounded: bool` (Đánh dấu câu trả lời có dựa trên tài liệu lớp hay kiến thức ngoài)
  - `created_at: datetime`
- `VectorIndexMetadata`: Lưu metadata mapping chunk vector với `document_version_id` và `class_id`.

### 2.2. Các quy tắc nghiệp vụ bắt buộc
- **Grounded RAG (Rule C1, C2, C3):**
  - RAG ưu tiên căn cứ từ tài liệu của lớp. Nếu dùng thêm kiến thức chung phải phân biệt rõ ràng.
  - Bắt buộc trích dẫn tên tài liệu và vị trí trang/slide/mục cụ thể khi có căn cứ tin cậy.
  - Khi tài liệu không chứa câu trả lời: **Nói rõ thiếu căn cứ, tuyệt đối không bịa đặt trích dẫn**.
- **Kiểm tra quyền truy cập kép (Rule B7, C5, QAS-04):**
  - AI Service trước khi truy hồi phải:
    1. Gọi Core Service `/internal/v1/classes/{class_id}/access` để xác minh quyền hỏi AI mới theo action/lớp/trường hiện hành; đọc lịch sử dùng quyền riêng.
    2. Theo contract Document cần duyệt (route tham khảo `/internal/v1/classes/{class_id}/documents/active-grants`) để lấy danh sách các tài liệu đang được cấp quyền hợp lệ cho lớp đó.
    3. Bộ lọc vector retrieval **chỉ tìm kiếm trong phạm vi các tài liệu đang có grant hợp lệ**. Không bao giờ đưa tài liệu chưa chia sẻ hoặc đã bị thu hồi vào prompt ngữ cảnh.
- **Tắt AI khi làm bài đánh giá (Rule D6):**
  - Khi sinh viên đang trong thời gian làm Assessment chính thức của lớp, AI Tutor tích hợp phải bị vô hiệu hóa.
- **Lớp lưu trữ (Rule H5):**
  - Trong lớp `ARCHIVED`, chỉ cho phép xem lịch sử chat cũ, không cho gửi câu hỏi AI mới.
- **Bảo vệ quyền riêng tư (Rule E5, F3):**
  - Giảng viên và Admin **không mặc định có quyền đọc nội dung hội thoại chat riêng tư** của sinh viên.
  - Các log hệ thống tuyệt đối không in nội dung hội thoại nguyên văn ra logger console hay audit.

---

## 3. Tiêu chí nghiệm thu (Acceptance Criteria & QAS-06)
- [ ] Chạy bộ kiểm thử QAS-06 (tối thiểu 100 câu hỏi test):
  - Độ chính xác trích dẫn $\ge$ 90%.
  - Mức độ bám sát nguồn (groundedness) $\ge$ 90%.
  - Tỷ lệ từ chối trả lời đúng khi thiếu chứng cứ $\ge$ 90%.
  - 0% rò rỉ dữ liệu xuyên lớp (không trích dẫn tài liệu của Lớp B khi đang hỏi ở Lớp A).
- [ ] Thử nghiệm thu hồi quyền tài liệu: Thu hồi tài liệu X ở Document Service $\to$ Ngay lập tức AI Tutor không còn dùng tài liệu X để trả lời ở câu hỏi tiếp theo (Rule B7).
- [ ] Thử nghiệm trong lớp `ARCHIVED`: Gửi tin nhắn mới bị từ chối với thông báo lớp đã lưu trữ.
- [ ] Cô lập lỗi (QAS-01, QAS-02): Khi tiến trình AI bị tắt hoặc LLM API lỗi, các chức năng khác của hệ thống (xem tài liệu, nộp bài) vẫn hoạt động bình thường.

---

## 4. Cập nhật tiến độ triển khai (`2026-11-22`)
- **Đã hoàn thành mã nguồn, đồng bộ liên dịch vụ & kiểm thử:**
  - `services/ai` + `services/rag`: Tutor hai chế độ (`QUICK_QA`, `STEP_BY_STEP` gồm `ASK`/`CHECK`/`HINT`/`REVEAL`), `qa.condense` nhiều lượt kèm che trích dẫn thu hồi, `retry_of_message_id`, TutorConfig theo lớp, Quiz P1/P2 (`GET /jobs`, `POST /items/{draft_id}/regenerate`, D1 review, idempotent export sang Learning), `ai-worker` thu hồi `STREAMING`/`RUNNING` treo và retry `EXPORT_PENDING`, `grade-hint` tư vấn không chấm điểm (Rule D5), `explain-mistake`, `topic-summary` ẩn nhóm dưới 5, migration `0001_ai` & `0002_ai_quiz_slot_meta`.
  - Kết nối `services/core` (JWT + `/api/v1/users/me` + `/internal/v1/classes/{id}/access` cho `use_ai_tutor`, `read_own_history`, `read_document_source`, `participate_current_class`), `services/learning` (D6 active assessment check, idempotent quiz import, internal `explain-mistake` / `grade-hint`), và `services/document` (`HttpDocumentClient.active_grants` hỗ trợ `ActiveGrantsResponse` & `GrantSnapshot`, fail closed `503`).
  - Kết nối `apps/web` (`s.tutor`, `t.tutor`, `s.history` gồm ghi chú cá nhân, `STEP_BY_STEP` `CHECK`/`HINT`/`REVEAL`, quiz proposals/jobs/regenerate/export, trích dẫn deep-link thẳng `s.reader?page=...` khi có `document_id`, và `classHasSources` + `quickNotes` từ Document).
  - Kiểm chứng (`2026-11-22`): `services/ai` `ruff check` & `ruff format --check` sạch (**58** tệp), head `0002_ai_quiz_slot_meta`, `pytest -q` **`39 passed, 8 skipped`** (`tests/test_document_client.py` 6 ca mới; 8 ca PostgreSQL bỏ qua khi chưa đặt `AI_TEST_DATABASE_URL`); `apps/web` **`314/314` tests passed** + `NEXT_PUBLIC_DATA_MODE=live npm run build` xanh.
  - CI & Compose: `.github/workflows/ai-ci.yml`, `services/ai/compose.yaml`, `compose.full.yaml` (host `:8002` → container `:8001`).
- **Còn mở (chưa đánh dấu hoàn tất KPI):**
  - Chạy bộ kiểm thử đánh giá `QAS-06` (`>= 100` câu hỏi với model GGUF thật và tập tài liệu thật) và kích hoạt PostgreSQL suite với `AI_TEST_DATABASE_URL`.
  - Hoàn thiện consumer bất đồng bộ cho outbox `document.version.published` → `/canonical` và kiểm chứng E2E với `DOCUMENT_MODE=http` & `DOCUMENT_LOCATE_PATH` bật runtime.
