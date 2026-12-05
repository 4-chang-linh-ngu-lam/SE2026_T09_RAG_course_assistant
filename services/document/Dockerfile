FROM python:3.12-slim AS builder
WORKDIR /build
COPY services/document/requirements-data.txt ./
RUN pip wheel --no-cache-dir --wheel-dir /wheels -r requirements-data.txt

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --gid 10003 document && useradd --uid 10003 --gid document --no-create-home document
COPY --from=builder /wheels /tmp/wheels
RUN pip install --no-cache-dir --no-index /tmp/wheels/* && rm -rf /tmp/wheels
WORKDIR /srv
COPY services/document/migrations ./migrations
COPY services/document/__init__.py ./services/document/__init__.py
COPY services/document/metadata.py ./services/document/metadata.py
COPY services/rag/__init__.py ./services/rag/__init__.py
COPY services/rag/worker ./services/rag/worker
COPY services/document/alembic.ini ./
USER document
CMD ["python", "-m", "alembic", "upgrade", "head"]
