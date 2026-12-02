"""Security headers for every response (ENABLE_SECURITY_HEADERS)."""

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

# The UI loads only same-origin scripts and styles (Tailwind CSS and Chart.js
# are bundled), so a strict policy works. FastAPI's /api/docs pages load
# Swagger UI from a CDN and are exempt.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'"
)
_DOCS_PREFIXES = ("/api/docs", "/api/redoc", "/openapi.json")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "no-referrer")
        if not request.url.path.startswith(_DOCS_PREFIXES):
            headers.setdefault("Content-Security-Policy", CONTENT_SECURITY_POLICY)
        return response
