"""
Asynchronous website status checker.

:class:`WebsiteStatusChecker` normalises a URL, requests it with aiohttp,
follows redirects itself (so that every hop can be checked against the SSRF
policy), retries transient failures and returns a :class:`CheckResult`.
"""

import asyncio
import contextlib
import dataclasses
import email.utils
import logging
import math
import re
import socket
import ssl
import time
from dataclasses import dataclass
from enum import Enum
from typing import AsyncIterator, Dict, List, NamedTuple, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from aiohttp.abc import AbstractResolver
from yarl import URL

from website_status_checker import __version__

from . import safety
from .safety import BlockedAddressError


class StatusResult(Enum):
    """Outcome of checking one URL."""

    ACTIVE = "active"  # final response was 2xx
    INACTIVE = "inactive"  # final response was any other HTTP status
    ERROR = "error"  # no usable HTTP response (DNS, TLS, connection, redirects)
    TIMEOUT = "timeout"  # no response within the timeout
    INVALID_URL = "invalid_url"  # rejected before any request was made


class ErrorCategory(Enum):
    """Why a URL was not active."""

    DNS_ERROR = "dns_error"
    CONNECTION_ERROR = "connection_error"
    SSL_ERROR = "ssl_error"
    TIMEOUT_ERROR = "timeout_error"
    HTTP_ERROR = "http_error"
    REDIRECT_ERROR = "redirect_error"
    BLOCKED_ERROR = "blocked_error"
    INVALID_URL_ERROR = "invalid_url_error"
    UNKNOWN_ERROR = "unknown_error"


@dataclass
class CheckResult:
    """Result of checking a single website."""

    url: str  # the value as it appeared in the input
    normalized_url: str  # the URL that was requested ("" if invalid)
    status_result: StatusResult
    status_code: int  # HTTP status of the final response, 0 if none
    error_category: Optional[ErrorCategory]
    error_message: str
    response_time: float  # seconds until the final response headers (last attempt)
    timestamp: float  # Unix time when the check started
    retry_count: int  # number of retries performed
    final_url: str  # URL after redirects ("" if no response)

    def to_dict(self) -> Dict[str, object]:
        """Return a flat dict with enum values as plain strings."""
        data = dataclasses.asdict(self)
        data["status_result"] = self.status_result.value
        data["error_category"] = self.error_category.value if self.error_category else ""
        return data


@dataclass
class CheckerStats:
    """Running totals for a checker instance (one entry per returned result)."""

    total_checked: int = 0
    active_found: int = 0
    inactive_found: int = 0
    errors: int = 0
    timeouts: int = 0
    invalid_urls: int = 0
    start_time: float = 0
    total_time: float = 0

    @property
    def success_rate(self) -> float:
        """Percentage of checked URLs that were active."""
        if self.total_checked == 0:
            return 0.0
        return (self.active_found / self.total_checked) * 100

    @property
    def checks_per_second(self) -> float:
        """Checked URLs per second of wall time."""
        if self.total_time == 0:
            return 0.0
        return self.total_checked / self.total_time


class _Response(NamedTuple):
    status: int
    reason: str
    url: str
    retry_after: Optional[str]


class _RedirectError(Exception):
    """Redirect chain could not be followed."""


# Input values that are placeholders rather than URLs (compared case-insensitively
# against the whole cell, never as substrings).
_PLACEHOLDERS = frozenset(
    {
        "nan", "none", "null", "nil", "n/a", "na", "-", "--", "tbd", "todo",
        "coming soon", "under construction", "pending", "private",
        "confidential", "internal", "unknown",
    }
)
# Top-level domains that can never resolve on the public internet (RFC 2606, RFC 6761).
_RESERVED_TLDS = frozenset({"test", "invalid", "example", "localhost", "local"})
_UNSUPPORTED_SCHEME = re.compile(r"^(mailto|tel|sms|javascript|data|file|ftp|ftps|news|urn|about|blob):", re.I)
_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*)://", re.I)
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_RETRY_STATUSES = frozenset({429, 503})


def _is_missing(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    # pandas.NA / NaT and numpy NaN without importing pandas here
    return type(value).__name__ in ("NAType", "NaTType")


class WebsiteStatusChecker:
    """
    Concurrent website status checker built on aiohttp.

    Create one instance, call :meth:`check_website` or
    :meth:`check_websites_batch` as often as needed, then :meth:`close` it
    (or use ``async with``).
    """

    def __init__(
        self,
        max_concurrent: int = 100,
        timeout: float = 10,
        retry_count: int = 2,
        retry_delay: float = 1.0,
        backoff_factor: float = 1.5,
        user_agent: Optional[str] = None,
        verify_ssl: bool = True,
        limit_per_host: int = 10,
        max_redirects: int = 10,
        max_retry_after: float = 30.0,
        allow_private_networks: bool = False,
        resolver: Optional[AbstractResolver] = None,
    ):
        """
        Args:
            max_concurrent: Maximum number of requests in flight at once
            timeout: Seconds allowed per attempt, including redirects
            retry_count: Extra attempts after a timeout, connection error,
                or a 429/503 response
            retry_delay: Delay before the first retry, in seconds
            backoff_factor: Multiplier applied to the delay for each retry
            user_agent: User-Agent header (a browser-like default is used)
            verify_ssl: Verify TLS certificates (default True). Disabling it
                makes man-in-the-middle attacks possible.
            limit_per_host: Maximum simultaneous connections to one host
            max_redirects: Redirects to follow before giving up
            max_retry_after: Longest Retry-After (seconds) the checker will
                wait for; longer waits are reported instead of retried
            allow_private_networks: Allow loopback, private and link-local
                targets. Keep False whenever URLs come from untrusted users.
            resolver: aiohttp resolver to use for DNS (default: aiohttp's)
        """
        if max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if retry_count < 0:
            raise ValueError("retry_count cannot be negative")

        self.max_concurrent = max_concurrent
        self.timeout = timeout
        self.retry_count = retry_count
        self.retry_delay = retry_delay
        self.backoff_factor = backoff_factor
        self.verify_ssl = verify_ssl
        self.limit_per_host = max(1, limit_per_host)
        self.max_redirects = max_redirects
        self.max_retry_after = max_retry_after
        self.allow_private_networks = allow_private_networks
        self._resolver = resolver
        self.user_agent = user_agent or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 WebsiteStatusChecker/{__version__}"
        )

        self.session: Optional[aiohttp.ClientSession] = None
        self.ssl_context = self._create_ssl_context()
        # host[:port] -> [semaphore, number of tasks using it]
        self._host_slots: Dict[str, list] = {}
        self.stats = CheckerStats(start_time=time.time())
        self.logger = logging.getLogger(__name__)

        if not self.verify_ssl:
            self.logger.warning(
                "SSL CERTIFICATE VERIFICATION DISABLED - This is a SECURITY RISK! "
                "Only use this for testing or with legacy systems. "
                "Man-in-the-middle attacks are possible."
            )
        if self.allow_private_networks:
            self.logger.warning(
                "Private network protection disabled: loopback, private and "
                "link-local addresses can be requested."
            )

    async def __aenter__(self) -> "WebsiteStatusChecker":
        await self.create_session()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    def _create_ssl_context(self) -> ssl.SSLContext:
        """Secure default context, or a permissive one when verify_ssl is False."""
        context = ssl.create_default_context()
        if not self.verify_ssl:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            # Allow weak ciphers for compatibility with old servers.
            try:
                context.set_ciphers("ALL:@SECLEVEL=0")
            except ssl.SSLError:  # pragma: no cover - depends on the OpenSSL build
                pass
        return context

    async def create_session(self) -> None:
        """Create the aiohttp session (called automatically when needed)."""
        if self.session is not None:
            return
        resolver = self._resolver
        if not self.allow_private_networks:
            resolver = safety.SafeResolver(resolver)

        # Per-host limits are enforced by _host_slot() before the timeout
        # starts, so that waiting for a free slot is never counted as a timeout.
        connector = aiohttp.TCPConnector(
            limit=self.max_concurrent,
            limit_per_host=0,
            ssl=self.ssl_context,
            resolver=resolver,
            use_dns_cache=True,
            ttl_dns_cache=300,
            family=0,  # IPv4 and IPv6
        )
        self.session = aiohttp.ClientSession(
            connector=connector,
            headers={
                "User-Agent": self.user_agent,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.5",
                "Accept-Encoding": "gzip, deflate",
                "Upgrade-Insecure-Requests": "1",
            },
            raise_for_status=False,
        )

    # ------------------------------------------------------------------ #
    # URL normalisation
    # ------------------------------------------------------------------ #

    def normalize_url(self, url: object) -> Optional[str]:
        """
        Normalise and validate a URL.

        Adds ``https://`` when the scheme is missing, lower-cases the scheme
        and host, keeps the port, path and query, and drops the fragment and
        any user info. Returns None if the value is not a checkable http(s)
        URL or if the SSRF policy refuses its host.
        """
        normalized, _reason = self._normalize(url)
        return normalized

    def _normalize(self, url: object) -> Tuple[Optional[str], str]:
        """Return (normalized_url, "") or (None, reason)."""
        if _is_missing(url):
            return None, "Empty URL"
        text = str(url).strip()
        if not text:
            return None, "Empty URL"
        if text.lower() in _PLACEHOLDERS:
            return None, f"Not a URL: {text[:50]}"
        if _UNSUPPORTED_SCHEME.match(text):
            return None, f"Unsupported scheme: {text.split(':', 1)[0].lower()}"

        match = _SCHEME.match(text)
        if match:
            if match.group(1).lower() not in ("http", "https"):
                return None, f"Unsupported scheme: {match.group(1).lower()}"
        else:
            if text.startswith("//"):
                text = text[2:]
            text = "https://" + text

        try:
            parts = urlsplit(text)
            host = parts.hostname or ""
            port = parts.port
        except ValueError as exc:
            return None, f"Invalid URL: {exc}"
        if not host:
            return None, "URL has no host"

        scheme = parts.scheme.lower()
        ip = safety.parse_ip(host)
        if ip is not None:
            if not self.allow_private_networks and not safety.is_public_address(ip):
                return None, f"Blocked: {ip} is not a public address"
            host_out = f"[{ip.compressed}]" if ip.version == 6 else ip.compressed
        else:
            host = host.rstrip(".")
            try:
                ascii_host = URL.build(scheme=scheme, host=host).raw_host or ""
            except (ValueError, UnicodeError):
                return None, f"Invalid host name: {host[:80]}"
            labels = ascii_host.split(".")
            if (
                len(labels) < 2
                or len(ascii_host) > 253
                or not all(_LABEL.match(label) for label in labels)
            ):
                return None, f"Invalid host name: {host[:80]}"
            tld = labels[-1]
            if not (tld.isalpha() and len(tld) >= 2) and not tld.startswith("xn--"):
                return None, f"Invalid top-level domain: {tld[:20]}"
            if tld in _RESERVED_TLDS:
                return None, f"Reserved top-level domain: .{tld}"
            if not self.allow_private_networks and safety.is_blocked_hostname(host):
                return None, f"Blocked: {host} is a local host name"
            host_out = host

        netloc = host_out if port is None else f"{host_out}:{port}"
        path = parts.path if parts.path not in ("", "/") else ""
        return urlunsplit((scheme, netloc, path, parts.query, "")), ""

    # ------------------------------------------------------------------ #
    # Checking
    # ------------------------------------------------------------------ #

    async def check_website(self, url: str) -> CheckResult:
        """Check one URL, with retries, and update :attr:`stats`."""
        normalized, reason = self._normalize(url)
        if normalized is None:
            result = self._invalid_result(url, reason)
        else:
            result = await self._check_normalized(url, normalized)
        self._record(result)
        return result

    async def check_websites_batch(self, urls: List[str]) -> List[CheckResult]:
        """
        Check many URLs concurrently and return results in input order.

        URLs that normalise to the same address are requested once; every
        input row still gets its own result.
        """
        semaphore = asyncio.Semaphore(self.max_concurrent)
        tasks: Dict[str, "asyncio.Future[CheckResult]"] = {}
        plan: List[Tuple[str, Optional[str], str]] = []

        async def run(original: str, normalized: str) -> CheckResult:
            return await self._check_normalized(original, normalized, limiter=semaphore)

        for url in urls:
            normalized, reason = self._normalize(url)
            plan.append((url, normalized, reason))
            if normalized is not None and normalized not in tasks:
                tasks[normalized] = asyncio.ensure_future(run(url, normalized))

        if tasks:
            await asyncio.gather(*tasks.values(), return_exceptions=True)

        results: List[CheckResult] = []
        for url, normalized, reason in plan:
            if normalized is None:
                result = self._invalid_result(url, reason)
            else:
                task = tasks[normalized]
                exc = task.exception()
                if exc is not None:
                    result = self._error_result(
                        url, normalized, ErrorCategory.UNKNOWN_ERROR,
                        f"Unexpected error: {str(exc)[:100]}", 0.0, time.time(), 0,
                    )
                else:
                    result = task.result()
                    if result.url != url:
                        result = dataclasses.replace(result, url=url)
            self._record(result)
            results.append(result)
        return results

    async def _check_normalized(
        self, original: str, normalized: str, limiter: Optional[asyncio.Semaphore] = None
    ) -> CheckResult:
        """Check an already-normalised URL with retries. Does not update stats."""
        started = time.time()
        host_key = urlsplit(normalized).netloc.lower()

        attempt = 0
        while True:
            # Take the per-host slot first and the global slot second, so tasks
            # queued behind a busy host do not hold global capacity.
            async with self._host_slot(host_key):
                if limiter is not None:
                    async with limiter:
                        result, retry_wait = await self._attempt(original, normalized, started, attempt)
                else:
                    result, retry_wait = await self._attempt(original, normalized, started, attempt)
            if retry_wait is None or attempt >= self.retry_count:
                return result
            await asyncio.sleep(retry_wait)
            attempt += 1

    @contextlib.asynccontextmanager
    async def _host_slot(self, key: str) -> AsyncIterator[None]:
        entry = self._host_slots.get(key)
        if entry is None:
            entry = self._host_slots[key] = [asyncio.Semaphore(self.limit_per_host), 0]
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if entry[1] == 0:
                self._host_slots.pop(key, None)

    async def _attempt(
        self, original: str, normalized: str, started: float, attempt: int
    ) -> Tuple[CheckResult, Optional[float]]:
        """
        Make one attempt. Returns the result and the delay before the next
        attempt, or None if the result is final.
        """
        attempt_start = time.monotonic()

        def elapsed() -> float:
            return time.monotonic() - attempt_start

        def error(category: ErrorCategory, message: str) -> CheckResult:
            return self._error_result(original, normalized, category, message, elapsed(), started, attempt)

        try:
            response = await self._fetch(normalized)
        except _RedirectError as exc:
            return error(ErrorCategory.REDIRECT_ERROR, str(exc)), None
        except BlockedAddressError as exc:
            return error(ErrorCategory.BLOCKED_ERROR, f"Blocked: {exc}"), None
        except (asyncio.TimeoutError, TimeoutError):
            result = CheckResult(
                url=original, normalized_url=normalized, status_result=StatusResult.TIMEOUT,
                status_code=0, error_category=ErrorCategory.TIMEOUT_ERROR,
                error_message=f"No response within {self.timeout:g}s",
                response_time=elapsed(), timestamp=started, retry_count=attempt, final_url="",
            )
            return result, self._backoff(attempt)
        except aiohttp.ClientSSLError as exc:
            return error(ErrorCategory.SSL_ERROR, f"SSL error: {self._describe(exc)}"), None
        except aiohttp.ClientConnectorError as exc:
            os_error = getattr(exc, "os_error", None)
            if isinstance(os_error, BlockedAddressError):
                return error(ErrorCategory.BLOCKED_ERROR, f"Blocked: {os_error}"), None
            if isinstance(os_error, ssl.SSLError):
                return error(ErrorCategory.SSL_ERROR, f"SSL error: {self._describe(exc)}"), None
            dns_error_type = getattr(aiohttp, "ClientConnectorDNSError", None)
            if (dns_error_type is not None and isinstance(exc, dns_error_type)) or isinstance(
                os_error, socket.gaierror
            ):
                return error(ErrorCategory.DNS_ERROR, f"DNS lookup failed: {self._describe(exc)}"), self._backoff(
                    attempt
                )
            return error(ErrorCategory.CONNECTION_ERROR, f"Connection error: {self._describe(exc)}"), self._backoff(
                attempt
            )
        except aiohttp.ClientConnectionError as exc:
            # Connection reset, server disconnected, broken pipe, ...
            return error(ErrorCategory.CONNECTION_ERROR, f"Connection error: {self._describe(exc)}"), self._backoff(
                attempt
            )
        except (aiohttp.ClientResponseError, aiohttp.ClientPayloadError) as exc:
            return error(ErrorCategory.HTTP_ERROR, f"Invalid HTTP response: {self._describe(exc)}"), self._backoff(
                attempt
            )
        except (aiohttp.InvalidURL, ValueError, UnicodeError) as exc:
            return error(ErrorCategory.INVALID_URL_ERROR, f"Invalid URL: {self._describe(exc)}"), None
        except Exception as exc:  # noqa: BLE001 - report anything unexpected per URL
            self.logger.debug("Unexpected error checking %s", normalized, exc_info=True)
            return error(ErrorCategory.UNKNOWN_ERROR, f"Unexpected error: {self._describe(exc)}"), self._backoff(
                attempt
            )

        result = self._http_result(original, normalized, response, elapsed(), started, attempt)
        if response.status in _RETRY_STATUSES:
            return result, self._retry_after_delay(response.retry_after, attempt)
        return result, None

    async def _fetch(self, url: str) -> _Response:
        """GET ``url``, following redirects manually within one timeout budget."""
        await self.create_session()
        assert self.session is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout
        current = URL(url)

        for hop in range(self.max_redirects + 1):
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError()
            timeout = aiohttp.ClientTimeout(total=remaining, connect=min(5.0, remaining))
            async with self.session.get(current, allow_redirects=False, timeout=timeout) as response:
                location = response.headers.get("Location")
                if response.status not in _REDIRECT_STATUSES or not location:
                    return _Response(
                        status=response.status,
                        reason=response.reason or "",
                        url=str(response.url),
                        retry_after=response.headers.get("Retry-After"),
                    )
                if hop >= self.max_redirects:
                    raise _RedirectError(f"Too many redirects (more than {self.max_redirects})")
                try:
                    target = response.url.join(URL(location))
                except (ValueError, TypeError) as exc:
                    raise _RedirectError(f"Invalid redirect location: {location[:100]}") from exc
                if target.scheme not in ("http", "https") or not target.host:
                    raise _RedirectError(f"Redirect to unsupported URL: {location[:100]}")
                if not self.allow_private_networks:
                    safe, reason = safety.validate_url_safety(str(target))
                    if not safe:
                        raise BlockedAddressError(f"redirect target {target.host}", [reason or ""])
                current = target

        raise _RedirectError(f"Too many redirects (more than {self.max_redirects})")  # pragma: no cover

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _backoff(self, attempt: int) -> float:
        return self.retry_delay * (self.backoff_factor ** attempt)

    def _retry_after_delay(self, header: Optional[str], attempt: int) -> Optional[float]:
        """Seconds to wait before retrying a 429/503, or None to stop retrying."""
        if not header:
            return self._backoff(attempt)
        header = header.strip()
        delay: Optional[float] = None
        if header.isdigit():
            delay = float(header)
        else:
            try:
                when = email.utils.parsedate_to_datetime(header)
                delay = max(0.0, when.timestamp() - time.time())
            except (TypeError, ValueError, IndexError, OverflowError):
                delay = None
        if delay is None:
            return self._backoff(attempt)
        if delay > self.max_retry_after:
            return None
        return delay

    @staticmethod
    def _describe(exc: BaseException) -> str:
        text = str(exc) or exc.__class__.__name__
        return text[:150]

    def _http_result(
        self, original: str, normalized: str, response: _Response,
        elapsed: float, started: float, attempt: int,
    ) -> CheckResult:
        reason = f" {response.reason}" if response.reason else ""
        if 200 <= response.status < 300:
            return CheckResult(
                url=original, normalized_url=normalized, status_result=StatusResult.ACTIVE,
                status_code=response.status, error_category=None, error_message="",
                response_time=elapsed, timestamp=started, retry_count=attempt, final_url=response.url,
            )
        message = f"HTTP {response.status}{reason}"
        if response.status in _RETRY_STATUSES and response.retry_after:
            message += f" (Retry-After: {response.retry_after.strip()[:40]})"
        return CheckResult(
            url=original, normalized_url=normalized, status_result=StatusResult.INACTIVE,
            status_code=response.status, error_category=ErrorCategory.HTTP_ERROR, error_message=message,
            response_time=elapsed, timestamp=started, retry_count=attempt, final_url=response.url,
        )

    @staticmethod
    def _error_result(
        original: str, normalized: str, category: ErrorCategory, message: str,
        elapsed: float, started: float, attempt: int,
    ) -> CheckResult:
        return CheckResult(
            url=original, normalized_url=normalized, status_result=StatusResult.ERROR,
            status_code=0, error_category=category, error_message=message,
            response_time=elapsed, timestamp=started, retry_count=attempt, final_url="",
        )

    @staticmethod
    def _invalid_result(original: object, reason: str) -> CheckResult:
        category = ErrorCategory.BLOCKED_ERROR if reason.startswith("Blocked:") else ErrorCategory.INVALID_URL_ERROR
        return CheckResult(
            url="" if _is_missing(original) else str(original),
            normalized_url="", status_result=StatusResult.INVALID_URL, status_code=0,
            error_category=category, error_message=reason or "Invalid URL",
            response_time=0.0, timestamp=time.time(), retry_count=0, final_url="",
        )

    def _record(self, result: CheckResult) -> None:
        stats = self.stats
        stats.total_checked += 1
        status = result.status_result
        if status is StatusResult.ACTIVE:
            stats.active_found += 1
        elif status is StatusResult.INACTIVE:
            stats.inactive_found += 1
        elif status is StatusResult.TIMEOUT:
            stats.timeouts += 1
        elif status is StatusResult.INVALID_URL:
            stats.invalid_urls += 1
        else:
            stats.errors += 1

    def get_stats(self) -> CheckerStats:
        """Return the statistics with ``total_time`` brought up to date."""
        self.stats.total_time = time.time() - self.stats.start_time
        return self.stats

    def print_stats(self) -> None:
        """Log a one-line summary of the statistics."""
        stats = self.get_stats()
        self.logger.info(
            f"Stats: {stats.total_checked} checked, "
            f"{stats.active_found} active ({stats.success_rate:.1f}%), "
            f"{stats.checks_per_second:.1f} checks/sec, "
            f"Runtime: {stats.total_time/60:.1f}min"
        )

    async def close(self) -> None:
        """Close the HTTP session."""
        if self.session is not None:
            await self.session.close()
            self.session = None
