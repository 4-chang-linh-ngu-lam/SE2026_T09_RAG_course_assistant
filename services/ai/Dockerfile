FROM python:3.12-slim AS builder
WORKDIR /build
COPY packages/service-auth ./service-auth
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /wheels ./service-auth \
    && pip install --no-cache-dir ./service-auth
COPY services/ai/pyproject.toml ./
COPY services/ai/app ./app
RUN pip wheel --no-cache-dir --find-links /wheels --wheel-dir /wheels ".[rag,cloudrun]"

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/srv:/srv/rag
RUN groupadd --gid 10002 ai && useradd --uid 10002 --gid ai --no-create-home ai \
    && install -d -m 750 -o ai -g ai /var/lib/lumi-ai-index
COPY --from=builder /wheels /tmp/wheels
RUN pip install --no-cache-dir --no-index /tmp/wheels/* && rm -rf /tmp/wheels
WORKDIR /srv
COPY services/ai/alembic.ini ./
COPY services/ai/migrations ./migrations
COPY services/rag ./rag
RUN python -c "import idp.ingest"
USER ai
EXPOSE 8001
CMD ["python", "-m", "app"]
