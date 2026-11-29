FROM python:3.12-slim AS builder
WORKDIR /build
COPY packages/service-auth ./packages/service-auth
COPY services/learning/pyproject.toml ./services/learning/pyproject.toml
COPY services/learning/src ./services/learning/src
COPY services/learning/migrations ./services/learning/migrations
COPY services/learning/alembic.ini ./services/learning/alembic.ini
RUN pip wheel --no-cache-dir --wheel-dir /wheels ./packages/service-auth ./services/learning

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10003 learning \
    && useradd --uid 10003 --gid learning --no-create-home learning
COPY --from=builder /wheels /tmp/wheels
RUN pip install --no-cache-dir --no-index /tmp/wheels/* && rm -rf /tmp/wheels
WORKDIR /srv/learning
COPY --from=builder /build/services/learning/migrations ./migrations
COPY --from=builder /build/services/learning/alembic.ini ./
USER learning
CMD ["python", "-m", "uvicorn", "learning_service.main:app", "--host", "0.0.0.0", "--port", "8200", "--workers", "1", "--no-proxy-headers"]
