# The portal in one image: FastAPI under uvicorn, no build step, no Node.
#
#   docker build -t northstar-portal .
#   docker run --rm -p 8000:8000 -e DATABASE_URL=sqlite+pysqlite:////data/northstar.db \
#     -e SAMSARA_WEBHOOK_SECRET=... -e JWT_SECRET=... -v portal-data:/data northstar-portal
#
# PostgreSQL is the production database; the SQLite default lets the image run on its own.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000

WORKDIR /app

# The package is installed from source, so pyproject.toml and backend/ arrive together; an
# editable-style reinstall is cheap and a half-copied package would not build at all.
COPY pyproject.toml ./
COPY backend ./backend
RUN pip install --upgrade pip setuptools && pip install ".[postgres]"

COPY demo-site ./demo-site

# The app writes evidence to the blob store and the retention archive; both live on the volume.
RUN useradd --create-home --uid 10001 portal \
 && mkdir -p /data/blobs /data/archive \
 && chown -R portal:portal /app /data
USER portal

ENV BLOB_STORE=local \
    BLOB_DIR=/data/blobs \
    ARCHIVE_DIR=/data/archive

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('PORT','8000'), timeout=3)"

# --proxy-headers: the load balancer terminates TLS, so the app must trust X-Forwarded-*.
CMD ["sh", "-c", "exec uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
