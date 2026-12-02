"""Health check endpoints."""

import time
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, Response, status
from pydantic import BaseModel

from website_status_checker.web.config import get_settings
from website_status_checker.web.services import get_services

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None

router = APIRouter()
app_start_time = time.time()


class HealthResponse(BaseModel):
    status: str
    version: str
    environment: str
    uptime_seconds: float
    checks: Dict[str, Any]


def check_directory(path: Path) -> str:
    """'ok' if the directory exists (or can be created) and is writable."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".health_check"
        probe.touch()
        probe.unlink()
        return "ok"
    except OSError as exc:
        return f"error: {exc}"


def _checks() -> Dict[str, str]:
    files = get_services().files
    return {"api": "ok", "uploads_dir": check_directory(files.upload_dir), "exports_dir": check_directory(files.export_dir)}


@router.get("/health", response_model=HealthResponse)
async def health_check():
    """Overall health: 'healthy' when the data directories are writable."""
    settings = get_settings()
    checks = _checks()
    return HealthResponse(
        status="healthy" if all(v == "ok" for v in checks.values()) else "degraded",
        version=settings.app_version,
        environment=settings.env,
        uptime_seconds=round(time.time() - app_start_time, 1),
        checks=checks,
    )


@router.get("/health/ready")
async def readiness_check(response: Response):
    """200 when the app can accept jobs, 503 otherwise."""
    checks = _checks()
    if all(v == "ok" for v in checks.values()):
        return {"status": "ready"}
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "not_ready", "checks": checks}


@router.get("/health/live")
async def liveness_check():
    """200 while the process is running."""
    return {"status": "alive"}


@router.get("/health/detailed")
async def detailed_health_check():
    """Health plus job counts and process resource usage (not available in production)."""
    settings = get_settings()
    if settings.is_production:
        return Response(status_code=404)
    services = get_services()
    details: Dict[str, Any] = {
        "status": "healthy" if all(v == "ok" for v in _checks().values()) else "degraded",
        "version": settings.app_version,
        "uptime_seconds": round(time.time() - app_start_time, 1),
        "jobs": {"tracked": len(services.jobs), "running": services.jobs.running_count()},
        "limits": {
            "max_upload_size_mb": settings.max_upload_size_mb,
            "max_urls_per_job": settings.max_urls_per_job,
            "max_concurrency_per_job": settings.max_concurrency_per_job,
            "max_concurrent_jobs": settings.max_concurrent_jobs,
        },
    }
    if psutil is not None:
        process = psutil.Process()
        details["process"] = {
            "memory_rss_mb": round(process.memory_info().rss / 1024 / 1024, 1),
            "cpu_percent": psutil.cpu_percent(interval=None),
        }
    return details
