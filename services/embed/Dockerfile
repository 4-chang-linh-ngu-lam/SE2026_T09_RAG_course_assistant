FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EMBED_MODEL=intfloat/multilingual-e5-large \
    EMBED_CACHE_DIR=/var/lib/lumi-embed-cache \
    EMBED_THREADS=4

WORKDIR /app

RUN pip install --no-cache-dir fastapi uvicorn[standard] fastembed

COPY app.py /app/app.py

RUN install -d -m 755 /var/lib/lumi-embed-cache

EXPOSE 8090

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8090", "--workers", "1"]
