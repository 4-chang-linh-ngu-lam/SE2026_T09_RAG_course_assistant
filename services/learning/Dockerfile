FROM python:3.12-slim AS builder
WORKDIR /build
COPY packages/service-auth/pyproject.toml ./packages/service-auth/pyproject.toml
COPY packages/service-auth/src ./packages/service-auth/src
COPY services/learning/pyproject.toml ./services/learning/pyproject.toml
COPY services/learning/app ./services/learning/app
RUN pip wheel --no-cache-dir --wheel-dir /wheels ./packages/service-auth ./services/learning

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MALLOC_ARENA_MAX=2
RUN groupadd --gid 10003 learning && useradd --uid 10003 --gid learning --no-create-home learning
RUN install -d -o learning -g learning /var/lib/learning-blobs
COPY --from=builder /wheels /tmp/wheels
RUN pip install --no-cache-dir --no-index /tmp/wheels/* && rm -rf /tmp/wheels
WORKDIR /srv
COPY services/learning/alembic.ini ./
COPY services/learning/migrations ./migrations
USER learning
EXPOSE 8003
CMD ["python", "-m", "app"]
