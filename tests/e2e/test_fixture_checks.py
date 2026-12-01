"""End-to-end checks of WebsiteStatusChecker against the local fixture server."""

import time

import pytest

from website_status_checker.core.checker import ErrorCategory, StatusResult, WebsiteStatusChecker

pytestmark = [pytest.mark.e2e]

A, I, E, T = StatusResult.ACTIVE, StatusResult.INACTIVE, StatusResult.ERROR, StatusResult.TIMEOUT


@pytest.fixture
async def checker(resolver):
    # allow_private_networks is the explicit opt-in for trusted networks; the
    # fixture server only listens on 127.0.0.1.
    checker = WebsiteStatusChecker(
        timeout=1.5, retry_count=1, retry_delay=0.05, max_retry_after=2,
        allow_private_networks=True, resolver=resolver,
    )
    yield checker
    await checker.close()


SCENARIOS = [
    # path, status_result, status_code, error_category, final path (None = no final URL)
    ("/ok", A, 200, None, "/ok"),
    ("/created", A, 201, None, "/created"),
    ("/no-content", A, 204, None, "/no-content"),
    ("/redirect/3", A, 200, None, "/ok"),
    ("/redirect-code/301", A, 200, None, "/ok"),
    ("/redirect-code/302", A, 200, None, "/ok"),
    ("/redirect-code/307", A, 200, None, "/ok"),
    ("/redirect-code/308", A, 200, None, "/ok"),
    ("/redirect-relative", A, 200, None, "/ok"),
    ("/loop-a", E, 0, ErrorCategory.REDIRECT_ERROR, None),
    ("/redirect/11", E, 0, ErrorCategory.REDIRECT_ERROR, None),
    ("/status/403", I, 403, ErrorCategory.HTTP_ERROR, "/status/403"),
    ("/status/404", I, 404, ErrorCategory.HTTP_ERROR, "/status/404"),
    ("/status/410", I, 410, ErrorCategory.HTTP_ERROR, "/status/410"),
    ("/status/500", I, 500, ErrorCategory.HTTP_ERROR, "/status/500"),
    ("/unavailable", I, 503, ErrorCategory.HTTP_ERROR, "/unavailable"),
    ("/rate-limited?retry_after=3600&id=never", I, 429, ErrorCategory.HTTP_ERROR, "/rate-limited?retry_after=3600&id=never"),
    ("/slow?delay=5", T, 0, ErrorCategory.TIMEOUT_ERROR, None),
    ("/reset", E, 0, ErrorCategory.CONNECTION_ERROR, None),
    ("/slow-body", A, 200, None, "/slow-body"),
    ("/large", A, 200, None, "/large"),
    ("/pdf", A, 200, None, "/pdf"),
    ("/json", A, 200, None, "/json"),
    ("/image", A, 200, None, "/image"),
    ("/redirect-to?target=ftp://example.org/file", E, 0, ErrorCategory.REDIRECT_ERROR, None),
]


@pytest.mark.parametrize("path, status, code, category, final_path", SCENARIOS, ids=[s[0] for s in SCENARIOS])
async def test_scenario(fixture_server, checker, path, status, code, category, final_path):
    url = fixture_server.url(path)
    result = await checker.check_website(url)
    assert result.status_result is status, result.error_message
    assert result.status_code == code
    assert result.error_category is category
    assert result.url == url
    if final_path is None:
        assert result.final_url == ""
    else:
        assert result.final_url == fixture_server.url(final_path)
    assert 0 <= result.response_time < 3


async def test_timeout_is_enforced_per_attempt(fixture_server, checker):
    start = time.monotonic()
    result = await checker.check_website(fixture_server.url("/slow?delay=10"))
    elapsed = time.monotonic() - start
    assert result.status_result is T
    assert result.retry_count == 1
    assert 1.4 <= result.response_time <= 2.5
    assert elapsed < 5  # two attempts of 1.5 s plus a short backoff


async def test_rate_limit_retry_after_then_success(fixture_server, checker):
    url = fixture_server.url("/rate-limited?retry_after=1&succeed_after=2&id=retry")
    start = time.monotonic()
    result = await checker.check_website(url)
    assert result.status_result is A
    assert result.retry_count == 1
    assert time.monotonic() - start >= 0.9  # waited for Retry-After
    assert fixture_server.hits["/rate-limited?retry_after=1&succeed_after=2&id=retry"] == 2


async def test_503_with_retry_after_is_retried(fixture_server, checker):
    result = await checker.check_website(fixture_server.url("/unavailable?retry_after=1"))
    assert result.status_result is I and result.status_code == 503
    assert result.retry_count == 1
    assert "Retry-After: 1" in result.error_message


async def test_large_body_is_not_downloaded(fixture_server, checker):
    before = fixture_server.large_bytes_sent
    result = await checker.check_website(fixture_server.url("/large"))
    assert result.status_result is A
    assert result.response_time < 1
    assert fixture_server.large_bytes_sent - before < fixture_server.LARGE_BODY_BYTES / 2


async def test_untrusted_certificate(fixture_server, resolver):
    secure = WebsiteStatusChecker(timeout=3, retry_count=2, allow_private_networks=True, resolver=resolver)
    insecure = WebsiteStatusChecker(timeout=3, retry_count=0, verify_ssl=False, allow_private_networks=True,
                                    resolver=resolver)
    try:
        failed = await secure.check_website(fixture_server.tls_url("/ok", host="secure.example.net"))
        passed = await insecure.check_website(fixture_server.tls_url("/ok", host="secure.example.net"))
    finally:
        await secure.close()
        await insecure.close()
    assert failed.status_result is E
    assert failed.error_category is ErrorCategory.SSL_ERROR
    assert "CERTIFICATE_VERIFY_FAILED" in failed.error_message or "certificate" in failed.error_message.lower()
    assert failed.retry_count == 0  # certificate errors are not retried
    assert passed.status_result is A and passed.status_code == 200


@pytest.mark.parametrize("host", ["ok.example.net", "münchen.example.net", "bücher.example.net", "例え.example.net"])
async def test_host_names_through_the_resolver(fixture_server, checker, resolver, host):
    result = await checker.check_website(fixture_server.url("/ok", host=host))
    assert result.status_result is A, result.error_message
    assert result.normalized_url == f"http://{host}:{fixture_server.port}/ok"
    # IDN names reach the resolver in punycode, as they go on the wire
    assert resolver.lookups[-1] == host.encode("idna").decode("ascii")


async def test_unknown_host_is_dns_error(fixture_server, checker):
    result = await checker.check_website(fixture_server.url("/ok", host="nxdomain.example.net"))
    assert result.status_result is E
    assert result.error_category is ErrorCategory.DNS_ERROR


async def test_connection_refused(checker):
    result = await checker.check_website("http://127.0.0.1:1/")
    assert result.status_result is E
    assert result.error_category is ErrorCategory.CONNECTION_ERROR


async def test_batch_concurrency_limit_seen_by_server(fixture_server, resolver):
    checker = WebsiteStatusChecker(max_concurrent=4, limit_per_host=100, timeout=5, retry_count=0,
                                   allow_private_networks=True, resolver=resolver)
    urls = [fixture_server.url(f"/bulk/{i}?delay=0.05") for i in range(40)]
    try:
        results = await checker.check_websites_batch(urls)
    finally:
        await checker.close()
    assert all(r.status_result is A for r in results)
    assert fixture_server.max_in_flight == 4


async def test_per_host_limit_does_not_cause_false_timeouts(fixture_server, resolver):
    """
    Regression: aiohttp counted time spent waiting for a per-host connection
    slot against the request timeout, so many URLs on one host timed out
    without ever being sent.
    """
    checker = WebsiteStatusChecker(max_concurrent=50, limit_per_host=2, timeout=1, retry_count=0,
                                   allow_private_networks=True, resolver=resolver)
    urls = [fixture_server.url(f"/bulk/{i}?delay=0.3") for i in range(10)]
    try:
        results = await checker.check_websites_batch(urls)
    finally:
        await checker.close()
    assert [r.status_result for r in results] == [A] * 10
    assert fixture_server.max_in_flight_by_host["127.0.0.1"] == 2
