# Document Service — Thiết kế chi tiết (DESIGN)

**Mã tài liệu:** `LUMI-LLD-DOC-001` · **Trạng thái:** `IMPLEMENTED — CODE GROUNDED` · **Cập nhật:** `2026-11-29`
**Owner chính:** Phụ trách Service Document (`TASK-017`)
**Nguồn chuẩn:** [BUSINESS_RULES.md](../../BUSINESS_RULES.md) (`B1–B7`, `G5`, `H3`, `H6`, `L6`, `O1`, `O2`), [ADR-001](../ADR-001.md), [ARCHITECTURE.md](../ARCHITECTURE.md), [QUALITY_ATTRIBUTES.md](../QUALITY_ATTRIBUTES.md).
**Tài liệu đi kèm:** [API_CONTRACT](API_CONTRACT.md) · [EVENT_CONTRACT](EVENT_CONTRACT.md) · [FOLDER_STRUCTURE](FOLDER_STRUCTURE.md) · [RAG engine DESIGN](../rag/DESIGN.md) (IDP và Canonical v1).

> **Mốc code:** nhánh `feat/rag-ai-core-web` tạm bỏ `services/document` ở commit `3d8663e`. Tài liệu này mô tả code ở `3d8663e^`, đúng bản Document mà AI và Web đang tích hợp. Tài liệu không đặt Business Rule mới và không phải bằng chứng nghiệm thu.

> Bản thiết kế `TASK-017 / G3` (2026-10-23) mô tả pypdf, không OCR, trạng thái `READY`, `upload_receipts` và `expected_revision`. Bản đó **đã bị thay thế**. Code hiện tại dùng IDP Adaptive Hybrid, trạng thái `SUCCESS | NEEDS_REVIEW` và chưa có idempotency receipt hay revision cho mutation (xem §9).

---

## 1. Phạm vi và ranh giới

### 1.1 Document sở hữu gì

| Dữ liệu | Bảng / lưu trữ |
|---|---|
| Thư viện cá nhân của giáo viên (tài liệu, metadata) | `document.documents` |
| Phiên bản file gốc bất biến + trạng thái xử lý + Canonical | `document.document_versions`, volume `source/…`, `canonical/…` |
| Quyền chia sẻ tài liệu theo lớp môn học | `document.class_document_grants` |
| Ghi chú và bookmark gắn nguồn của người học | `document.source_bound_notes`, `document.document_bookmarks` |
| Nhật ký sự kiện cho service khác | `document.outbox_events` |
| Audit thao tác nhạy cảm | `document.audit_events` |

**Không** sở hữu: index vector, retrieval, Tutor (thuộc AI), lớp/membership/vai trò giảng dạy (thuộc Core), đề/bài nộp (thuộc Learning). `SUCCESS` chỉ nghĩa là Document đã trích xuất xong; nó **không** chứng nhận AI đã index.

### 1.2 Stack và process

- Python 3.12, FastAPI (`app.main:app`, Uvicorn 1 worker, cổng `8001`), SQLAlchemy 2, Alembic (schema riêng `document`), PostgreSQL 16, `httpx`, `pydantic-settings`, PyMuPDF, `defusedxml`.
- **Ba lifecycle tách rời:** migration (`alembic upgrade head`), API, worker (`python -m app.worker [--once] [--poll-seconds]`). API và worker dùng chung DB và volume lưu trữ.
- Worker import gói `idp` từ `services/rag/idp`. Image copy `services/rag/idp` vào `/srv/idp`. Có thể ghi đè bằng `IDP_PACKAGE_PATH`.
- Không broker. Hàng đợi job là bảng `document_versions`, sự kiện là bảng `outbox_events`, đều claim bằng `FOR UPDATE SKIP LOCKED`.

```mermaid
flowchart LR
  W[Web BFF /api/v1 doc ops] -->|Bearer| API[Document API :8001]
  API -->|POST /internal/v1/auth/introspect<br/>GET /internal/v1/classes/:id/access| CORE[Core]
  API --> DB[(PostgreSQL schema document)]
  API --> VOL[(DOCUMENT_STORAGE_PATH<br/>source/ canonical/)]
  WK[Document worker] --> DB
  WK --> VOL
  WK -->|idp.ingest.ingest_file| IDP[services/rag/idp]
  IDP -. loopback .-> VL[PaddleOCR-VL 1.6 llama-server]
  IDP -. loopback .-> LAY[PP-DocLayoutV3]
  WK -->|outbox relay X-Service-Key| AI[AI service]
  AI -->|X-Service-Key: active-grants, canonical, locate| API
```

---

## 2. Mô hình dữ liệu (`0001_initialize_document_schema`)

Mọi ID là UUID. `school_id`, `owner_user_id`, `class_id`, `user_id` là **ID opaque của Core**: không có foreign key xuyên service. FK chỉ có trong nội bộ schema `document`.

| Bảng | Cột chính | Ràng buộc / chỉ mục |
|---|---|---|
| `documents` | `school_id`, `owner_user_id`, `owner_display_name`, `title` (≤200), `description` (≤2000), `format`, `deleted_at` (soft delete), `created_at`, `updated_at` | `format ∈ {PDF, PPTX, DOCX, TXT, MARKDOWN}`; `idx_documents_owner(school_id, owner_user_id, deleted_at)` |
| `document_versions` | `document_id`, `version_number`, `original_filename`, `file_type`, `mime_type`, `file_size_bytes`, `source_sha256`, `storage_key`, `canonical_storage_key`, `canonical_sha256`, `canonical_schema_version`, `page_count`, `processing_status`, `acceptance_mode`, `accepted_by_user_id`, `accepted_at`, `review_summary_json`, `error_code`, `error_message`, `attempt_count`, `available_at` | `uq(document_id, version_number)`, `version_number ≥ 1`, `file_size_bytes > 0`; `processing_status ∈ {PENDING, PROCESSING, SUCCESS, NEEDS_REVIEW, FAILED}`; `acceptance_mode ∈ {AUTO_PUBLISHED, OWNER_ACCEPTED}`; `idx_document_version_claim(processing_status, available_at)`, `idx_document_version_serving(document_id, processing_status, version_number)` |
| `class_document_grants` | `school_id`, `class_id`, `document_id`, `granted_by_user_id`, `revoked_by_user_id`, `is_active`, `granted_at`, `revoked_at` | **Unique một phần** `(class_id, document_id) WHERE is_active`. Thu hồi rồi chia sẻ lại thì dùng lại dòng cũ. |
| `source_bound_notes` | `school_id`, `user_id`, `class_id`, `document_id`, `document_version_id`, `version_number`, `locator` (≤512), `page_number`, `note_text`, `source_quote` | `idx(user_id, class_id, document_id)`, `idx(user_id, updated_at DESC)` |
| `document_bookmarks` | các cột nguồn như trên | `uq(user_id, class_id, document_id, locator)` |
| `outbox_events` | `schema_version`, `event_type`, `aggregate_id`, `aggregate_version`, `payload_json`, `attempts`, `available_at`, `published_at`, `last_error_code` | `idx_doc_outbox_unpublished(available_at, id) WHERE published_at IS NULL` |
| `audit_events` | `school_id`, `actor_id`, `action`, `target_type`, `target_id`, `correlation_id`, `metadata_json`, `occurred_at` | Metadata chỉ gồm `class_id`, `version_number`, `active_grant_count` (`AuditMetadata`). Không lưu nội dung. |

### 2.1 Lưu trữ file (`common/storage.py`)

- `LocalVolumeStorage` dưới `DOCUMENT_STORAGE_PATH`. Key do server sinh:
  - File gốc: `source/{document_id}/{version_id}`
  - Canonical: `canonical/{document_id}/{version_id}.json`, kèm asset `canonical/{document_id}/{version_id}/assets/…`
- Ghi file: stream theo chunk 1 MiB, tính SHA-256, `fsync`, rename nguyên tử. Sai checksum thì báo lỗi (`StorageIntegrityError`). Đọc có kiểm `expected_sha256`.
- Key được kiểm từng phần (regex, không `..`, không tên thiết bị Windows, không symlink/junction, phải nằm trong root).
- `staged_upload`: lưu blob **trước** transaction. Transaction lỗi thì xóa blob. Riêng khi mất kết nối DB lúc commit (kết quả không xác định) thì **giữ** blob, để version đã commit không bị mất file gốc.
- `/health/ready` ghi rồi xóa một key `health/{uuid}` để kiểm volume.
- **Lộ trình [ADR-002](../ADR-002.md) *(Planned Phase 1)*:** bổ sung `S3VolumeStorage` triển khai đúng Protocol `StorageBackend` trên bucket riêng `lumi-documents` (`DOCUMENT_STORAGE_MODE=local|s3`), dùng `put_stream` và credential tách biệt khỏi `services/ai`, đồng thời tách outbox `document.deleted` tới AI `/index/delete`.

---

## 3. Xác thực và quyền hiện hành

### 3.1 Người dùng (`common/auth.py`, `common/core_client.py`)

- Mỗi request public mang `Authorization: Bearer`. Document gọi Core `POST /internal/v1/auth/introspect` với `{token}` và không giữ JWT signing secret. `status` khác `ACTIVE` thì trả `401`.
- `Lecturer` = Actor có role `LECTURER` và `school_id`, nếu không thì `403`.
- Quyền lớp: Core `GET /internal/v1/classes/{class_id}/access?user_id=&action=`. Document kiểm `action` trong response trùng với action đã hỏi. Response sai dạng, timeout hoặc Core lỗi thì trả **`503` (fail closed)**. Không cache quyết định allow giữa các request.
- `require_class_access`: không thấy lớp hoặc không được phép → `404` (không lộ sự tồn tại). `manage_class_documents` trên lớp `ARCHIVED` → `409 "Lớp học đã lưu trữ."`.

### 3.2 Ma trận thao tác

| Thao tác | Điều kiện tại backend Document |
|---|---|
| Xem chính sách upload (`/documents/policy`) | Actor hợp lệ |
| Thư viện, upload, sửa metadata, phiên bản, `accept`, `retry`, xóa | `Lecturer`, cùng `school_id`, **sở hữu** tài liệu (`require_owned_document`; không sở hữu thì `404`) |
| Chia sẻ tài liệu vào lớp | `manage_class_documents` allowed, lớp không `ARCHIVED`, tài liệu của chính actor, đã có phiên bản `SUCCESS` |
| Gỡ chia sẻ khỏi lớp | `manage_class_documents` allowed. **Không** cần sở hữu tài liệu (B2/O1). |
| Danh sách tài liệu lớp | `read_document_source` allowed |
| Reader / tải bản gốc | `read_document_source` allowed + grant đang active + tài liệu chưa xóa + có phiên bản `SUCCESS` (`require_live_source`) |
| Tạo ghi chú, bật/tắt bookmark | Như reader (`require_live_source`, khóa hàng) |
| Đọc / sửa / xóa ghi chú của mình | Chính owner. Chữ tự viết luôn trả. `is_source_accessible` tính lại theo quyền hiện hành. |
| Reader khi mất quyền | Chỉ khi actor có ghi chú/bookmark trên nguồn đó, hoặc nguồn từng được chia sẻ cho lớp và actor có `read_own_history` (xem §6.2) |
| Internal (AI) | `X-Service-Key` khớp `INTERNAL_SERVICE_SECRET` (so sánh thời gian hằng). Scope cố định `document:read_grants`, `document:read_canonical`. Thiếu secret cấu hình thì `503`, sai key thì `401`. |

Admin **không** tự có quyền đọc thư viện người khác. Metadata môn/khối **không** cấp quyền.

---

## 4. Vòng đời tài liệu và phiên bản

### 4.1 Kiểm tra upload (`library/validation.py`)

Upload là `multipart/form-data` chứa bytes gốc. Không tin MIME từ trình duyệt.

| Kiểm tra | Chi tiết |
|---|---|
| Tên file | Lấy phần cuối đường dẫn, ≤ 255 ký tự, in được |
| Định dạng theo đuôi | `.pdf` PDF, `.pptx` PPTX, `.docx` DOCX, `.txt` TXT, `.md`/`.markdown` MARKDOWN |
| Kích thước | ≤ `DOCUMENT_MAX_SIZE_BYTES` (mặc định 100 MiB), không rỗng |
| PDF | Bắt đầu bằng `%PDF-`, mở bằng PyMuPDF, không mã hóa (`ENCRYPTED_PDF`), 1 ≤ trang ≤ `DOCUMENT_MAX_PAGES` (300) |
| DOCX/PPTX | Chữ ký ZIP `PK\x03\x04`. ≤ 2000 entry, tổng giải nén ≤ 100 MiB, tỉ lệ nén ≤ 200. Không tên rỗng, `..`, `\`, `:`, NUL, trùng tên (không phân biệt hoa thường), symlink hay entry mã hóa. Chỉ STORED/DEFLATED. Có đúng part chính (`word/document.xml` hoặc `ppt/presentation.xml`). Số slide ≤ giới hạn. Mọi XML/`.rels` được parse bằng `defusedxml` với `forbid_dtd=True`. Mọi entry được đọc hết để kiểm CRC. |
| TXT/MD | UTF-8 (có/không BOM) hoặc UTF-16 theo BOM. Không ký tự điều khiển. Không rỗng. |

Lỗi trả `422` với `error.details.reason` ∈ `EMPTY_FILE`, `FILE_TYPE_MISMATCH`, `CORRUPT_FILE`, `ENCRYPTED_PDF`, `EMPTY_DOCUMENT`, `PAGE_LIMIT_EXCEEDED`, `UNSUPPORTED_FILE_TYPE`, `ZIP_LIMIT_EXCEEDED`, …

### 4.2 Máy trạng thái phiên bản

```mermaid
stateDiagram-v2
  [*] --> PENDING: upload (POST /documents hoặc /versions)
  PENDING --> PROCESSING: worker claim (lease)
  PROCESSING --> SUCCESS: IDP auto_publish_pass
  PROCESSING --> NEEDS_REVIEW: IDP review_assisted_pass
  PROCESSING --> FAILED: lỗi IDP / chất lượng / lưu trữ
  PROCESSING --> PENDING: lease hết hạn, attempt < max
  PROCESSING --> FAILED: lease hết hạn, attempt ≥ max (WORKER_LEASE_EXPIRED)
  NEEDS_REVIEW --> SUCCESS: owner POST /accept (OWNER_ACCEPTED)
  FAILED --> PENDING: owner POST /retry
```

- **Phiên bản phục vụ (serving):** phiên bản `SUCCESS` có `version_number` lớn nhất (`get_serving_version`). Phiên bản mới đang `PENDING`, `NEEDS_REVIEW` hoặc `FAILED` **không** thay bản `SUCCESS` cũ. Job hoàn thành không theo thứ tự vẫn chọn đúng số lớn nhất.
- DTO phiên bản có `is_serving` và `is_superseded` (chỉ cho bản `SUCCESS`).
- Wire dùng `SUCCESS`. Bộ lọc thư viện nhận thêm alias `READY` (= `SUCCESS`) cho Web cũ.
- Upload phiên bản mới cập nhật `documents.format` theo file mới. `version_number = max + 1`, tính trong cùng khóa tài liệu.

### 4.3 Worker xử lý (`worker.py`, `versions/processing.py`, `versions/idp_runner.py`)

1. **Claim** (một transaction): phiên bản `PROCESSING` quá lease thì về `PENDING` (`attempt_count < DOCUMENT_WORKER_MAX_ATTEMPTS`, mặc định 3) hoặc `FAILED/WORKER_LEASE_EXPIRED`. Sau đó lấy bản `PENDING` có `available_at ≤ now`, đặt `PROCESSING`, `attempt_count += 1`, `available_at = now + DOCUMENT_WORKER_LEASE_SECONDS` (300 s).
2. **Chuẩn bị:** copy file gốc (kiểm SHA) vào thư mục tạm `…/doc-worker/{version_id}/{attempt}-*/input/source.<ext>`. Lỗi thì `FAILED/SOURCE_STORAGE_ERROR`.
3. **Chạy IDP:** `idp.ingest.ingest_file(...)` với `InputLimits(max_bytes, max_pages)`, profile (`auto|general|math_vi`), ngôn ngữ OCR (`vie`), `vlm_mode` (`selective|full|off`), bảng, region recovery. Reader VL, dual reader và layout detector được lấy từ `GLOBAL_MODEL_POOL` khi có URL. Model host phải nằm trong `IDP_ALLOWED_MODEL_HOSTS` (loopback/tunnel).
4. **Đọc kết quả** (`_read_outcome`):
   - `ingestion_auto_publish_pass == true` → `SUCCESS`.
   - Chỉ `review_assisted_pass == true` → `NEEDS_REVIEW`, kèm `review_summary_json` (cờ theo trang/block).
   - Không đạt cả hai → `FAILED/IDP_QUALITY_FAILED`.
   - Canonical phải có `schema_version` được hỗ trợ và chiếu ra ≥ 1 trang reader.
5. **Hoàn tất** (một transaction, có `pg_advisory_xact_lock` theo version trên PostgreSQL): kiểm tài liệu còn sống và lease còn khớp `attempt` (job cũ không ghi đè job mới). Lưu Canonical và asset, đặt `canonical_*`, `page_count`. `SUCCESS` thì đặt `acceptance_mode = AUTO_PUBLISHED` và **ghi outbox `document.version.published` trong cùng transaction**. Lỗi lưu thì `FAILED/CANONICAL_STORAGE_ERROR`.
6. Dọn thư mục tạm. Relay outbox sau mỗi version (§7).

Mã lỗi phiên bản: `IDP_UNAVAILABLE` (không import được `idp`), `IDP_PROCESSING_ERROR`, `IDP_QUALITY_FAILED`, mã `InputError` của IDP, `SOURCE_STORAGE_ERROR`, `CANONICAL_STORAGE_ERROR`, `WORKER_LEASE_EXPIRED`. `error_message` là câu tiếng Việt chung, không lộ chi tiết nội bộ.

`DOCUMENT_WORKER_CONCURRENCY > 1` chạy nhiều vòng claim song song trong thread pool. `SKIP LOCKED` bảo đảm mỗi version chỉ một worker xử lý. Lúc khởi động, worker chạy `probe_idp_runtime` và log cảnh báo tương thích runtime IDP.

### 4.4 Rà soát và chấp nhận (`NEEDS_REVIEW`)

`POST …/versions/{id}/accept`: chỉ owner, chỉ từ `NEEDS_REVIEW`, Canonical phải chiếu ra trang reader. Kết quả là `SUCCESS`, `OWNER_ACCEPTED`, `accepted_by_user_id`, `accepted_at`, audit `DOCUMENT_VERSION_ACCEPTED`, và outbox `document.version.published` (`acceptance_mode = OWNER_ACCEPTED`). Block bị IDP giữ (`held`) **vẫn bị giữ trong Canonical**: chấp nhận phiên bản không mở chúng cho retrieval của AI.

### 4.5 Xóa tài liệu

`DELETE /documents/{id}?confirm_multi_class=…`: trong cùng khóa tài liệu, hệ thống thu hồi mọi grant active. Nếu có grant mà `confirm_multi_class=false` thì `409` với `details.active_grant_count` và `affected_class_ids`, và transaction rollback. Có xác nhận thì soft delete (`deleted_at`), audit `DOCUMENT_DELETED`, outbox `document.deleted` (`revoked_class_ids`). File gốc và Canonical **không** bị xóa vật lý. Document không tự đặt chính sách retention (Quy tắc 4 AGENTS).

---

## 5. Chia sẻ theo lớp (grants)

- **Chia sẻ** (`POST /classes/{class_id}/documents/grants`): kiểm quyền Core, khóa tài liệu, yêu cầu có serving version. Grant đang active thì trả `200` (idempotent, không ghi event). Có grant cũ đã thu hồi thì kích hoạt lại dòng đó, nếu không thì tạo mới. Ghi audit `DOCUMENT_GRANTED` và outbox `document.grant.changed (is_active=true)`. Trả `201`.
- **Thu hồi** (`DELETE …/grants/{document_id}`): grant đang active thì tắt, đặt `revoked_*`, audit `DOCUMENT_GRANT_REVOKED`, outbox `document.grant.changed (is_active=false)`. Đã thu hồi trước đó thì `204` không đổi gì. Chưa từng chia sẻ thì `404`.
- Grant luôn phục vụ **phiên bản serving hiện tại**, không ghim phiên bản. Bản mới `SUCCESS` tự động thay cho mọi lớp đã chia sẻ.
- Xóa tài liệu hoặc thu hồi grant **luôn thắng**: các truy vấn reader, download, active-grants, locate và canonical đều kiểm `deleted_at IS NULL` và grant active tại thời điểm request.

---

## 6. Reader, tải file, ghi chú và bookmark

### 6.1 Reader projection

`GET /classes/{class_id}/documents/{document_id}/reader?version=` trả `outline` và `pages[{page_number, title, paragraphs, formulas}]`, chiếu từ Canonical (`project_canonical`). Nhãn trang là "Trang N", hoặc "Trang chiếu N" với PPTX. Block có `excluded` / `excluded_from_content` bị bỏ. Block bị giữ khỏi retrieval **vẫn hiển thị** cho người đọc: reader cho con người xem toàn văn, còn quyết định chỉ mục là việc của AI. `?version=` cho xem một phiên bản `SUCCESS` cũ hơn bản serving.

### 6.2 Khi mất quyền (B7/H6/O2)

Nếu Core từ chối `read_document_source`, grant đã bị thu hồi hoặc tài liệu đã bị xóa:

- Reader trả `is_source_accessible=false`, `pages=[]`, `outline=[]`, `title="Tài liệu"` (tên chung), `revoked_reason ∈ {DOCUMENT_DELETED, GRANT_REVOKED, CLASS_ACCESS_LOST}`, kèm **ghi chú tự viết của chính người dùng**.
- Nếu người dùng không có ghi chú hay bookmark, reader chỉ trả trạng thái mất quyền khi nguồn **từng** được chia sẻ cho lớp và Core cho phép `read_own_history`. Nếu không thì `404`, để lịch sử lớp không làm lộ tài liệu chưa từng chia sẻ.
- Danh sách ghi chú/bookmark cá nhân tính `is_source_accessible` theo từng cặp `(class_id, document_id)`. Quote nguồn chỉ hiện khi còn quyền (`notes/public.note_dto`).
- Download (`StreamingResponse`, chunk 1 MiB): `Content-Disposition` gồm tên ASCII an toàn `document.<ext>` và `filename*` UTF-8, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`. Không có URL tải công khai. Bytes đã tải trước đó không thu hồi được.

### 6.3 Ghi chú và bookmark

- Ghi chú gắn `(class_id, document_id, document_version_id, version_number, locator, page_number)` cùng `note_text` và `source_quote` tùy chọn. Sửa chỉ đổi `note_text`. Xóa không cần quyền nguồn.
- Bookmark: `POST …/bookmarks/toggle` bật/tắt theo `locator`. Mặc định `locator = "document"`, hoặc `"page:{n}"` khi có `page_number`.
- Danh sách phân trang theo cursor (§API).

---

## 7. Outbox và tích hợp AI

- `record_outbox_event` ghi sự kiện **trong cùng transaction** với thay đổi nghiệp vụ. `payload_json` có thêm `event_id` và `schema_version: 1`.
- Relay (`relay_outbox_events`): mỗi lần claim một event chưa publish (`FOR UPDATE SKIP LOCKED`, theo `available_at, id`). Thành công thì đặt `published_at`. Lỗi thì `attempts += 1`, `last_error_code = OUTBOX_PUBLISH_FAILED`, backoff `min(300, 2^min(attempts, 9))` giây. Giao **at-least-once**.
- Publisher: nếu có `AI_API_URL` + `AI_INTERNAL_SERVICE_SECRET` thì gọi AI qua HTTP (`X-Service-Key`, `X-Correlation-ID = event_id`, không follow redirect, `trust_env=False`). Nếu không thì chỉ log metadata (ID, type, aggregate). Không log payload.
- Ánh xạ sự kiện sang AI: xem [EVENT_CONTRACT](EVENT_CONTRACT.md).
- Hướng ngược lại, AI đọc Document qua 3 internal endpoint: `active-grants`, `canonical`, `locate` ([API_CONTRACT §5](API_CONTRACT.md#5-internal-api-x-service-key)).

### 7.1 Định vị trích dẫn và parity với AI

`POST /internal/v1/documents/locate` nhận `source_spans` (offset ký tự trên Markdown chiếu từ Canonical) và trả `page` / `slide` / `section` và `document_name`. Chỉ có **một** implementation chiếu Canonical: `services/rag/idp/canonical/projection.py` (chỉ dùng thư viện chuẩn). Document load file này theo đường dẫn (`versions/projection.py`, theo `IDP_PACKAGE_PATH` trong image — nơi đã copy `idp/` — hoặc `services/rag` trong monorepo); AI load đúng file đó qua `rag.indexing.canonical_text`. Thiếu file thì service không khởi động (fail closed). Test `tests/test_canonical_projection_parity.py` khẳng định hai bên dùng cùng một file và cùng offset. Block bị giữ được chiếu khi chủ tài liệu duyệt (`review_approved`); block bị giữ còn lại và vùng chưa đọc được để lại marker `⟦Phần tài liệu chưa dùng được: …⟧` không trích dẫn được; bảng gộp ô được tách thành GFM. Đổi kết quả chiếu phải tăng `PROJECTION_VERSION` để AI coi corpus cũ là lỗi thời và dựng lại. Endpoint chỉ trả vị trí khi phiên bản là `SUCCESS`, tài liệu chưa xóa và grant `(class_id, document_id)` còn active. Nếu không thì `404`.

---

## 8. Lỗi, log, bảo mật vận hành

- Envelope lỗi tiếng Việt cố định theo mã HTTP: `BAD_REQUEST`, `UNAUTHENTICATED`, `FORBIDDEN`, `NOT_FOUND`, `CONFLICT`, `PAYLOAD_TOO_LARGE`, `VALIDATION_ERROR`, `INTERNAL_ERROR`, `SERVICE_UNAVAILABLE`, kèm `correlation_id` (header `X-Correlation-ID`). Lỗi `404` luôn dùng thông điệp chung.
- CORS: `CORS_ORIGINS` (JSON array). Method `GET/POST/PATCH/DELETE`. Header `Authorization`, `Content-Type`, `X-Correlation-ID`. Expose `X-Correlation-ID`, `Content-Disposition`.
- Không log token, nội dung file, quote, ghi chú. Audit chỉ ghi ID và số đếm.
- Container chạy user `document` (không root). DB role runtime không có quyền vào schema service khác. `/health/ready` kiểm quyền `USAGE` trên schema `document`.
- URL model IDP (`IDP_VL_OCR_URL`, `IDP_LAYOUT_URL`) phải là loopback hoặc host trong allowlist. GPU từ xa đi qua tunnel SSH (`docker/ocr-tunnel*`).

---

## 9. Khác biệt so với thiết kế G3 cũ và việc còn mở

| Chủ đề | Thiết kế G3 (2026-10-23) | Code hiện tại |
|---|---|---|
| Trích xuất | pypdf / XML, không OCR | IDP Adaptive Hybrid (native + Tesseract + PP-DocLayoutV3 + PaddleOCR-VL tùy chọn) |
| Trạng thái | `PENDING/PROCESSING/READY/FAILED` | `PENDING/PROCESSING/SUCCESS/NEEDS_REVIEW/FAILED` (+ alias lọc `READY`) |
| Giới hạn | 50 MiB, ZIP 128 MiB | 100 MiB, 300 trang/slide, ZIP 100 MiB / 2000 entry / tỉ lệ 200 |
| Định danh người dùng | `GET /api/v1/users/me` | `POST /internal/v1/auth/introspect` |
| Idempotency upload | `upload_receipts` | **Chưa có**. Retry upload sau timeout có thể tạo phiên bản trùng. |
| Đồng thời | `expected_revision` cho sửa/xóa/revoke | **Chưa có**. Dùng khóa hàng và grant idempotent. |
| Sự kiện | `document.version.ready.v1`, `source.deleted.v1`, intake Core.Notification | `document.version.published`, `document.grant.changed`, `document.deleted`; relay sang **AI**. Chưa có intake Core.Notification. |

**Còn mở / cần owner quyết:**

1. Idempotency upload và `expected_revision`: cần cập nhật hợp đồng trước khi làm (Quy tắc 3).
2. Retention / xóa vật lý file gốc và Canonical khi soft delete: chưa đặc tả, không tự đặt (Quy tắc 4).
3. Thông báo Core khi chia sẻ, thu hồi hoặc có phiên bản mới: chưa nối.
4. `ARCHITECTURE.md` và `ai/DESIGN.md` tham chiếu `ADR-002-document-service.md`, nhưng file này chưa có trong repo.
5. Đưa `services/document` trở lại nhánh PR (đang tạm bỏ ở `3d8663e`).

---

## 10. Kiểm thử

```powershell
cd services/document
python -m pip install -e '.[dev]'
python -m ruff check app tests migrations
python -m pytest tests/ -W error                     # SQLite + schema translation
$env:TEST_DATABASE_URL = 'postgresql+psycopg://tester@localhost:5432/document_test'
python -m pytest tests/ -W error                     # PostgreSQL 16, migration đầy đủ
```

| Test | Nội dung |
|---|---|
| `test_policy_and_upload.py` | Policy cho tài khoản ACTIVE, thư viện chỉ Lecturer, lọc + cursor, xóa đa lớp atomic, 5 định dạng vào `PENDING`, upload sai bị từ chối trước storage/DB, transaction lỗi xóa file staging |
| `test_versions_idp_review.py` | IDP round-trip thật, bản `SUCCESS` cũ phục vụ tới khi owner accept, quyền và trạng thái của accept/retry, phục hồi lease, runner hết hạn không ghi đè Canonical, kiểm SHA nguồn và Canonical, xóa trước/sau khi hoàn tất, review summary chỉ chứa mã/số, worker đồng thời |
| `test_grants_and_access.py` | Giáo viên được phân công chia sẻ nguồn của mình và gỡ nguồn người khác, grant cần `SUCCESS`, lớp ARCHIVED, thu hồi chặn ngay reader/download/internal, ẩn cross-school, Core lỗi hoặc token bị thu hồi thì fail closed, bản NEEDS_REVIEW/FAILED giữ bản SUCCESS trước |
| `test_notes_bookmarks.py` | Ghi chú/bookmark chỉ owner, thu hồi che quote nhưng giữ chữ, kiểm Core một lần mỗi cặp nguồn, reader che nguồn khi có bookmark, mutation trong lớp ARCHIVED |
| `test_internal_contract.py` | Service key và scope, key chưa cấu hình fail closed, `active-grants` (lọc school, `TEACHER_LIBRARY`), `canonical` cần SUCCESS + checksum, health/readiness, storage path/symlink, hợp đồng HTTP với Core, Alembic PostgreSQL |
| `test_locate_and_outbox_relay.py` | Locate PDF/PPTX có kiểm grant, relay outbox gọi AI và retry khi lỗi |
| `test_canonical_projection_parity.py` | Parity chiếu Canonical với `services/rag` (kể cả `include_block`, heading bị giữ) |
| `test_packaging_contract.py` | Compose khởi động/cô lập, image chỉ copy `document` + `idp`, script init DB thu hồi quyền cross-schema |
| `scripts/verify_compose_e2e.py` | Kiểm end-to-end trên Compose sống (worker kill, Document stop, DB role) |
