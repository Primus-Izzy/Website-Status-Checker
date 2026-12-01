"""
Protection against server-side request forgery (SSRF).

The checker fetches URLs supplied by users. When it runs as a service (the
web GUI), those URLs must not be able to reach the host itself, the private
network it sits on, or cloud metadata endpoints such as 169.254.169.254.

Two layers enforce this:

* :func:`validate_url_safety` rejects URLs whose host is a loopback name or a
  non-public IP literal before any request is made. It is also applied to
  every redirect target.
* :class:`SafeResolver` wraps the DNS resolver used by aiohttp and drops
  non-public addresses from every lookup, so a public-looking hostname that
  resolves to 127.0.0.1 or 10.x.x.x cannot be reached either.

Both layers ask :func:`is_public_address`, which is the single policy
decision. ``WebsiteStatusChecker(allow_private_networks=True)`` switches both
layers off for trusted use on a private network; the default is to block.
"""

import ipaddress
import socket
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import urlsplit

from aiohttp.abc import AbstractResolver
from aiohttp.resolver import DefaultResolver

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]

# Host names that always mean "this machine" or the local network.
BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
    }
)

# Suffixes reserved for loopback or internal networks (RFC 6761, RFC 6762,
# RFC 8375) plus the suffix cloud providers use for metadata services.
BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".localdomain",
    ".internal",
    ".home.arpa",
)


class BlockedAddressError(OSError):
    """Raised when a host resolves only to addresses the policy refuses."""

    def __init__(self, host: str, addresses: Optional[List[str]] = None):
        self.host = host
        self.addresses = addresses or []
        detail = f" ({', '.join(self.addresses[:3])})" if self.addresses else ""
        super().__init__(f"{host} resolves to a non-public address{detail}")


def parse_ip(host: str) -> Optional[IPAddress]:
    """Return the IP address if ``host`` is a canonical IP literal, else None."""
    if not host:
        return None
    candidate = host.strip("[]")
    # Zone identifiers ("fe80::1%eth0") are only meaningful on the local host.
    candidate = candidate.split("%", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def is_public_address(address: Union[str, IPAddress]) -> bool:
    """
    Return True if ``address`` is a globally routable unicast address.

    Loopback, private (RFC 1918), carrier-grade NAT, link-local (including
    169.254.169.254), multicast, reserved and unspecified addresses are not
    public. IPv4 addresses embedded in IPv6 (mapped, 6to4, Teredo) are
    judged by the embedded IPv4 address.
    """
    if isinstance(address, str):
        parsed = parse_ip(address)
        if parsed is None:
            return False
        address = parsed

    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return is_public_address(address.ipv4_mapped)
        if address.sixtofour is not None:
            return is_public_address(address.sixtofour)
        if address.teredo is not None:
            return is_public_address(address.teredo[1])

    return address.is_global and not address.is_multicast


def is_blocked_hostname(host: str) -> bool:
    """Return True for loopback/internal host names (not IP literals)."""
    host = host.lower().rstrip(".")
    return host in BLOCKED_HOSTNAMES or host.endswith(BLOCKED_SUFFIXES)


def validate_url_safety(url: str) -> Tuple[bool, Optional[str]]:
    """
    Check a URL against the SSRF policy without resolving DNS.

    Args:
        url: Absolute URL to check

    Returns:
        Tuple of (is_safe, reason). ``reason`` is None when the URL is safe.

    Example:
        >>> validate_url_safety("https://www.python.org")
        (True, None)
        >>> validate_url_safety("http://localhost/admin")
        (False, 'localhost is a local host name')
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError as exc:
        return False, f"Invalid URL: {exc}"

    if parts.scheme not in ("http", "https"):
        return False, f"{parts.scheme or 'missing'} scheme is not allowed"
    if not host:
        return False, "URL has no host"

    ip = parse_ip(host)
    if ip is not None:
        if not is_public_address(ip):
            return False, f"{ip} is not a public address"
        return True, None

    if is_blocked_hostname(host):
        return False, f"{host} is a local host name"
    return True, None


class SafeResolver(AbstractResolver):
    """
    aiohttp resolver that refuses non-public addresses.

    It delegates the lookup to another resolver (aiohttp's default unless
    one is given) and removes every address :func:`is_public_address`
    rejects. If nothing is left, :class:`BlockedAddressError` is raised and
    aiohttp reports the connection as failed. Because aiohttp resolves every
    hop of a redirect chain through the connector, redirects to hostnames
    that point at private addresses are blocked too. Redirects to IP
    literals skip DNS, so the checker validates each redirect target with
    :func:`validate_url_safety` as well.
    """

    def __init__(self, resolver: Optional[AbstractResolver] = None):
        self._resolver = resolver if resolver is not None else DefaultResolver()

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> List[Dict[str, Any]]:
        if is_blocked_hostname(host):
            raise BlockedAddressError(host)
        infos = await self._resolver.resolve(host, port, family)
        allowed = [info for info in infos if is_public_address(info["host"])]
        if not allowed:
            raise BlockedAddressError(host, [info["host"] for info in infos])
        return allowed

    async def close(self) -> None:
        await self._resolver.close()
