"""Unit tests for WebsiteStatusChecker (no network access)."""

import asyncio
import socket
import ssl
from types import SimpleNamespace
from unittest.mock import patch

import aiohttp
import pytest

from website_status_checker.core.checker import (
    CheckerStats,
    CheckResult,
    ErrorCategory,
    StatusResult,
    WebsiteStatusChecker,
    _Response,
)

CONN_KEY = SimpleNamespace(host="site.example.org", port=443, ssl=True, is_ssl=True, proxy=None)


def response(status: int, url: str = "https://site.example.org", reason: str = "", retry_after=None) -> _Response:
    return _Response(status=status, reason=reason, url=url, retry_after=retry_after)


@pytest.mark.unit
class TestInitialization:
    def test_defaults(self):
        checker = WebsiteStatusChecker()
        assert checker.max_concurrent == 100
        assert checker.timeout == 10
        assert checker.retry_count == 2
        assert checker.verify_ssl is True
        assert checker.allow_private_networks is False

    def test_custom_parameters(self):
        checker = WebsiteStatusChecker(max_concurrent=50, timeout=15, retry_count=3, verify_ssl=False)
        assert (checker.max_concurrent, checker.timeout, checker.retry_count) == (50, 15, 3)
        assert checker.verify_ssl is False

    @pytest.mark.parametrize("kwargs", [{"max_concurrent": 0}, {"timeout": 0}, {"retry_count": -1}])
    def test_rejects_invalid_parameters(self, kwargs):
        with pytest.raises(ValueError):
            WebsiteStatusChecker(**kwargs)

    def test_ssl_verification_warning(self, caplog):
        caplog.set_level("WARNING")
        WebsiteStatusChecker(verify_ssl=False)
        assert any("SSL CERTIFICATE VERIFICATION DISABLED" in r.message for r in caplog.records)

    def test_ssl_context_secure_and_insecure(self):
        secure = WebsiteStatusChecker(verify_ssl=True).ssl_context
        assert secure.check_hostname is True and secure.verify_mode == ssl.CERT_REQUIRED
        insecure = WebsiteStatusChecker(verify_ssl=False).ssl_context
        assert insecure.check_hostname is False and insecure.verify_mode == ssl.CERT_NONE


@pytest.mark.unit
class TestURLNormalization:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("https://example.com", "https://example.com"),
            ("http://example.com", "http://example.com"),
            ("www.example.com", "https://www.example.com"),
            ("example.com", "https://example.com"),
            ("https://EXAMPLE.COM", "https://example.com"),
            ("https://example.com/", "https://example.com"),
            ("https://example.com/path/to/page", "https://example.com/path/to/page"),
            ("  example.com  ", "https://example.com"),
        ],
    )
    def test_basic_normalization(self, raw, expected):
        assert WebsiteStatusChecker().normalize_url(raw) == expected

    @pytest.mark.parametrize(
        "url",
        [
            # Rejected by the old substring blacklist ("nan", "none", "test.com",
            # "domain.com", "internal", "private", "10.") although they are real sites.
            "https://finance.yahoo.com",
            "https://www.banana.com",
            "https://nonexistent-site.com",
            "https://contest.com",
            "https://mydomain.com",
            "https://internalfb.com",
            "https://www.privateinternetaccess.com",
            "https://top10.com",
            "https://app10.example.org",
        ],
    )
    def test_real_domains_are_not_rejected_by_substring(self, url):
        """Regression: the old checker matched placeholder words anywhere in the URL."""
        assert WebsiteStatusChecker().normalize_url(url) == url

    def test_keeps_query_and_port_drops_fragment_and_credentials(self):
        """Regression: the query string and port were silently dropped."""
        checker = WebsiteStatusChecker()
        assert checker.normalize_url("https://shop.example.org/item?id=5&ref=x#reviews") == (
            "https://shop.example.org/item?id=5&ref=x"
        )
        assert checker.normalize_url("www.example.org:8443/a") == "https://www.example.org:8443/a"
        assert checker.normalize_url("http://user:secret@example.org/x") == "http://example.org/x"

    def test_idn_and_punycode_hosts(self):
        checker = WebsiteStatusChecker()
        assert checker.normalize_url("https://MÜNCHEN.de") == "https://münchen.de"
        assert checker.normalize_url("https://xn--mnchen-3ya.de") == "https://xn--mnchen-3ya.de"
        assert checker.normalize_url("https://site.xn--p1ai") == "https://site.xn--p1ai"

    def test_public_ip_literals_allowed(self):
        checker = WebsiteStatusChecker()
        assert checker.normalize_url("http://93.184.216.34/") == "http://93.184.216.34"
        assert checker.normalize_url("http://[2606:4700::1111]/") == "http://[2606:4700::1111]"

    @pytest.mark.parametrize(
        "invalid_url",
        [
            None, float("nan"), "", "   ", "nan", "NULL", "n/a", "localhost", "example.local",
            "example.test", "mailto:test@example.com", "ftp://example.com", "javascript:alert('test')",
            "file:///etc/passwd", "tel:+123", "data:text/html,hi", "not a url",
        ],
    )
    def test_invalid_urls_return_none(self, invalid_url):
        assert WebsiteStatusChecker().normalize_url(invalid_url) is None

    @pytest.mark.parametrize(
        "url", ["https://invalid..com", "https://-bad-.com", "http://exa mple.com", "https://a." + "b" * 64 + ".com"]
    )
    def test_malformed_host_names_rejected(self, url):
        """Regression: 'https://invalid..com' passed normalisation and failed later as unknown_error."""
        assert WebsiteStatusChecker().normalize_url(url) is None

    @pytest.mark.parametrize("url", ["example.1", "example.a", "example.123", "http://127.1/", "http://2130706433/"])
    def test_invalid_tld_and_numeric_hosts(self, url):
        assert WebsiteStatusChecker().normalize_url(url) is None

    def test_out_of_range_port(self):
        assert WebsiteStatusChecker().normalize_url("http://example.org:99999") is None


@pytest.mark.unit
class TestInvalidResults:
    async def test_invalid_url_result(self):
        checker = WebsiteStatusChecker()
        result = await checker.check_website("not a url")
        assert result.status_result is StatusResult.INVALID_URL
        assert result.error_category is ErrorCategory.INVALID_URL_ERROR
        assert result.status_code == 0
        assert "Invalid host name" in result.error_message

    async def test_blocked_url_reports_reason(self):
        checker = WebsiteStatusChecker()
        result = await checker.check_website("http://169.254.169.254/latest/meta-data/")
        assert result.status_result is StatusResult.INVALID_URL
        assert result.error_category is ErrorCategory.BLOCKED_ERROR
        assert result.error_message.startswith("Blocked:")


@pytest.mark.unit
class TestStatusClassification:
    @pytest.mark.parametrize("status", [200, 201, 202, 204])
    async def test_2xx_is_active(self, status):
        """Regression: only 200 counted as active; 201/204 were reported inactive."""
        checker = WebsiteStatusChecker(retry_count=0)
        with patch.object(checker, "_fetch", return_value=response(status)):
            result = await checker.check_website("https://site.example.org")
        assert result.status_result is StatusResult.ACTIVE
        assert result.error_category is None
        assert result.status_code == status

    @pytest.mark.parametrize("status, reason", [(403, "Forbidden"), (404, "Not Found"), (410, "Gone"), (500, "")])
    async def test_other_status_is_inactive(self, status, reason):
        checker = WebsiteStatusChecker(retry_count=0)
        with patch.object(checker, "_fetch", return_value=response(status, reason=reason)):
            result = await checker.check_website("https://site.example.org")
        assert result.status_result is StatusResult.INACTIVE
        assert result.error_category is ErrorCategory.HTTP_ERROR
        assert result.error_message.startswith(f"HTTP {status}")

    async def test_timeout_is_retried_then_reported(self):
        checker = WebsiteStatusChecker(retry_count=2, retry_delay=0)
        with patch.object(checker, "_fetch", side_effect=asyncio.TimeoutError()) as fetch:
            result = await checker.check_website("https://site.example.org")
        assert result.status_result is StatusResult.TIMEOUT
        assert result.error_category is ErrorCategory.TIMEOUT_ERROR
        assert result.retry_count == 2
        assert fetch.call_count == 3

    async def test_retry_succeeds_on_third_attempt(self):
        checker = WebsiteStatusChecker(retry_count=2, retry_delay=0)
        outcomes = [asyncio.TimeoutError(), asyncio.TimeoutError(), response(200)]
        with patch.object(checker, "_fetch", side_effect=outcomes):
            result = await checker.check_website("https://site.example.org")
        assert result.status_result is StatusResult.ACTIVE
        assert result.retry_count == 2

    async def test_ssl_error_is_ssl_error_and_not_retried(self):
        """Regression: ClientSSLError subclasses ClientConnectorError and was reported as connection_error."""
        checker = WebsiteStatusChecker(retry_count=2, retry_delay=0)
        error = aiohttp.ClientConnectorCertificateError(CONN_KEY, ssl.SSLCertVerificationError("certificate verify failed"))
        with patch.object(checker, "_fetch", side_effect=error) as fetch:
            result = await checker.check_website("https://site.example.org")
        assert result.status_result is StatusResult.ERROR
        assert result.error_category is ErrorCategory.SSL_ERROR
        assert fetch.call_count == 1

    async def test_dns_error_detected_from_gaierror(self):
        """Regression: DNS errors were only recognised from glibc's English error text."""
        checker = WebsiteStatusChecker(retry_count=0)
        error = aiohttp.ClientConnectorError(CONN_KEY, socket.gaierror(8, "nodename nor servname provided"))
        with patch.object(checker, "_fetch", side_effect=error):
            result = await checker.check_website("https://site.example.org")
        assert result.error_category is ErrorCategory.DNS_ERROR

    async def test_connection_refused(self):
        checker = WebsiteStatusChecker(retry_count=0)
        error = aiohttp.ClientConnectorError(CONN_KEY, ConnectionRefusedError(111, "Connection refused"))
        with patch.object(checker, "_fetch", side_effect=error):
            result = await checker.check_website("https://site.example.org")
        assert result.error_category is ErrorCategory.CONNECTION_ERROR

    @pytest.mark.parametrize(
        "error", [aiohttp.ServerDisconnectedError(), aiohttp.ClientOSError(104, "Connection reset by peer")]
    )
    async def test_connection_reset_is_connection_error(self, error):
        """Regression: resets fell through to unknown_error."""
        checker = WebsiteStatusChecker(retry_count=1, retry_delay=0)
        with patch.object(checker, "_fetch", side_effect=error) as fetch:
            result = await checker.check_website("https://site.example.org")
        assert result.error_category is ErrorCategory.CONNECTION_ERROR
        assert fetch.call_count == 2

    async def test_429_retry_after_is_honoured(self):
        checker = WebsiteStatusChecker(retry_count=1, retry_delay=5)
        outcomes = [response(429, retry_after="0"), response(200)]
        with patch.object(checker, "_fetch", side_effect=outcomes) as fetch:
            result = await asyncio.wait_for(checker.check_website("https://site.example.org"), 2)
        assert result.status_result is StatusResult.ACTIVE
        assert result.retry_count == 1
        assert fetch.call_count == 2

    async def test_long_retry_after_is_not_waited_for(self):
        checker = WebsiteStatusChecker(retry_count=2, max_retry_after=30)
        with patch.object(checker, "_fetch", return_value=response(429, retry_after="3600")) as fetch:
            result = await checker.check_website("https://site.example.org")
        assert fetch.call_count == 1
        assert result.status_result is StatusResult.INACTIVE
        assert "Retry-After: 3600" in result.error_message

    def test_retry_after_http_date(self):
        checker = WebsiteStatusChecker()
        assert checker._retry_after_delay("Wed, 21 Oct 2015 07:28:00 GMT", 0) == 0.0
        assert checker._retry_after_delay("garbage", 0) == checker._backoff(0)


@pytest.mark.unit
class TestBatchChecking:
    async def test_results_in_input_order(self):
        checker = WebsiteStatusChecker(max_concurrent=5, retry_count=0)

        async def fake_fetch(url):
            return response(404 if "two" in url else 200, url=url)

        urls = ["https://one.example.org", "https://two.example.org", "bad url", "https://three.example.org"]
        with patch.object(checker, "_fetch", side_effect=fake_fetch):
            results = await checker.check_websites_batch(urls)
        assert [r.url for r in results] == urls
        assert [r.status_result for r in results] == [
            StatusResult.ACTIVE, StatusResult.INACTIVE, StatusResult.INVALID_URL, StatusResult.ACTIVE,
        ]
        await checker.close()

    async def test_duplicates_share_one_request_and_keep_their_rows(self):
        """Regression: repeated URLs were reported as 'Already processed' errors."""
        checker = WebsiteStatusChecker(retry_count=0)
        urls = ["https://site.example.org", "site.example.org", "HTTPS://SITE.EXAMPLE.ORG/"]
        with patch.object(checker, "_fetch", return_value=response(200)) as fetch:
            results = await checker.check_websites_batch(urls)
            again = await checker.check_website("https://site.example.org")
        assert fetch.call_count == 2  # one for the batch, one for the later single check
        assert all(r.status_result is StatusResult.ACTIVE for r in results + [again])
        assert [r.url for r in results] == urls
        await checker.close()

    async def test_stats_count_every_outcome(self):
        """Regression: timeouts and errors were missing from total_checked."""
        checker = WebsiteStatusChecker(retry_count=0)

        async def fake_fetch(url):
            if "slow" in url:
                raise asyncio.TimeoutError()
            if "down" in url:
                raise aiohttp.ServerDisconnectedError()
            return response(200 if "up" in url else 500, url=url)

        urls = ["https://up.example.org", "https://slow.example.org", "https://down.example.org",
                "https://broken.example.org", "nan"]
        with patch.object(checker, "_fetch", side_effect=fake_fetch):
            await checker.check_websites_batch(urls)
        stats = checker.get_stats()
        assert stats.total_checked == 5
        assert (stats.active_found, stats.inactive_found, stats.timeouts, stats.errors, stats.invalid_urls) == (
            1, 1, 1, 1, 1,
        )
        assert stats.success_rate == 20.0
        await checker.close()

    async def test_concurrency_limit(self):
        checker = WebsiteStatusChecker(max_concurrent=3, retry_count=0, limit_per_host=100)
        running = peak = 0

        async def fake_fetch(url):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return response(200, url=url)

        urls = [f"https://site{i}.example.org" for i in range(20)]
        with patch.object(checker, "_fetch", side_effect=fake_fetch):
            results = await checker.check_websites_batch(urls)
        assert len(results) == 20
        assert peak == 3
        await checker.close()

    async def test_per_host_limit(self):
        checker = WebsiteStatusChecker(max_concurrent=50, retry_count=0, limit_per_host=2)
        running = peak = 0

        async def fake_fetch(url):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return response(200, url=url)

        urls = [f"https://same.example.org/page{i}" for i in range(10)]
        with patch.object(checker, "_fetch", side_effect=fake_fetch):
            await checker.check_websites_batch(urls)
        assert peak == 2
        assert checker._host_slots == {}  # slots are released when idle
        await checker.close()

    async def test_unexpected_exception_does_not_break_the_batch(self):
        checker = WebsiteStatusChecker(retry_count=0)
        with patch.object(checker, "_fetch", side_effect=RuntimeError("boom")):
            results = await checker.check_websites_batch(["https://a.example.org", "https://b.example.org"])
        assert all(r.error_category is ErrorCategory.UNKNOWN_ERROR for r in results)
        await checker.close()


@pytest.mark.unit
class TestCheckerStats:
    def test_initial(self):
        stats = CheckerStats()
        assert (stats.total_checked, stats.active_found, stats.success_rate, stats.checks_per_second) == (0, 0, 0.0, 0.0)

    def test_rates(self):
        assert CheckerStats(total_checked=100, active_found=75).success_rate == 75.0
        assert CheckerStats(total_checked=100, total_time=10.0).checks_per_second == 10.0


@pytest.mark.unit
class TestSessionManagement:
    async def test_create_and_close(self):
        checker = WebsiteStatusChecker()
        await checker.create_session()
        assert isinstance(checker.session, aiohttp.ClientSession)
        await checker.close()
        assert checker.session is None

    async def test_async_context_manager(self):
        async with WebsiteStatusChecker() as checker:
            assert checker.session is not None
        assert checker.session is None


@pytest.mark.unit
class TestCheckResult:
    def test_to_dict_uses_plain_values(self, mock_check_result, mock_error_result):
        """Regression: outputs contained 'StatusResult.ACTIVE' and 'None' instead of plain values."""
        assert mock_check_result.to_dict()["status_result"] == "active"
        assert mock_check_result.to_dict()["error_category"] == ""
        assert mock_error_result.to_dict()["error_category"] == "dns_error"
        assert isinstance(mock_check_result, CheckResult)
