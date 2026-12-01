"""
Run the CLI with 127.0.0.0/8 treated as a public network.

Test harness only: the end-to-end tests run the real console entry point in
a subprocess against the fixture server on 127.0.0.1, which the SSRF policy
refuses by default. This applies the same seam as the ``allow_loopback``
pytest fixture (``safety.is_public_address``) and nothing else.

    python tests/support/run_cli_with_loopback.py input.csv -o out.csv
"""

import ipaddress

from website_status_checker.core import safety

_original = safety.is_public_address
_loopback = ipaddress.ip_network("127.0.0.0/8")


def _is_public_address(address):
    parsed = safety.parse_ip(address) if isinstance(address, str) else address
    if parsed is not None and parsed.version == 4 and parsed in _loopback:
        return True
    return _original(address)


safety.is_public_address = _is_public_address

if __name__ == "__main__":
    from website_status_checker.cli.main import cli_entry_point

    cli_entry_point()
