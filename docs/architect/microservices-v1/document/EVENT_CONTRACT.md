# Document Service — Hợp đồng sự kiện (EVENT_CONTRACT)

**Trạng thái:** `IMPLEMENTED — CODE GROUNDED` · **Cập nhật:** `2026-11-29` · **Mốc code:** `3d8663e^` (`app/common/outbox.py`, `app/worker.py`, `library/service.py`, `grants/service.py`, `versions/service.py`).
Thay thế bản "Document events v1 — TASK-017" (2026-10-23). Bản đó dùng `document.version.ready.v1`, `document.source.deleted.v1` và intake Core.Notification, nhưng code **không** triển khai các phần đó.

---

## 1. Transactional outbox

- Sự kiện được ghi vào `document.outbox_events` **trong cùng transaction** với thay đổi nghiệp vụ (`record_outbox_event`). Không có sự kiện "ma" khi transaction rollback, và không mất sự kiện khi đã commit.
- Không broker. Worker Document relay bằng `SELECT … FOR UPDATE SKIP LOCKED LIMIT 1`, theo thứ tự `(available_at, id)`.
- **At-least-once.** Thành công thì đặt `published_at`. Lỗi thì `attempts += 1`, `last_error_code = "OUTBOX_PUBLISH_FAILED"`, `available_at = now + min(300, 2^min(attempts, 9))` giây. Retry không giới hạn số lần. Vận hành theo dõi qua `attempts` và `last_error_code`.
- Consumer phải **idempotent** và **đọc lại trạng thái hiện hành** (grant, serving version) thay vì tin payload. Sự kiện đến muộn hoặc lệch thứ tự không được phép mở lại quyền đã thu hồi.

### 1.1 Cột của bảng

| Cột | Ý nghĩa |
|---|---|
| `id` | `event_id` (UUID), cũng nằm trong `payload_json.event_id` |
| `schema_version` | `1` |
| `event_type` | Xem §2 |
| `aggregate_id`, `aggregate_version` | Đối tượng gốc và phiên bản của nó (xem từng loại) |
| `payload_json` | Chỉ ID, cờ, hash, thời gian. **Không** tên file, tiêu đề, nội dung, quote, email, token. |

## 2. Loại sự kiện

| `event_type` | Phát khi | `aggregate_id` / `aggregate_version` | `payload_json` |
|---|---|---|---|
| `document.version.published` | Worker hoàn tất bản `SUCCESS` (`AUTO_PUBLISHED`), hoặc owner `accept` bản `NEEDS_REVIEW` (`OWNER_ACCEPTED`) | `document_id` / `version_number` | `{event_id, schema_version, school_id, document_id, version_id, version_number, canonical_schema_version, canonical_sha256, acceptance_mode, published_at}` |
| `document.grant.changed` | Chia sẻ mới hoặc kích hoạt lại (`is_active=true`), thu hồi (`is_active=false`). Grant đã active thì không phát lại. | `class_id` / `1` | `{event_id, schema_version, school_id, class_id, document_id, is_active, changed_at}` |
| `document.deleted` | Owner soft delete tài liệu (thu hồi mọi grant cùng lúc) | `document_id` / `version_number` mới nhất | `{event_id, schema_version, school_id, document_id, revoked_class_ids: [uuid], deleted_at}` |

`document.grant.changed` dùng `aggregate_id = class_id` và `aggregate_version = 1` cố định. Sự kiện này chỉ **làm mất hiệu lực snapshot của lớp**. Consumer phải gọi lại `active-grants` để có tập hiện hành, không suy ra thứ tự từ `aggregate_version`. Khi xóa tài liệu, Document **không** phát thêm `grant.changed` cho từng lớp. `revoked_class_ids` nằm trong `document.deleted`.

Thất bại xử lý (`FAILED`) và trạng thái `NEEDS_REVIEW` **không** phát sự kiện.

## 3. Ánh xạ sang AI (publisher HTTP)

Bật khi cấu hình `AI_API_URL` + `AI_INTERNAL_SERVICE_SECRET`. Nếu không, publisher log `{event_id, event_type, aggregate_id, aggregate_version}`; sự kiện **AI cần** (ba dòng có gọi AI ở bảng dưới) được giữ ở outbox với `last_error_code = OUTBOX_CONSUMER_UNCONFIGURED` và retry theo backoff, để worker được cấu hình AI sau đó gửi bù. Sự kiện còn lại được đánh dấu đã publish. Trước đây mọi sự kiện đều bị đánh dấu đã publish, nên phiên bản công bố khi chưa có AI không bao giờ được đánh chỉ mục.

| Sự kiện | Gọi AI | Body |
|---|---|---|
| `document.version.published` | `POST {AI_API_URL}/internal/v1/document-versions/{version_id}/index/build` | `{document_id, canonical_sha256}` |
| `document.grant.changed` với `is_active=false` | Với **mỗi** phiên bản `SUCCESS` của tài liệu: `POST …/document-versions/{vid}/grant-invalidation` | — |
| `document.deleted` | Hiện hành: gọi `…/grant-invalidation`. Theo [ADR-002](../ADR-002.md) *(Planned Phase 1)*: với mọi phiên bản `SUCCESS` của tài liệu, chuyển sang gọi `POST {AI_API_URL}/internal/v1/document-versions/{vid}/index/delete` | — |
| `document.grant.changed` với `is_active=true` | Không gọi. AI đọc `active-grants` ở lượt tiếp theo. | — |

Header: `X-Service-Key: <AI_INTERNAL_SERVICE_SECRET>`, `X-Correlation-ID: <event_id>`. Timeout `AI_CLIENT_TIMEOUT_SECONDS` (15 s), không follow redirect, `trust_env=False`. Response khác `2xx` được tính là lỗi và sự kiện sẽ được retry với backoff.

Phía AI (xem [AI DESIGN §3](../ai/DESIGN.md)): `index/build` chỉ ghi yêu cầu build rồi trả `202` ngay; ai-worker tải `/canonical` và dựng corpus mới theo nội dung (idempotent nếu nội dung và corpus tương thích không đổi). Trước đây AI build ngay trong request: sách dày quá timeout, Document gửi lại và AI build trùng. `grant-invalidation` bỏ cache bản ghi canonical và retriever của phiên bản đó. Dù sự kiện có tới hay chưa, AI vẫn **kiểm lại grant qua `active-grants` trước mỗi lượt truy hồi và trước khi phát trích dẫn**. Sự kiện chỉ để tối ưu, không phải nguồn quyền.

## 4. Bất biến

1. Thu hồi grant hoặc xóa tài liệu có hiệu lực **ngay khi transaction commit**. API reader, download, internal và locate từ chối ngay, không chờ relay.
2. Job xử lý cũ (lease đã bị claim lại) không thể publish: `_finish_version` kiểm lease và `attempt` dưới khóa.
3. Payload không chứa nội dung tài liệu hay dữ liệu cá nhân ngoài ID.
4. Một `event_id` giữ nguyên qua mọi lần retry.

## 5. Chưa có / cần hợp đồng trước khi làm

- Intake Core.Notification (thông báo học sinh khi có tài liệu mới hoặc bị thu hồi).
- Consumer cho Learning hoặc Learner Intelligence.
- Đánh phiên bản `aggregate_version` cho grant (revision) để consumer khử trùng theo thứ tự.
- Chính sách dọn bảng outbox đã publish (retention chưa đặc tả).
- **ADR-002 (Planned Phase 1):** tách endpoint nhận `document.deleted` trên AI thành `POST /internal/v1/document-versions/{vid}/index/delete` (idempotent, kích hoạt đánh dấu `DELETED` + dọn Qdrant/S3 sau grace period).
