# Lumi Learning Service (L0–L4)

Microservice độc lập quản lý **Practice Quiz**, **Official Assessment**, **Assignment**, **Grading & Grade Revisions**, **Appeals**, **Scoring Adjustments (M4)**, analytics/recommendations, **D6 Assessment Lock** cho AI Service và **Deadline Sync** sang Core Calendar.

Xem đặc tả kiến trúc tại [DESIGN.md](../../docs/architect/microservices-v1/learning/DESIGN.md) và [API_CONTRACT.md](../../docs/architect/microservices-v1/learning/API_CONTRACT.md).

## Chạy trong workspace

```powershell
cd services/learning
python -m pip install -e "../../packages/service-auth"
python -m pip install -e ".[dev]"
python -m alembic upgrade head
python -m app
```

Cloud Run dùng `LEARNING_CORE_API_URL`, `LEARNING_CLOUD_RUN_IAM_AUTH_ENABLED=true`
và `LEARNING_SERVICE_JWT_*` để gọi Core. User JWT được Core xác minh qua
`GET /api/v1/users/me`; Learning không cần bản sao `CORE_JWT_SECRET`. Local tests
có thể cấp `CORE_JWT_SECRET` và `CORE_SERVICE_KEY` để kiểm tra adapter giả lập.

AI gọi `POST /internal/v1/assessment-policy/check` bằng Service JWT với
`aud=learning`, scope `learning:assessment-policy:check`, caller `ai`. D6 chỉ chặn
Tutor khi tồn tại attempt official `IN_PROGRESS` chưa hết hạn đúng trong lớp yêu
cầu; quyết định dùng đồng hồ server và không thay thế Core class authorization.

Chạy worker nền (auto-submit sweeper + outbox deadline/notification dispatcher):

```powershell
python -m app.background_worker
```

## Chạy container

```powershell
docker compose -f services/learning/compose.yaml up --build
```

## Kiểm thử

Từ `services/learning`, thêm thư mục `services` vào đường dẫn import để chạy cả các bài kiểm thử tích hợp với AI và RAG.

```powershell
$env:PYTHONPATH = (Resolve-Path ..).Path
python -m pytest -q
```

Đặt `LEARNING_TEST_DATABASE_URL` trỏ tới PostgreSQL 16 test DB riêng để chạy thêm bộ test Alembic upgrade/check/downgrade & isolation trên schema `learning`.
