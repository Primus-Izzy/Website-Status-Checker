"""
Per-client rate limiting (slowapi, in-memory storage).

The client is identified by IP address. ``X-Forwarded-For`` is only trusted
when ``TRUSTED_PROXY_HOPS`` says how many reverse proxies sit in front of
the app; the old code took the first address of that header, which any
client can set, so the limits could be bypassed.
"""

import logging

from fastapi import Request
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from website_status_checker.web.config import get_settings

logger = logging.getLogger(__name__)


def client_ip(request: Request) -> str:
    """Return the client address, honouring TRUSTED_PROXY_HOPS."""
    hops = get_settings().trusted_proxy_hops
    if hops > 0:
        forwarded = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
        if len(forwarded) >= hops:
            return forwarded[-hops]
    return request.client.host if request.client else "unknown"


limiter = Limiter(
    key_func=client_ip,
    default_limits=[],
    enabled=get_settings().rate_limit_enabled,
    storage_uri="memory://",
    strategy="fixed-window",
    headers_enabled=True,  # rate-limited endpoints take a `response: Response` argument for this
)


def upload_limit() -> str:
    return f"{get_settings().rate_limit_uploads_per_minute}/minute"


def jobs_limit() -> str:
    return f"{get_settings().rate_limit_jobs_per_hour}/hour"


def setup_rate_limiting(app) -> None:
    settings = get_settings()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    if not settings.rate_limit_enabled:
        logger.warning("Rate limiting is DISABLED")
        return
    app.add_middleware(SlowAPIMiddleware)
    logger.info(
        f"Rate limiting enabled: {settings.rate_limit_uploads_per_minute} uploads/minute and "
        f"{settings.rate_limit_jobs_per_hour} jobs/hour per client"
    )
