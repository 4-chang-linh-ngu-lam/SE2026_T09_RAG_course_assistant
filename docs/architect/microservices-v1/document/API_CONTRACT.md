# Document Service — Hợp đồng API v1 (API_CONTRACT)

**Trạng thái:** `IMPLEMENTED — CODE GROUNDED` · **Cập nhật:** `2026-11-29` · **Mốc code:** `3d8663e^` (`services/document/app/modules/*/router.py`, `schemas.py`).
Xem [DESIGN](DESIGN.md) cho quyền, máy trạng thái và lý do thiết kế. Xem [EVENT_CONTRACT](EVENT_CONTRACT.md) cho sự kiện.

Mọi thay đổi endpoint, schema hay quyền phải cập nhật file này và test tương ứng trong cùng PR (Quy tắc 3 AGENTS).

---

## 0. Quy ước chung

- **Base URL:** Document lắng nghe `:8001`. Web gọi qua BFF `/api/v1/*`, định tuyến theo operation (`apps/web/src/lib/api/operations.ts`, `proxy.ts`). Chỉ các operation trong allowlist và các query param đã khai báo được chuyển tiếp.
- **Xác thực người dùng:** `Authorization: Bearer <access token của Core>`. Document gọi Core introspect. Thiếu, sai hoặc không `ACTIVE` thì `401`.
- **Xác thực nội bộ:** `X-Service-Key: <INTERNAL_SERVICE_SECRET>`. Scope cố định `document:read_grants`, `document:read_canonical`.
- **Correlation:** gửi `X-Correlation-ID` (UUID) tùy chọn. Server sinh nếu thiếu và luôn trả lại trong header. Ghi vào audit.
- **Định dạng:** JSON UTF-8, thời gian ISO-8601 UTC, ID là UUID. `DocumentFormat ∈ {PDF, PPTX, DOCX, TXT, MARKDOWN}`. `ProcessingStatus ∈ {PENDING, PROCESSING, SUCCESS, NEEDS_REVIEW, FAILED}`. `AcceptanceMode ∈ {AUTO_PUBLISHED, OWNER_ACCEPTED}`.
- **Phân trang (cursor):** `?limit=1..100` (mặc định 20) và `?cursor=<22 ký tự base64url>`. Response `{items: [...], next_cursor: string|null}`. Thứ tự theo `id`. Cursor không hợp lệ hoặc không thuộc phạm vi truy vấn thì `400`.

### 0.1 Envelope lỗi

```json
{ "error": { "code": "CONFLICT", "message": "…tiếng Việt…", "correlation_id": "uuid", "details": { } } }
```

| HTTP | `code` | Dùng khi |
|---|---|---|
| 400 | `BAD_REQUEST` | Cursor/tham số sai |
| 401 | `UNAUTHENTICATED` | Thiếu hoặc sai Bearer / service key |
| 403 | `FORBIDDEN` | Không phải Lecturer, thiếu scope, Core từ chối action |
| 404 | `NOT_FOUND` | Không tồn tại **hoặc** không được phép thấy (thông điệp chung, không lộ tồn tại) |
| 409 | `CONFLICT` | Sai trạng thái (accept/retry), lớp ARCHIVED, chưa có bản SUCCESS, xóa tài liệu đang chia sẻ khi chưa xác nhận |
| 413 | `PAYLOAD_TOO_LARGE` | Vượt kích thước upload |
| 422 | `VALIDATION_ERROR` | Body sai schema hoặc file không hợp lệ (`details.reason`) |
| 503 | `SERVICE_UNAVAILABLE` | Core/DB/storage lỗi, internal key chưa cấu hình (fail closed) |

---

## 1. Thư viện của giáo viên (`/api/v1/documents`)

| Method & path | Quyền | Request | Response |
|---|---|---|---|
| `GET /documents/policy` | Actor | — | `200 DocumentPolicyResponse` |
| `GET /documents` | Lecturer | `?status=<ProcessingStatus>\|READY&format=&search=(≤200)&limit&cursor` | `200 Page[DocumentSummaryDTO]` (chỉ tài liệu của mình, chưa xóa) |
| `POST /documents` | Lecturer | `multipart/form-data`: `file` (bytes), `title` (1–200, trim), `description?` (≤2000) | `201 DocumentSummaryDTO` (version 1 `PENDING`) |
| `GET /documents/{document_id}` | Lecturer, owner | — | `200 DocumentDetailResponse` |
| `PATCH /documents/{document_id}` | Lecturer, owner | `{title?, description?}` | `200 DocumentSummaryDTO` |
| `DELETE /documents/{document_id}` | Lecturer, owner | `?confirm_multi_class=false\|true` | `204`. `409` kèm `details: {active_grant_count, affected_class_ids}` nếu đang chia sẻ mà chưa xác nhận. |

`status=READY` là alias của `SUCCESS`. Bộ lọc áp lên **phiên bản mới nhất** của tài liệu.

```jsonc
// DocumentPolicyResponse
{ "max_size_bytes": 104857600, "max_pages": 300,
  "allowed_formats": ["PDF","PPTX","DOCX","TXT","MARKDOWN"],
  "allowed_extensions": [".pdf",".pptx",".docx",".txt",".md",".markdown"],
  "allowed_mime_types": ["application/pdf", "…"] }

// DocumentSummaryDTO
{ "id", "school_id", "owner_user_id", "owner_display_name", "title", "description", "format",
  "created_at", "updated_at",
  "latest_version": DocumentVersionDTO, "latest_version_number": 2,
  "serving_version": DocumentVersionDTO | null,
  "processing_status": "<của latest_version>", "page_count", "error_message",
  "active_grant_count": 3 }

// DocumentDetailResponse
{ "document": DocumentSummaryDTO, "versions": [DocumentVersionDTO], "grants": [ClassDocumentGrantDTO] }
```

Lỗi upload `422`: `details.reason` ∈ `EMPTY_FILE`, `UNSUPPORTED_FILE_TYPE`, `FILE_TYPE_MISMATCH`, `CORRUPT_FILE`, `ENCRYPTED_PDF`, `EMPTY_DOCUMENT`, `PAGE_LIMIT_EXCEEDED`, `ZIP_LIMIT_EXCEEDED`, … (xem [DESIGN §4.1](DESIGN.md#41-kiểm-tra-upload-libraryvalidationpy)).

---

## 2. Phiên bản (`/api/v1/documents/{document_id}/versions`)

| Method & path | Quyền | Request | Response |
|---|---|---|---|
| `POST /versions` | Lecturer, owner | `multipart/form-data`: `file` | `201 DocumentVersionDTO` (`PENDING`, `version_number = max + 1`) |
| `POST /versions/{version_id}/accept` | Lecturer, owner | body rỗng, `{}` hoặc `{"approve_held_blocks": bool, "approved_block_ids": [str]}` | `200 DocumentVersionDTO` (`SUCCESS`, `OWNER_ACCEPTED`, kèm `tutor_coverage`). Khi có duyệt block: block bị giữ được ghi `review_approved: true` vào Canonical (artifact mới, `canonical_sha256` mới) trước khi publish. `409` nếu không ở `NEEDS_REVIEW` hoặc chưa có dữ liệu đọc; `422` nếu mã block không tồn tại/không bị giữ/không có text. |
| `GET /versions/{version_id}/tutor-coverage` | Lecturer, owner | — | `200 TutorCoverageDTO` (số block/ký tự dùng được cho Tutor, block bị giữ: trang, `block_id`, loại, lý do — không nội dung). |
| `POST /versions/{version_id}/approve-blocks` | Lecturer, owner | `{"approve_held_blocks": true}` hoặc `{"approved_block_ids": ["…"]}` | `200 DocumentVersionDTO` + `tutor_coverage`. Ghi Canonical mới, audit `DOCUMENT_VERSION_BLOCKS_APPROVED`; nếu phiên bản đang `SUCCESS` và có block mới được duyệt thì phát lại `document.version.published` để AI dựng lại index. `409` nếu không ở `NEEDS_REVIEW`/`SUCCESS`; `422` khi lựa chọn rỗng/không hợp lệ. Duyệt lại block đã duyệt không đổi gì và không phát sự kiện. |
| `POST /versions/{version_id}/retry` | Lecturer, owner | body rỗng hoặc `{}` | `200 DocumentVersionDTO` (`PENDING`). `409` nếu không ở `FAILED`. |

```jsonc
// DocumentVersionDTO
{ "id", "document_id", "version_number", "original_filename", "file_type", "mime_type",
  "file_size_bytes", "page_count", "processing_status", "acceptance_mode",
  "accepted_by_user_id", "accepted_at",
  "review_summary": { /* chỉ khi NEEDS_REVIEW: mã cờ, số trang, số đếm — không nội dung */ } | null,
  "tutor_coverage": { /* chỉ trên response accept/approve-blocks */ } | null,
  "error_code": "IDP_QUALITY_FAILED" | null, "error_message": "…" | null,
  "created_at", "updated_at",
  "is_serving": true,      // bản SUCCESS có số lớn nhất
  "is_superseded": false } // bản SUCCESS cũ hơn bản serving
```

---

## 3. Tài liệu trong lớp (`/api/v1/classes/{class_id}/documents`)

| Method & path | Quyền (Core action) | Request | Response |
|---|---|---|---|
| `POST /grants` | Lecturer + `manage_class_documents`, lớp không ARCHIVED, owner tài liệu | `{document_id}` | `201 ClassDocumentGrantDTO` (mới hoặc kích hoạt lại). `200` nếu đã active. `409` nếu tài liệu chưa có `SUCCESS` hoặc lớp ARCHIVED. |
| `DELETE /grants/{document_id}` | Lecturer + `manage_class_documents` (không cần owner) | — | `204` (kể cả khi đã thu hồi trước đó). `404` nếu chưa từng chia sẻ. |
| `GET ""` | `read_document_source` | `?format=&search=&limit&cursor` | `200 Page[ClassDocumentSummaryDTO]` |
| `GET /{document_id}/reader` | `read_document_source` + grant active (hoặc lịch sử cá nhân, xem dưới) | `?version=<int ≥1>` | `200 DocumentReaderDTO` |
| `GET /{document_id}/download` | Như reader khi còn quyền | `?version=` | `200` stream bytes gốc |
| `GET /{document_id}/versions/{version_id}/figures/{block_id}` | Như download: `read_document_source` + grant active của lớp, hoặc giáo viên owner (thư viện riêng) | — | `200 image/png`: hình (khối `Picture`/`PictureGroup`/`Diagram`/`Chart`, không `excluded`, không `figure_kind=decorative`). **PDF:** cắt từ bản gốc theo bbox (≥ 40 pt) ở zoom 2. **DOCX/PPTX/Markdown/HTML:** không có trang để cắt, trả ảnh đã được IDP trích ra `assets/` của phiên bản, lưu tại `canonical/{document_id}/{version_id}/assets/` (không đổi khi Canonical được lưu lại sau duyệt; khối có `asset_paths`; đường dẫn chỉ được hiểu theo phần sau thành phần `assets`, không nhận `..`), mã hóa lại thành PNG, cạnh dài ≤ 1600 px, tệp gốc ≤ 20 MiB và ≤ 40 triệu điểm ảnh. Ảnh không giải mã được (EMF, SVG…) coi như không có hình. `404` nếu không có quyền, grant đã thu hồi, phiên bản không `SUCCESS`, khối không phải hình, hoặc hình không có ảnh để phục vụ. Quyền xem đúng luật `B7`, không thay đổi theo định dạng. |

```jsonc
// ClassDocumentGrantDTO
{ "id", "school_id", "class_id", "document_id", "granted_by_user_id", "revoked_by_user_id",
  "is_active", "granted_at", "revoked_at", "serving_version_number" }

// ClassDocumentSummaryDTO (= ReaderDocumentDTO + serving_version)
{ "id", "school_id", "owner_user_id", "owner_display_name", "title", "description", "format",
  "created_at", "updated_at", "current_version", "page_count",
  "processing_status": "SUCCESS", "serving_version": 2 }

// DocumentReaderDTO
{ "document": ReaderDocumentDTO,
  "is_source_accessible": true,
  "serving_version": 2, "viewing_version": 2,
  "outline": [{ "id", "label", "page_number" }],
  "pages":   [{ "page_number", "title": "Trang 1 | Trang chiếu 1", "paragraphs": ["…"], "formulas": ["…"] }],
  "notes":   [PersonalNoteDTO],
  "revoked_reason": null,
  "is_bookmarked": false }
```

**Khi mất quyền:** `is_source_accessible=false`, `serving_version=viewing_version=null`, `outline=pages=[]`, `document.title="Tài liệu"`, `owner_display_name=null`, `revoked_reason ∈ {DOCUMENT_DELETED, GRANT_REVOKED, CLASS_ACCESS_LOST}`. `notes` vẫn có chữ tự viết của chính người dùng. Không có ghi chú/bookmark mà nguồn chưa từng chia sẻ cho lớp, hoặc Core từ chối `read_own_history`, thì `404`.

**Figure headers:** `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`. Hình dùng cho câu hỏi Learning (luật hình ảnh: đi theo quyền của tài liệu, xem Learning API_CONTRACT); vì không cache, thu hồi chia sẻ có hiệu lực ngay.

**Download headers:** `Content-Type: <mime gốc>`, `Content-Length`, `Content-Disposition: attachment; filename="document.<ext>"; filename*=UTF-8''<tên gốc percent-encoded>`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`.

---

## 4. Ghi chú và bookmark cá nhân

| Method & path | Quyền | Request | Response |
|---|---|---|---|
| `GET /api/v1/users/me/notes` | Actor (chỉ của mình) | `?class_id=&document_id=&limit&cursor` | `200 Page[PersonalNoteDTO]` |
| `POST /api/v1/classes/{class_id}/notes` | Actor + nguồn còn sống trong lớp | `{document_id, version_number?, page_number?, locator (1–512), note_text (≥1), source_quote?}` | `201 PersonalNoteDTO` |
| `PATCH /api/v1/notes/{note_id}` | Owner ghi chú | `{note_text}` | `200 PersonalNoteDTO` |
| `DELETE /api/v1/notes/{note_id}` | Owner ghi chú | — | `204` |
| `GET /api/v1/users/me/bookmarks` | Actor | `?class_id=&limit&cursor` | `200 Page[BookmarkDTO]` |
| `POST /api/v1/classes/{class_id}/bookmarks/toggle` | Actor + nguồn còn sống | `{document_id, version_number?, page_number?, locator?}` | `200 {bookmarked: bool, bookmark: BookmarkDTO \| null}` |

```jsonc
// SourceDTO (gốc của PersonalNoteDTO / BookmarkDTO)
{ "id", "school_id", "user_id", "class_id", "document_id", "document_title", "document_format",
  "document_version_id", "version_number", "locator", "page_number", "created_at",
  "is_source_accessible": true }
// PersonalNoteDTO = SourceDTO + { "note_text", "source_quote": "…" | null /* null khi mất quyền */, "updated_at" }
```

Bookmark toggle: thiếu `locator` thì dùng `"page:{page_number}"`, hoặc `"document"` khi không có trang. Gọi lại với cùng `(class, document, locator)` sẽ **xóa** bookmark. Client không nên retry mù sau timeout.

---

## 5. Internal API (`X-Service-Key`)

Không đi qua BFF Web. Người gọi hiện tại là AI service (`services/ai/app/integrations/document_client.py`).

### 5.1 `GET /internal/v1/classes/{class_id}/documents/active-grants`

Scope `document:read_grants`. Query `school_id?`, `owner_user_id?`.

```jsonc
{ "class_id": "uuid",
  "items": [ { "document_id", "school_id", "title", "format",
               "serving_version_id", "serving_version_number",
               "canonical_schema_version": "idp-canonical-1", "canonical_sha256",
               "access_scope": "CLASS_GRANT" | "TEACHER_LIBRARY" } ] }
```

- Chỉ tài liệu chưa xóa, có grant active với lớp và có bản `SUCCESS`. Có `school_id` thì lọc đúng trường.
- `owner_user_id` (khi AI phục vụ giáo viên) thêm tài liệu trong thư viện của giáo viên đó với `access_scope: TEACHER_LIBRARY`, không trùng tài liệu đã có qua grant.
- AI kiểm lại `class_id`, `school_id` từng item và trùng `source_id`. Sai lệch thì AI fail closed (`503`).

### 5.2 `GET /internal/v1/documents/{document_id}/versions/{version_id}/canonical`

Scope `document:read_canonical`. Trả **nguyên bytes** `canonical.json` (`application/json`) sau khi kiểm `canonical_sha256`. `404` nếu không có hoặc tài liệu đã xóa. `409` nếu phiên bản chưa `SUCCESS`. `503` nếu storage lỗi hoặc checksum sai.

### 5.2b `GET /internal/v1/documents/{document_id}/versions/{version_id}/figures/{block_id}`

Scope `document:read_canonical`. Cùng PNG như route lớp ở §3 nhưng **không** kiểm grant: chỉ dành cho service đã tự áp quyền (Learning in đề: lọc theo grant lúc tạo job; AI Tutor đọc hình theo BUSINESS_RULES C7: chỉ hình của grant active trong lượt hỏi). `404` như §3, trừ phần quyền.

### 5.3 `POST /internal/v1/documents/locate`

Cần **cả hai** scope.

```jsonc
// Request (extra fields bị từ chối)
{ "class_id", "school_id", "document_version_id",
  "source_id": "1..256 ký tự",
  "source_spans": [[start, end], ...],          // 1..32 cặp, 0 ≤ start < end
  "projection_version": "idp-canonical-projection-3" }  // tùy chọn, 1..64 ký tự
// Response
{ "class_id", "school_id", "document_version_id", "source_id",
  "location": { "document_name": "≤500", "page": 3 | null, "slide": null, "section": "…" | null } }
```

Offset tính trên Markdown chiếu từ Canonical, cùng thuật toán với `services/rag/indexing/canonical_text` (test parity). `projection_version` là phiên bản phép chiếu bên gọi đã dùng để tính offset; khác `PROJECTION_VERSION` của Document thì trả `409` (hai image build từ hai bản `rag` khác nhau sẽ cho trang sai), bỏ trống thì không kiểm. `404` nếu phiên bản không `SUCCESS`, tài liệu khác trường hoặc đã xóa, hoặc grant `(class_id, document)` không active.

Payload mẫu của hợp đồng với AI nằm ở `services/document/tests/contracts/ai/` (Document sở hữu, `tests/test_ai_contract.py` kiểm khớp với response thật) và `services/ai/tests/contracts/document/locate_request.json` (AI sở hữu, Document kiểm bằng `LocateRequest`).

---

## 6. Health

| Path | Response |
|---|---|
| `GET /health/live` | `200 {"status": "live"}` |
| `GET /health/ready` | `200 {"status": "ready", "db": "connected", "storage": "ready"}`. `503` nếu DB lỗi, thiếu quyền `USAGE` trên schema `document`, hoặc volume không ghi được. |

---

## 7. Phụ thuộc gọi ra ngoài

| Đích | Gọi | Khi nào |
|---|---|---|
| Core | `POST /internal/v1/auth/introspect` `{token}` | Mỗi request có Bearer |
| Core | `GET /internal/v1/classes/{class_id}/access?user_id=&action=` (`manage_class_documents`, `read_document_source`, `read_own_history`) | Mọi thao tác theo lớp |
| AI | `POST /internal/v1/document-versions/{version_id}/index/build`, `POST /internal/v1/document-versions/{version_id}/grant-invalidation` | Worker relay outbox ([EVENT_CONTRACT](EVENT_CONTRACT.md)) |
| Model IDP | `IDP_VL_OCR_URL` (llama-server `paddleocr-vl-1.6`), `IDP_LAYOUT_URL` (PP-DocLayoutV3) | Worker, chỉ loopback/allowlist |
