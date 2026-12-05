FROM python:3.12-slim AS builder
WORKDIR /build
COPY requirements-data.txt ./
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements-data.txt

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10002 rag && useradd --uid 10002 --gid rag --no-create-home rag
COPY --from=builder /wheels /tmp/wheels
RUN pip install --no-cache-dir --no-index /tmp/wheels/* && rm -rf /tmp/wheels
WORKDIR /srv
COPY migrations ./migrations
COPY __init__.py ./services/rag/__init__.py
COPY indexing ./services/rag/indexing
COPY ingestion ./services/rag/ingestion
COPY worker ./services/rag/worker
COPY contracts ./services/rag/contracts
COPY chunking ./services/rag/chunking
COPY storage ./services/rag/storage
COPY alembic.ini ./
USER rag
CMD ["python", "-m", "alembic", "upgrade", "head"]
