"""
Prometheus metrics for the web GUI.

HTTP metrics are collected by middleware; job metrics are recorded by the
processor service (URLs checked by status, jobs by outcome, running jobs).
"""

import re
import time
from typing import Callable, Iterable, List, Optional

from fastapi import Request, Response
from prometheus_client import Counter, Gauge, Histogram, Info
from starlette.middleware.base import BaseHTTPMiddleware

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is part of the web extra
    psutil = None

# HTTP
http_requests_total = Counter("http_requests_total", "Total HTTP requests", ["method", "endpoint", "status_code"])
http_request_duration_seconds = Histogram(
    "http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "endpoint"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
http_requests_in_progress = Gauge("http_requests_in_progress", "HTTP requests in progress", ["method", "endpoint"])

# Application
app_info = Info("app", "Application information")
urls_checked_total = Counter("urls_checked_total", "URLs checked by web jobs", ["status_result"])
batch_processing_total = Counter("batch_processing_total", "Finished web jobs", ["status"])
batch_processing_duration_seconds = Histogram(
    "batch_processing_duration_seconds",
    "Duration of web jobs in seconds",
    buckets=(1, 5, 15, 30, 60, 120, 300, 600, 1800, 3600),
)
active_jobs = Gauge("active_jobs", "Jobs currently running")
file_uploads_total = Counter("file_uploads_total", "File uploads", ["status", "file_type"])

# Process / system
system_cpu_usage = Gauge("system_cpu_usage_percent", "System CPU usage percentage")
system_memory_usage = Gauge("system_memory_usage_bytes", "System memory usage in bytes")
process_memory_usage = Gauge("process_memory_usage_bytes", "Process resident memory in bytes")

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)


def normalize_endpoint(path: str) -> str:
    """Collapse job IDs so metric labels stay low-cardinality."""
    return re.sub(r"/\d+", "/{id}", _UUID.sub("{job_id}", path))


class PrometheusMetricsMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, exclude_paths: Optional[List[str]] = None):
        super().__init__(app)
        self.exclude_paths = exclude_paths or ["/metrics", "/health/live", "/static"]

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        path = request.url.path
        if any(path.startswith(prefix) for prefix in self.exclude_paths):
            return await call_next(request)
        method = request.method
        endpoint = normalize_endpoint(path)
        http_requests_in_progress.labels(method=method, endpoint=endpoint).inc()
        start = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            http_requests_total.labels(method=method, endpoint=endpoint, status_code=status_code).inc()
            http_request_duration_seconds.labels(method=method, endpoint=endpoint).observe(time.perf_counter() - start)
            http_requests_in_progress.labels(method=method, endpoint=endpoint).dec()


def update_system_metrics() -> None:
    """Refresh CPU and memory gauges without blocking (interval=None)."""
    if psutil is None:
        return
    try:
        system_cpu_usage.set(psutil.cpu_percent(interval=None))
        system_memory_usage.set(psutil.virtual_memory().used)
        process_memory_usage.set(psutil.Process().memory_info().rss)
    except Exception:  # pragma: no cover - platform specific
        pass


def record_results(results: Iterable) -> None:
    """Count checked URLs by status."""
    counts: dict = {}
    for result in results:
        status = result.status_result.value
        counts[status] = counts.get(status, 0) + 1
    for status, count in counts.items():
        urls_checked_total.labels(status_result=status).inc(count)


def setup_metrics(app, app_name: str, app_version: str, environment: str) -> None:
    app_info.info({"name": app_name, "version": app_version, "environment": environment})
    app.add_middleware(PrometheusMetricsMiddleware, exclude_paths=["/metrics", "/health/live", "/static"])
    update_system_metrics()
