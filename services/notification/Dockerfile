FROM python:3.12-slim AS builder
WORKDIR /build
COPY packages/service-auth ./packages/service-auth
COPY services/notification/pyproject.toml ./services/notification/pyproject.toml
COPY services/notification/src ./services/notification/src
COPY services/notification/migrations ./services/notification/migrations
COPY services/notification/alembic.ini ./services/notification/alembic.ini
RUN pip wheel --no-cache-dir --wheel-dir /wheels ./packages/service-auth ./services/notification

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10004 notification \
    && useradd --uid 10004 --gid notification --no-create-home notification
COPY --from=builder /wheels /tmp/wheels
RUN pip install --no-cache-dir --no-index /tmp/wheels/* && rm -rf /tmp/wheels
WORKDIR /srv/notification
COPY --from=builder /build/services/notification/migrations ./migrations
COPY --from=builder /build/services/notification/alembic.ini ./
USER notification
CMD ["python", "-m", "uvicorn", "notification_service.main:app", "--host", "0.0.0.0", "--port", "8300", "--workers", "1", "--no-proxy-headers"]
