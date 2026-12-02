"""
Website Status Checker web GUI (FastAPI).

Run with ``wsc-web`` or ``uvicorn website_status_checker.web.main:app``.
Job state is kept in memory: run a single process (one worker).
"""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from website_status_checker.utils.logging_config import get_logger, setup_logging
from website_status_checker.web.api import health, metrics, process, results, sse, stats, upload
from website_status_checker.web.config import get_settings
from website_status_checker.web.middleware import setup_rate_limiting
from website_status_checker.web.middleware.logging import setup_request_logging
from website_status_checker.web.middleware.metrics import setup_metrics
from website_status_checker.web.middleware.security import SecurityHeadersMiddleware
from website_status_checker.web.services import get_services

settings = get_settings()
setup_logging(
    log_level=settings.log_level,
    log_format=settings.log_format,
    log_file=settings.log_file or None,
    enable_console=True,
)
logger = get_logger(__name__)

if settings.sentry_dsn:
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            environment=settings.sentry_environment or settings.env,
            release=settings.app_version,
        )
        logger.info("Sentry error reporting enabled")
    except ImportError:
        logger.warning("SENTRY_DSN is set but sentry-sdk is not installed (pip install 'website-status-checker[sentry]')")

if settings.is_production:
    for issue in settings.validate_production_config():
        logger.warning(issue)
    if any(issue.startswith("CRITICAL") for issue in settings.validate_production_config()):
        raise RuntimeError("Critical configuration issues must be fixed before production deployment")

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


async def cleanup_expired_jobs() -> None:
    """Delete jobs and files older than JOB_RETENTION_HOURS, every 10 minutes."""
    services = get_services()
    while True:
        try:
            await asyncio.sleep(600)
            for job_id in services.jobs.expired_jobs(settings.job_retention_hours):
                record = services.jobs.get_record(job_id)
                services.files.delete_job_files(job_id, record.upload_path if record else None)
                services.jobs.remove(job_id)
            await asyncio.to_thread(services.files.cleanup_old_files, settings.job_retention_hours)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - keep the cleanup loop alive
            logger.exception("Error while cleaning up old jobs")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting {settings.app_name} {settings.app_version} ({settings.env})")
    logger.info(
        f"Limits: {settings.max_urls_per_job} URLs/job, concurrency <= {settings.max_concurrency_per_job}, "
        f"{settings.max_concurrent_jobs} concurrent jobs, uploads <= {settings.max_upload_size_mb}MB"
    )
    services = get_services()
    services.files.ensure_directories()
    cleanup = asyncio.create_task(cleanup_expired_jobs())
    try:
        yield
    finally:
        cleanup.cancel()
        for task in services.jobs.running_tasks():
            task.cancel()
        await asyncio.gather(cleanup, *services.jobs.running_tasks(), return_exceptions=True)
        logger.info("Shutting down")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Check the HTTP status of the websites listed in a CSV, Excel or text file.",
    docs_url="/api/docs" if settings.docs_enabled else None,
    redoc_url="/api/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
    debug=settings.debug,
    lifespan=lifespan,
)

if settings.cors_origins:
    app.add_middleware(CORSMiddleware, **settings.get_cors_config())
setup_rate_limiting(app)
setup_request_logging(
    app,
    exclude_paths=["/health", "/metrics", "/static", "/api/sse"],
    log_request_body=False,
    log_response_body=False,
    enable_performance_logging=True,
    slow_request_threshold_ms=1000,
)
if settings.enable_metrics:
    setup_metrics(app, app_name=settings.app_name, app_version=settings.app_version, environment=settings.env)
if settings.enable_security_headers:
    app.add_middleware(SecurityHeadersMiddleware)


@app.middleware("http")
async def limit_upload_size(request: Request, call_next):
    """Reject oversized uploads from their Content-Length before reading the body."""
    if request.method == "POST" and request.url.path.startswith("/api/upload"):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                too_large = int(content_length) > settings.max_upload_size_bytes + 64 * 1024
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header"})
            if too_large:
                return JSONResponse(
                    status_code=413,
                    content={"detail": f"File too large. Maximum size is {settings.max_upload_size_mb}MB"},
                )
    return await call_next(request)


app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
app.include_router(health.router, tags=["health"])
app.include_router(upload.router, prefix="/api/upload", tags=["upload"])
app.include_router(process.router, prefix="/api/process", tags=["process"])
app.include_router(results.router, prefix="/api/results", tags=["results"])
app.include_router(stats.router, prefix="/api/stats", tags=["stats"])
app.include_router(sse.router, prefix="/api/sse", tags=["sse"])
if settings.enable_metrics:
    app.include_router(metrics.router, tags=["metrics"])


@app.get("/", include_in_schema=False)
async def index(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "version": settings.app_version,
            "docs_enabled": settings.docs_enabled,
            "max_upload_mb": settings.max_upload_size_mb,
            "max_urls": settings.max_urls_per_job,
            "max_concurrency": settings.max_concurrency_per_job,
            "max_timeout": settings.max_timeout_seconds,
            "max_retries": settings.max_retries,
        },
    )


if __name__ == "__main__":  # pragma: no cover
    from website_status_checker.web.server import main

    raise SystemExit(main())
