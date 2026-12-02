# Website Status Checker web GUI
#
#   docker build -t website-status-checker .
#   docker run --rm -p 8000:8000 website-status-checker
#
# The app keeps job state in memory, so it runs as a single uvicorn worker.

# --- build the wheel -------------------------------------------------------
FROM python:3.12-slim AS build

WORKDIR /src
COPY pyproject.toml README.md LICENSE MANIFEST.in ./
COPY src ./src
RUN pip install --no-cache-dir build \
    && python -m build --wheel --outdir /dist

# --- runtime ---------------------------------------------------------------
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ENV=production \
    HOST=0.0.0.0 \
    PORT=8000 \
    UPLOAD_DIR=/data/uploads \
    EXPORT_DIR=/data/exports \
    LOG_FORMAT=json

COPY --from=build /dist/ /tmp/dist/
RUN pip install "$(ls /tmp/dist/*.whl)[web]" \
    && rm -rf /tmp/dist \
    && useradd --create-home --uid 10001 app \
    && mkdir -p /data/uploads /data/exports \
    && chown -R app:app /data

USER app
WORKDIR /home/app
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health/live' % os.environ.get('PORT', '8000'), timeout=4)" || exit 1

# PORT is honoured so platforms that assign one (e.g. Render) work unchanged.
CMD ["sh", "-c", "exec uvicorn website_status_checker.web.main:app --host \"$HOST\" --port \"$PORT\" --workers 1 --no-server-header --no-access-log"]
