"""Shared fixtures. No test in this suite needs internet access."""

import ipaddress
import os
import shutil
import tempfile
from pathlib import Path
from typing import Generator

# Keep web GUI uploads and results out of the shared temp directory. This must
# run before website_status_checker.web reads its settings.
_WEB_DATA = Path(tempfile.mkdtemp(prefix="wsc-tests-"))
os.environ.setdefault("UPLOAD_DIR", str(_WEB_DATA / "uploads"))
os.environ.setdefault("EXPORT_DIR", str(_WEB_DATA / "exports"))

import pandas as pd
import pytest

from website_status_checker.core import safety
from website_status_checker.core.checker import CheckResult, ErrorCategory, StatusResult
from tests.support.fixture_server import ThreadedFixtureServer, fixture_resolver


# ---------------------------------------------------------------------------
# Files and environment
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_dir() -> Generator[Path, None, None]:
    path = Path(tempfile.mkdtemp())
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def clean_env():
    """Remove configuration variables for the duration of a test."""
    original = os.environ.copy()
    for var in (
        "ENV", "DEBUG", "SSL_VERIFY_DEFAULT", "DEFAULT_CONCURRENT", "DEFAULT_TIMEOUT",
        "DEFAULT_RETRY_COUNT", "DEFAULT_BATCH_SIZE", "SECRET_KEY", "ALLOWED_ORIGINS",
        "LOG_LEVEL", "LOG_FORMAT",
    ):
        os.environ.pop(var, None)
    yield
    os.environ.clear()
    os.environ.update(original)


@pytest.fixture
def production_env(clean_env):
    os.environ["ENV"] = "production"
    os.environ["DEBUG"] = "false"
    os.environ["SSL_VERIFY_DEFAULT"] = "true"
    os.environ["ALLOWED_ORIGINS"] = "https://example.com"
    yield


@pytest.fixture
def sample_csv_file(temp_dir: Path) -> Path:
    csv_file = temp_dir / "test_urls.csv"
    pd.DataFrame({"url": ["https://www.example.org", "www.example.com", "example.net/page"]}).to_csv(
        csv_file, index=False
    )
    return csv_file


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_check_result() -> CheckResult:
    return CheckResult(
        url="https://example.com",
        normalized_url="https://example.com",
        status_result=StatusResult.ACTIVE,
        status_code=200,
        error_category=None,
        error_message="",
        response_time=0.5,
        timestamp=1234567890.0,
        retry_count=0,
        final_url="https://example.com",
    )


@pytest.fixture
def mock_error_result() -> CheckResult:
    return CheckResult(
        url="https://nonexistent.example.org",
        normalized_url="https://nonexistent.example.org",
        status_result=StatusResult.ERROR,
        status_code=0,
        error_category=ErrorCategory.DNS_ERROR,
        error_message="DNS lookup failed",
        response_time=2.0,
        timestamp=1234567890.0,
        retry_count=2,
        final_url="",
    )


# ---------------------------------------------------------------------------
# Local fixture server (127.0.0.1 only)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def _fixture_server_session():
    server = ThreadedFixtureServer().start()
    yield server
    server.stop()


@pytest.fixture
def fixture_server(_fixture_server_session):
    """The shared fixture server with its counters reset."""
    _fixture_server_session.reset_counters()
    return _fixture_server_session


@pytest.fixture
def resolver():
    """Resolver mapping the fixture host names (including IDN names) to 127.0.0.1."""
    return fixture_resolver()


@pytest.fixture
def allow_loopback(monkeypatch):
    """
    Treat 127.0.0.0/8 as public for the duration of a test.

    This is the test seam for the SSRF policy: every check (URL validation,
    DNS results, redirect targets) goes through ``safety.is_public_address``.
    Production code never changes it; other private ranges stay blocked.
    """
    original = safety.is_public_address
    loopback = ipaddress.ip_network("127.0.0.0/8")

    def is_public_address(address):
        parsed = safety.parse_ip(address) if isinstance(address, str) else address
        if parsed is not None and parsed.version == 4 and parsed in loopback:
            return True
        return original(address)

    monkeypatch.setattr(safety, "is_public_address", is_public_address)
    return is_public_address


# ---------------------------------------------------------------------------
# Web GUI
# ---------------------------------------------------------------------------

@pytest.fixture
def test_client():
    """FastAPI test client for the web GUI (rate-limit counters reset for each test)."""
    from fastapi.testclient import TestClient

    from website_status_checker.web.main import app
    from website_status_checker.web.middleware import limiter

    limiter.reset()
    with TestClient(app) as client:
        yield client
