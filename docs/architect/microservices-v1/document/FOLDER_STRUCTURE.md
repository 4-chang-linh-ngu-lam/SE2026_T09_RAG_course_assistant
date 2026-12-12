# Quy ước tổ chức mã nguồn Document Service (FOLDER_STRUCTURE)

**Trạng thái:** `IMPLEMENTED — CODE GROUNDED` · **Cập nhật:** `2026-11-29` · **Mốc code:** `3d8663e^`. Nhánh `feat/rag-ai-core-web` tạm bỏ `services/document` ở `3d8663e`.
**Tham chiếu phong cách:** [core/FOLDER_STRUCTURE.md](../core/FOLDER_STRUCTURE.md), [ai/FOLDER_STRUCTURE.md](../ai/FOLDER_STRUCTURE.md).

---

## 1. Cây thư mục `services/document/`

```text
services/document/
├── pyproject.toml                    # FastAPI, SQLAlchemy 2, Alembic, psycopg, httpx, pydantic-settings, PyMuPDF, defusedxml, OpenCV, pandoc; extras [dev]
├── alembic.ini                       # Trỏ tới migrations/
├── Dockerfile                        # Build từ gốc repo; copy services/document + services/rag/idp → /srv/idp; user `document`; cổng 8001
├── Dockerfile.dockerignore
├── README.md                         # Lệnh chạy, biến môi trường IDP/worker, kiểm Compose e2e
├── docker/
│   ├── init-document-db.sh           # Tạo role/schema `document`, thu hồi quyền cross-schema (LF)
│   ├── ocr-tunnel.Dockerfile         # Sidecar SSH tunnel tới GPU OCR từ xa
│   └── ocr-tunnel-entrypoint.sh
├── migrations/
│   ├── env.py                        # Chỉ quản lý schema="document"
│   ├── script.py.mako
│   └── versions/
│       └── 0001_initialize_document_schema.py  # documents, document_versions, class_document_grants, source_bound_notes, document_bookmarks, outbox_events, audit_events
├── scripts/
│   └── verify_compose_e2e.py         # Kiểm end-to-end trên stack Compose dùng một lần
├── app/
│   ├── __init__.py
│   ├── main.py                       # create_app(): CORS, error handlers, routes
│   ├── bootstrap.py                  # register_routes: health, library, versions, grants, notes, internal
│   ├── model_registry.py             # Import ORM models cho Alembic
│   ├── worker.py                     # python -m app.worker [--once] [--poll-seconds]: xử lý version + relay outbox → AI
│   ├── common/
│   │   ├── config.py                 # Settings: DATABASE_URL, CORE_*, INTERNAL_SERVICE_SECRET, DOCUMENT_*, IDP_*, AI_*, CORS_ORIGINS
│   │   ├── auth.py                   # Bearer → Core introspect; Lecturer; X-Service-Key → scopes
│   │   ├── core_client.py            # HttpCoreClient: introspect, class access; class_access/require_class_access (fail closed 503)
│   │   ├── db.py                     # Engine, SessionLocal, transaction(), schema `document` (SQLite schema-translate cho test)
│   │   ├── storage.py                # LocalVolumeStorage (fsync + atomic rename + SHA-256), staged_upload
│   │   ├── outbox.py                 # OutboxEvent ORM, record_outbox_event
│   │   ├── audit.py                  # AuditEvent ORM, AuditMetadata (chỉ ID/số đếm)
│   │   ├── errors.py                 # AppError, envelope lỗi tiếng Việt, X-Correlation-ID
│   │   ├── pagination.py             # Cursor base64url 22 ký tự, limit 1..100
│   │   └── types.py                  # DocumentFormat, ProcessingStatus, AcceptanceMode
│   └── modules/
│       ├── health/router.py          # /health/live, /health/ready (DB + quyền schema + volume)
│       ├── library/                  # Thư viện giáo viên
│       │   ├── models.py             # Document
│       │   ├── repository.py
│       │   ├── public.py             # require_owned_document, find_document, live_documents … (interface cho module khác)
│       │   ├── validation.py         # Kiểm upload: đuôi, chữ ký, PDF, ZIP/Office, TXT/MD
│       │   ├── schemas.py
│       │   ├── service.py            # policy, list, create, update, delete (+ outbox document.deleted)
│       │   └── router.py             # /api/v1/documents
│       ├── versions/                 # Phiên bản + xử lý IDP
│       │   ├── models.py             # DocumentVersion
│       │   ├── repository.py         # get_serving_version, claim/expired queries
│       │   ├── public.py             # select_viewing_version, open_original, process_next_version, probe_idp_runtime
│       │   ├── processing.py         # Claim lease, chạy runner, lưu Canonical, outbox document.version.published
│       │   ├── idp_runner.py         # Gọi idp.ingest.ingest_file; map kết quả → SUCCESS/NEEDS_REVIEW/FAILED
│       │   ├── schemas.py            # DocumentVersionDTO, ReaderPage/Outline
│       │   ├── service.py            # upload_version, accept, retry, reader projection, locate_spans_in_canonical
│       │   └── router.py             # /api/v1/documents/{id}/versions
│       ├── grants/                   # Chia sẻ theo lớp + internal API
│       │   ├── models.py             # ClassDocumentGrant
│       │   ├── repository.py
│       │   ├── public.py             # require_live_source, is_source_accessible, deactivate_document_grants
│       │   ├── schemas.py            # Grant, Reader, ActiveGrants, Locate DTOs
│       │   ├── service.py            # grant/revoke (+ outbox), class list, reader, active_grants, canonical, locate
│       │   └── router.py             # /api/v1/classes/{id}/documents + /internal/v1/*
│       └── notes/                    # Ghi chú và bookmark gắn nguồn
│           ├── models.py             # SourceBoundNote, DocumentBookmark
│           ├── repository.py
│           ├── public.py             # note_dto (che quote), reader_notes, bookmark_version
│           ├── schemas.py
│           ├── service.py
│           └── router.py             # /api/v1/users/me/notes|bookmarks, /classes/{id}/notes, /notes/{id}, bookmarks/toggle
└── tests/
    ├── conftest.py                   # SQLite tạm hoặc TEST_DATABASE_URL (PostgreSQL 16), FakeCore, storage tạm
    ├── test_policy_and_upload.py
    ├── test_versions_idp_review.py
    ├── test_grants_and_access.py
    ├── test_notes_bookmarks.py
    ├── test_internal_contract.py
    ├── test_locate_and_outbox_relay.py
    ├── test_canonical_projection_parity.py
    └── test_packaging_contract.py
```

## 2. Quy tắc biên module

- Mỗi module (`library`, `versions`, `grants`, `notes`) chỉ cho module khác dùng **`public.py`**. Không import `repository.py` hay `models.py` của module khác để truy vấn trực tiếp (Quy tắc 1 AGENTS).
- Router chỉ gọi `service.py` của module mình. Kiểm quyền Core đặt ở service, trong transaction khi có ghi.
- Mọi thay đổi trạng thái phát sự kiện thì gọi `record_outbox_event` trong **cùng** `transaction(session)`.
- Không import code AI (`services/ai`) hay pipeline RAG ngoài `idp` (test `test_document_app_does_not_import_ai_pipeline_modules`).
- Không SQL hay FK vào schema `core`, `ai`, `learning`. Mọi quyền đi qua `common/core_client.py`.

## 3. Phụ thuộc phía Web

- `apps/web/src/lib/api/operations.ts`: 20 operation Document (`documentPolicy`, `documents`, `createDocument`, …, `toggleClassBookmark`) với allowlist query param.
- `apps/web/src/lib/api/proxy.ts`: định tuyến theo operation tới upstream `document`. Upstream chưa cấu hình thì `503 CONFIGURATION_ERROR` ("Dịch vụ tài liệu chưa sẵn sàng."). Không forward cookie hay service key.
