"""Unit tests for the SSRF policy in website_status_checker.core.safety."""

import pytest

from website_status_checker.core import safety
from website_status_checker.core.safety import (
    BlockedAddressError,
    SafeResolver,
    is_public_address,
    validate_url_safety,
)
from tests.support.fixture_server import StaticResolver


@pytest.mark.unit
@pytest.mark.security
class TestIsPublicAddress:
    @pytest.mark.parametrize(
        "address",
        [
            "127.0.0.1", "127.0.0.2", "10.1.2.3", "172.16.0.1", "172.20.5.5", "172.31.255.255",
            "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255",
            "::1", "::", "fe80::1", "fc00::1", "fd12:3456::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
            "2002:7f00:0001::1",  # 6to4 wrapping 127.0.0.1
            "not-an-ip",
        ],
    )
    def test_non_public(self, address):
        assert is_public_address(address) is False

    @pytest.mark.parametrize("address", ["93.184.216.34", "1.1.1.1", "8.8.8.8", "2606:4700:4700::1111"])
    def test_public(self, address):
        assert is_public_address(address) is True


@pytest.mark.unit
@pytest.mark.security
class TestValidateUrlSafety:
    @pytest.mark.parametrize(
        "url",
        [
            "http://localhost/", "http://LOCALHOST:8080/", "http://app.localhost/", "http://printer.local/",
            "http://metadata.google.internal/computeMetadata/v1/", "http://127.0.0.1/", "http://10.0.0.1/",
            "http://172.20.0.1/",  # missed by the old substring list, which only covered 172.16.
            "http://[::1]/", "http://[::ffff:127.0.0.1]/", "file:///etc/passwd", "gopher://example.org/",
        ],
    )
    def test_blocked(self, url):
        safe, reason = validate_url_safety(url)
        assert safe is False and reason

    @pytest.mark.parametrize(
        "url",
        # The old check blocked any host containing "10." or "192.168." as a substring.
        ["https://top10.com", "https://web10.example.org", "https://192.168.example.org", "https://www.python.org"],
    )
    def test_allowed(self, url):
        assert validate_url_safety(url) == (True, None)


@pytest.mark.unit
@pytest.mark.security
class TestSafeResolver:
    async def test_filters_private_results(self):
        inner = StaticResolver({"public.example.org": "93.184.216.34", "evil.example.org": "10.0.0.7"})
        resolver = SafeResolver(inner)
        result = await resolver.resolve("public.example.org", 80)
        assert [r["host"] for r in result] == ["93.184.216.34"]
        with pytest.raises(BlockedAddressError) as excinfo:
            await resolver.resolve("evil.example.org", 80)
        assert "10.0.0.7" in str(excinfo.value)

    async def test_blocks_local_names_without_lookup(self):
        inner = StaticResolver({})
        resolver = SafeResolver(inner)
        with pytest.raises(BlockedAddressError):
            await resolver.resolve("localhost", 80)
        assert inner.lookups == []

    def test_policy_is_a_single_function(self, allow_loopback):
        """The test seam: patching is_public_address affects every layer."""
        assert safety.is_public_address("127.0.0.1") is True
        assert safety.is_public_address("10.0.0.1") is False
        assert validate_url_safety("http://127.0.0.1:8080/") == (True, None)
