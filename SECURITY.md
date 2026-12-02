# Security policy

## Supported versions

Security fixes are made for the latest release on PyPI and the `latest`
image on GHCR.

## Reporting a vulnerability

Please do not open a public issue. Report it privately through GitHub's
**Security > Report a vulnerability** page of
[Primus-Izzy/Website-Status-Checker](https://github.com/Primus-Izzy/Website-Status-Checker/security/advisories/new),
or by email to contact@isrealoyarinde.com. Include the version, how to
reproduce the problem and its impact. You should receive an answer within a
week.

## Security model

Website Status Checker fetches URLs that, in the web GUI, come from untrusted
users. Its protections:

- **SSRF**: requests to loopback, private (RFC 1918), carrier-grade NAT,
  link-local (including cloud metadata at 169.254.169.254), multicast,
  reserved and unspecified addresses are refused, as are `localhost`,
  `*.localhost`, `*.local`, `*.localdomain`, `*.internal` and `*.home.arpa`.
  The check applies to IP literals in URLs, to every address returned by DNS
  (a resolver wrapper drops non-public results) and to every redirect target.
  IPv4 addresses embedded in IPv6 (mapped, 6to4, Teredo) are checked as IPv4.
- **TLS**: certificates are verified unless verification is disabled
  explicitly (`--disable-ssl-verify`, `verify_ssl=False`, or
  `SSL_VERIFY_DEFAULT=false` for the web GUI).
- **Web GUI**: uploads are limited in size and rows and parsed before a job is
  created; job IDs are random UUIDs and jobs cannot be listed; result data is
  rendered as text; a strict Content Security Policy and anti-framing headers
  are sent; concurrency, running jobs, uploads and job starts are limited, the
  latter two per client address.

Known limitations:

- There is no authentication. Anyone who can reach the web GUI can run jobs,
  and anyone who has a job ID can read its results until they expire.
- URLs with explicit ports on public hosts are allowed, so the web GUI can be
  used to probe ports of public hosts within its rate limits. Keep the limits
  low on public deployments (see `render.yaml`).
- Rate limiting is per IP address and in memory; it resets on restart.
- Rate limits rely on `TRUSTED_PROXY_HOPS` being set correctly behind a proxy.
