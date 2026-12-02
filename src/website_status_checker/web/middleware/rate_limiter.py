"""
Per-client rate limiting (slowapi, in-memory storage).

The client is identified by IP address. ``X-Forwarded-For`` is only trusted
when ``TRUSTED_PROXY_HOPS`` says how many reverse proxies sit in front of
the app; the old code took the first address of that header, which any
client can set, so the limits could be bypassed.
"""

import logging
import time

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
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
    # slowapi's header injection adds Retry-After (time until the window
    # resets) to every response of a limited endpoint and overrides the
    # Retry-After of other 429/503 responses, so 429s are built below instead.
    headers_enabled=False,
)


def rate_limit_exceeded(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """429 with a Retry-After that says when the client's window resets."""
    retry_after = 60
    view_limit = getattr(request.state, "view_rate_limit", None)
    if view_limit:
        try:
            reset_time, _remaining = limiter.limiter.get_window_stats(view_limit[0], *view_limit[1])
            retry_after = max(1, int(reset_time - time.time()) + 1)
        except Exception:  # noqa: BLE001 - the header is advisory
            pass
    return JSONResponse(
        status_code=429,
        content={"detail": f"Rate limit exceeded ({exc.detail}). Try again in {retry_after} seconds."},
        headers={"Retry-After": str(retry_after)},
    )


def upload_limit() -> str:
    return f"{get_settings().rate_limit_uploads_per_minute}/minute"


def jobs_limit() -> str:
    return f"{get_settings().rate_limit_jobs_per_hour}/hour"


def setup_rate_limiting(app) -> None:
    settings = get_settings()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded)
    if not settings.rate_limit_enabled:
        logger.warning("Rate limiting is DISABLED")
        return
    app.add_middleware(SlowAPIMiddleware)
    logger.info(
        f"Rate limiting enabled: {settings.rate_limit_uploads_per_minute} uploads/minute and "
        f"{settings.rate_limit_jobs_per_hour} jobs/hour per client"
    )
