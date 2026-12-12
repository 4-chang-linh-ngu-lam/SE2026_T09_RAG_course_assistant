# Quy ước tổ chức mã nguồn Learning Service (FOLDER_STRUCTURE)

**Trạng thái:** `IMPLEMENTED L0–L4 — CODE GROUNDED` · **Cập nhật:** `2026-11-29` · **Mốc code:** `feat/rag-tutor-p1-p4-and-split-ux@98b88d3`.
**Tham chiếu phong cách:** [core/FOLDER_STRUCTURE.md](../core/FOLDER_STRUCTURE.md), [ai/FOLDER_STRUCTURE.md](../ai/FOLDER_STRUCTURE.md), [document/FOLDER_STRUCTURE.md](../document/FOLDER_STRUCTURE.md).

---

## 1. Cây thư mục `services/learning/`

```text
services/learning/
├── pyproject.toml                       # FastAPI, Uvicorn, SQLAlchemy 2, Alembic, psycopg, httpx, PyJWT, pydantic-settings; extras [dev]
├── alembic.ini
├── Dockerfile                           # Image rag-course-learning, cổng 8003
├── .dockerignore
├── .env.example                         # Biến mẫu (không secret thật)
├── compose.yaml                         # migrate + learning (127.0.0.1:${LEARNING_PORT:-8003}) + learning-worker
├── README.md
├── migrations/
│   ├── env.py                           # Chỉ quản lý schema "learning"
│   ├── script.py.mako
│   └── versions/
│       ├── 0001_initialize_learning_schema.py   # idempotency, outbox, audit, question_items, activities, activity_versions, practice_*
│       ├── 0002_assessment_attempts.py          # assessment_attempts (index D6 + sweeper), attempt_answers
│       ├── 0003_assignments_uploads.py          # activity_audience, due_overrides, assignment_uploads, assignment_submissions
│       └── 0004_grades_appeals_adjustments.py   # grades, scoring_adjustments, grade_revisions, appeals
├── app/
│   ├── __main__.py                      # python -m app (Uvicorn, log redaction)
│   ├── main.py                          # Lifespan: DB, httpx client, Core/AI/Document clients, BlobStore, CORS, routers
│   ├── config.py                        # Settings: LEARNING_*, CORE_*, AI_*, DOCUMENT_*, BLOB_STORAGE_DIR, sweeper, transfer policy
│   ├── model_registry.py                # Gom metadata ORM cho Alembic
│   ├── background_worker.py             # Sweeper auto-submit, relay deadline/notification → Core, dọn upload hết hạn
│   ├── common/
│   │   ├── auth.py                      # Verify JWT HS256 + Core /users/me; X-Service-Key (internal, analytics)
│   │   ├── access.py                    # require_active_teacher / primary / class_teacher_read / active_student / own_history / grade_submitted_work / admin_reason
│   │   ├── routes.py                    # school_scope, access_args, get_grants, check_operation_header
│   │   ├── db.py                        # Engine, SessionLocal, write_transaction, utcnow
│   │   ├── idempotency.py               # payload_sha256, lookup/store idempotency_records
│   │   ├── outbox.py                    # OutboxEvent, record_outbox_event, record_learning_notification
│   │   ├── audit.py                     # AuditEvent, ADMIN_REASON_CODES
│   │   ├── errors.py                    # AppError, envelope lỗi tiếng Việt, correlation middleware
│   │   ├── logging.py                   # Log theo danh sách sự kiện cố định (không nội dung bài làm)
│   │   └── pagination.py
│   ├── integrations/
│   │   ├── http.py                      # Wrapper request, header dịch vụ, fail closed
│   │   ├── core_client.py               # verify_session, get_class, check_access, upsert_learning_deadline, publish_learning_notification
│   │   ├── document_client.py           # active_grants (+ owner_user_id), optional_grants, LocalDev client
│   │   └── ai_client.py                 # explain_mistake, grade_hint (fallback khi AI_MODE=disabled/lỗi)
│   ├── storage/
│   │   └── blob_store.py                # BlobStore protocol, LocalFsBlobStore, validate_upload (đuôi ↔ MIME ↔ magic bytes)
│   └── modules/
│       ├── health/router.py             # /health/live, /health/ready
│       ├── bank/                        # Lõi dùng chung: models (QuestionItem, Activity, ActivityVersion, Audience, DueOverride),
│       │   ├── activities.py            #   tạo activity/version, record_deadline, record_publication
│       │   ├── grading_engine.py        #   chấm 4 loại câu, strip_answer_keys, mask nguồn, chuẩn hóa câu AI
│       │   └── service.py               #   import_quiz_item idempotent
│       ├── practice/                    # L1: soạn, duyệt, publish, làm bài, check, explain-mistake, finish
│       ├── assessment/                  # L2: draft, propose/decision, attempt, ACK answers, submit/reconcile, sweeper, D6 active_lock
│       ├── assignment/                  # L3: draft/publish, recipients, due-overrides, uploads, submissions, files, grade, grade-hint
│       ├── grading/                     # L4: hàng chờ chấm, chấm Assessment, release-results, revisions, scoring adjustments, confirmed_grades
│       ├── appeals/                     # L4: tạo/giải quyết phúc khảo, lịch sử kết quả
│       └── internal/                    # /internal/v1: assessment-lock, quiz-items/import, grades/confirmed
└── tests/
    ├── conftest.py                      # FakeCore/FakeAi/FakeDocument, DB tạm; LEARNING_TEST_DATABASE_URL cho PostgreSQL
    ├── test_health_and_auth.py
    ├── test_l1_practice.py
    ├── test_l2_assessment.py
    ├── test_l2_qas03_concurrency.py
    ├── test_l3_assignment.py
    ├── test_l4_grading_appeals.py
    ├── test_teacher_reads.py
    ├── test_authoring_hardening.py
    └── test_cross_service_wire.py
```

Mỗi module nghiệp vụ có `models.py`, `schemas.py`, `service.py`, `router.py`. Riêng `bank/` không có router: đây là lõi dùng chung cho các module còn lại.

## 2. Quy tắc biên module

- Router chỉ kiểm quyền (qua `common/access.py`) và gọi `service.py` của module mình. Logic nghiệp vụ và transaction nằm trong service.
- `bank/` là lớp dùng chung cho nội dung, phiên bản và chấm điểm. `practice`, `assessment`, `assignment` và `grading` dùng `bank.activities` và `bank.grading_engine`, không tự định nghĩa lại.
- `grading` gọi `assessment` và `appeals` qua hàm service công khai (`attempt_version`, `lock_activity_attempts`, `mark_proposed`, …). Không truy vấn trực tiếp bảng của module khác.
- Thay đổi trạng thái cần thông báo hoặc đồng bộ thì gọi `record_outbox_event` / `record_learning_notification` **trong cùng** `write_transaction`.
- Không SQL hay FK vào schema `core`, `document`, `ai`. Mọi quyền đi qua `integrations/core_client.py`.

## 3. Phụ thuộc phía Web

- `apps/web/src/lib/api/learning-operations.ts`: định nghĩa operation Learning (practices, assessments, assignments, submissions).
- BFF tách miền `/api/learning/v1/*` → Learning `/api/v1/*`, cô lập lỗi với Core, Document và AI (QAS-01).
