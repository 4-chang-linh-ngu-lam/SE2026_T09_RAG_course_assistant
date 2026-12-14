# Quy ước tổ chức mã nguồn AI Service (FOLDER_STRUCTURE)

**Trạng thái:** `IMPLEMENTED — CODE GROUNDED` · **Cập nhật:** `2026-11-22`  
**Tham chiếu phong cách:** [core/FOLDER_STRUCTURE.md](../core/FOLDER_STRUCTURE.md), [learning/FOLDER_STRUCTURE.md](../learning/FOLDER_STRUCTURE.md), [services/ai/README.md](../../../../services/ai/README.md).

---

## 1. Cây thư mục `services/ai/`

```text
services/ai/
├── pyproject.toml                       # FastAPI, Uvicorn, SQLAlchemy 2, Alembic, psycopg, httpx, PyJWT, numpy; extras [dev,rag]
├── alembic.ini                          # Trỏ tới migrations/
├── Dockerfile                           # Build context tại ./services để lấy kèm services/rag; UID 10002, read-only rootfs
├── Dockerfile.dockerignore
├── .env.example                         # Biến môi trường mẫu (không secret thật)
├── compose.yaml                         # Compose độc lập (migrate + ai + ai-worker)
├── API_CONTRACT.md                      # Đặc tả chi tiết request/response/error/DB schema của AI
├── README.md                            # Lệnh chạy local, Docker, env vars, kiểm thử & CI
├── migrations/
│   ├── env.py                           # Chỉ quản lý schema="ai" (version_table_schema="ai")
│   ├── script.py.mako
│   └── versions/
│       ├── 0001_initialize_ai_schema.py # tutor_configs, conversations, messages, indexed_document_versions, quiz_jobs, quiz_item_drafts, generation_provenance
│       ├── 0002_quiz_draft_slot_meta.py # slot_id, level, seed & metadata phục vụ regenerate theo slot
│       └── 0003_worker_recovery.py      # trạng thái dựng lại index, lượt chạy/số lần retry quiz, nhịp hoạt động Tutor cho worker
├── app/
│   ├── __init__.py
│   ├── __main__.py                      # Entry point `python -m app` (Uvicorn single worker, redaction logging)
│   ├── main.py                          # FastAPI lifespan (DB recovery, RagRuntime, httpx.AsyncClient, Core/Document/Learning clients, CORS)
│   ├── config.py                        # Settings (AI_DATABASE_URL, CORE_*, DOCUMENT_*, LEARNING_*, LLAMA_*, AI_INDEX_ROOT, worker settings)
│   ├── model_registry.py                # Tổng hợp ORM metadata cho Alembic autogenerate/check
│   ├── background_worker.py             # Thu hồi job treo; xử lý Document ingestion, quiz job QUEUED và export retry
│   ├── common/
│   │   ├── api.py                       # ApiServices dependency & ERROR_RESPONSES chuẩn
│   │   ├── auth.py                      # Bearer JWT + Core verify; Service JWT caller/scope cho Document ingestion
│   │   ├── class_access.py              # Kiểm tra quyền lớp qua Core access-check theo action
│   │   ├── db.py                        # Database engine & SessionLocal
│   │   ├── errors.py                    # AppError, ErrorEnvelope tiếng Việt, CorrelationMiddleware, UnexpectedErrorMiddleware
│   │   └── logging.py                   # Structured redaction logging
│   ├── integrations/
│   │   ├── http.py                      # Shared async request wrapper + service_headers + fail-closed 503
│   │   ├── core_client.py               # GET /users/me, /classes/{id}, /internal/v1/classes/{id}/access
│   │   ├── document_client.py           # DocumentPort + HttpDocumentClient (ActiveGrantsResponse & GrantSnapshot, locate) + LocalDevDocumentClient
│   │   └── learning_client.py           # LearningPort + HttpLearningClient (D6 active assessment lock, idempotent quiz import)
│   ├── modules/
│   │   ├── analytics_export/            # POST /internal/v1/classes/{id}/tutor/topic-summary (suppression < 5 học sinh)
│   │   ├── health/                      # GET /health/live, GET /health/ready
│   │   ├── indexing/                    # Durable ingestion submit/status, worker, index build và grant invalidation
│   │   ├── quiz/                        # Proposals P1, Jobs, Items, Review, Regenerate, Idempotent Export sang Learning
│   │   └── tutor/                       # Conversations, Messages SSE + Stop + StepSession + Masking, TutorConfig, explain-mistake & grade-hint nội bộ
│   └── runtime/
│       ├── executor.py                  # Bounded thread executor cho RAG/DB work
│       ├── models.py                    # GenerationProvenance ORM
│       ├── provenance.py                # Bộ lọc ghi vết ẩn danh
│       └── rag_runtime.py               # RagRuntime, llama slot scheduler (P0/P1/P2), encoder/corpus manager
└── tests/
    ├── conftest.py
    ├── test_document_client.py          # HttpDocumentClient ActiveGrantsResponse/GrantSnapshot/cross-school/duplicate fail-closed
    ├── test_http.py                     # API Tutor SSE, Stop, Quiz lifecycle & auth
    ├── test_learning_internal.py        # /internal/v1/explain-mistake & /assignment/grade-hint
    ├── test_policies.py                 # Quyền, che nguồn thu hồi, config version, privacy, analytics suppression
    ├── test_postgres.py                 # Alembic upgrade/check/downgrade + schema isolation (khi đặt AI_TEST_DATABASE_URL)
    ├── test_quiz_lifecycle_and_worker.py# Quiz proposals/jobs/review/regenerate/export & worker recovery
    └── test_tutor_advanced.py           # Multi-turn STEP_BY_STEP (ASK/CHECK/HINT/REVEAL) & retry_of_message_id
```

---

## 2. Quy tắc biên module & phụ thuộc Web

- **Engine và Service Auth chia sẻ:** `services/rag` cùng `packages/service-auth` được đóng gói cùng image AI (`services/ai/Dockerfile`, build context repository root); không thuộc quyền sửa tùy ý từ module web.
- **Không truy cập chéo SQL:** Mọi xác thực/quyền qua Core (`integrations/core_client.py`), quyền nguồn qua Document (`integrations/document_client.py`), khóa D6 & xuất câu hỏi qua Learning (`integrations/learning_client.py`).
- **Tích hợp phía Web (`apps/web/`):**
  - `src/lib/api/ai-operations.ts` + `src/lib/api/proxy.ts` + `app/api/ai/v1/[...path]/route.ts` (allowlist 15 operations, truyền thẳng SSE).
  - `src/lib/data/live-ai.ts` (`s.tutor`, `t.tutor`, `s.history`, quiz generator cho Practice & Assessment, trích dẫn trỏ thẳng `s.reader?page=...` và nhận `classHasSources` + `quickNotes` từ `live-document.ts` theo chế độ cô lập lỗi).
