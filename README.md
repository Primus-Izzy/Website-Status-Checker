# Website Status Checker

[![CI](https://github.com/Primus-Izzy/Website-Status-Checker/actions/workflows/ci.yml/badge.svg)](https://github.com/Primus-Izzy/Website-Status-Checker/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/website-status-checker)](https://pypi.org/project/website-status-checker/)
[![Python](https://img.shields.io/pypi/pyversions/website-status-checker)](https://pypi.org/project/website-status-checker/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Check whether the websites in a CSV, Excel or text file are up. Website Status
Checker requests every URL concurrently, follows redirects, retries transient
failures and writes one result row per input row: the HTTP status, the final
URL, the response time and, when a site is not reachable, why.

It comes with three front ends that share the same engine:

- a **command-line tool** for scripts and large files (`website-status-checker`, or `wsc`),
- a **web GUI** to upload a file and watch progress in the browser (`wsc-web`, or the Docker image),
- a **desktop GUI** built with Tkinter (`wsc-desktop`).

## Install

```bash
pip install website-status-checker          # command line, library and desktop GUI
pip install "website-status-checker[web]"   # adds the web GUI
```

Python 3.10 to 3.13 is supported. The desktop GUI needs Tkinter, which most
Python installers include; on Debian/Ubuntu install `python3-tk`.

## Command line

```bash
website-status-checker websites.csv -o results.csv
wsc companies.xlsx -o results.xlsx --url-column "Website URL"
wsc urls.txt -o results.json --concurrent 200 --timeout 15
wsc websites.csv -o active.csv --active-only
```

Input is a `.csv`, `.xlsx`, `.xls` or `.txt` file (one URL per line). The URL
column is `url` by default and is matched case-insensitively. URLs without a
scheme get `https://`. The output format follows the output file's extension:
`.csv`, `.json` or `.xlsx`.

Every run prints a summary and exits with 0 on success, 1 on an input error,
2 on a usage error and 130 when interrupted. Progress is recorded next to the
output file after every batch, so an interrupted run continues where it
stopped:

```bash
wsc big-list.csv -o results.csv --resume
```

See [docs/cli.md](docs/cli.md) for every option.

### What the results mean

| column | meaning |
|---|---|
| `url` | the value from the input file |
| `normalized_url` | the URL that was requested (empty if the value was rejected) |
| `status_result` | `active`, `inactive`, `error`, `timeout` or `invalid_url` |
| `status_code` | HTTP status of the final response, `0` if there was none |
| `error_category` | why a site is not active (see below), empty when active |
| `error_message` | details, e.g. `HTTP 404 Not Found` or `DNS lookup failed: ...` |
| `response_time` | seconds until the final response headers arrived (last attempt) |
| `timestamp` | Unix time when the check started |
| `retry_count` | retries performed |
| `final_url` | URL after redirects |

`status_result` is `active` for any 2xx response after redirects and
`inactive` for any other HTTP status (403, 404, 500, ...). The error
categories are `http_error`, `dns_error`, `connection_error`, `ssl_error`,
`timeout_error`, `redirect_error` (loops, more than 10 redirects, non-HTTP
targets), `blocked_error` (see Security) and `invalid_url_error`.

Timeouts, connection errors and `429`/`503` responses are retried with
exponential backoff; a `Retry-After` of up to 30 seconds is honoured.
Certificate errors are not retried. Repeated URLs in a batch are requested
once and every input row still gets its result.

### Performance

Requests run concurrently (`--concurrent`, default 100) with at most
`--per-host` (default 10) at a time to the same host. Input is streamed and
results are appended batch by batch, so memory does not grow with the size
of the input. In a local test against a fixture server, 50,000 rows took
about 9 seconds with a peak of about 110 MB, the same as just importing the
package and pandas. Real-world throughput depends on DNS, the network and the
sites being checked.

## Web GUI

```bash
pip install "website-status-checker[web]"
wsc-web                  # http://127.0.0.1:8000
```

or with Docker:

```bash
docker run --rm -p 8000:8000 ghcr.io/primus-izzy/website-status-checker
```

Upload a file, pick the URL column, start the job and follow its progress
live; then filter the results, page through them and download them as CSV,
JSON or Excel. Jobs can be cancelled; results so far are kept. Settings such as
per-job limits and rate limits are environment variables, listed in
[.env.example](.env.example) and [docs/web-gui.md](docs/web-gui.md). Job state
is kept in memory, so the app runs as a single process and jobs are lost on
restart. Deployment notes, including a Render blueprint for a small public
demo, are in [docs/deployment.md](docs/deployment.md).

## Desktop GUI

```bash
wsc-desktop
```

Choose a file, adjust the settings and start; the window shows progress,
statistics and a sortable, filterable results table. A run can be paused and
resumed, or stopped with the results so far kept. See
[docs/desktop-gui.md](docs/desktop-gui.md).

## Library

```python
import asyncio
from website_status_checker import WebsiteStatusChecker

async def main():
    async with WebsiteStatusChecker(timeout=10) as checker:
        for result in await checker.check_websites_batch(["python.org", "https://httpbin.org/status/404"]):
            print(result.url, result.status_result.value, result.status_code, result.error_message)

asyncio.run(main())
```

`BatchProcessor` processes whole files with progress callbacks and resume
support. See [docs/library.md](docs/library.md) and
[examples/library_usage.py](examples/library_usage.py).

## Security

- **TLS certificates are verified.** `--disable-ssl-verify` turns this off and
  should only be used for testing.
- **Private and internal addresses are refused** (loopback, RFC 1918, link-local
  including cloud metadata at 169.254.169.254, carrier-grade NAT, `localhost`,
  `.local`, `.internal`). This applies to IP literals, to host names that
  resolve to such addresses and to every redirect target, so the web GUI
  cannot be used to reach the network it runs in. Library users on a trusted
  network can pass `allow_private_networks=True`.
- The web GUI escapes all result data, serves a strict Content Security Policy,
  limits upload size, rows, concurrency and running jobs, and rate-limits
  uploads and jobs per client.

Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Development

```bash
git clone https://github.com/Primus-Izzy/Website-Status-Checker.git
cd Website-Status-Checker
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                   # no internet access needed: tests use a local fixture server
ruff check src tests examples
```

See [CONTRIBUTING.md](CONTRIBUTING.md) and [docs/architecture.md](docs/architecture.md).

## License

MIT, see [LICENSE](LICENSE).
