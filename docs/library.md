# Python library

```python
from website_status_checker import (
    WebsiteStatusChecker, CheckResult, CheckerStats, StatusResult, ErrorCategory,
    BatchProcessor, BatchConfig, ProcessingStats,
)
```

## WebsiteStatusChecker

```python
WebsiteStatusChecker(
    max_concurrent=100,          # requests in flight (check_websites_batch)
    timeout=10,                  # seconds per attempt, including redirects
    retry_count=2,               # retries after timeouts, connection errors, 429/503
    retry_delay=1.0,             # first retry delay; multiplied by backoff_factor each time
    backoff_factor=1.5,
    user_agent=None,             # default: a browser-like UA ending in WebsiteStatusChecker/<version>
    verify_ssl=True,
    limit_per_host=10,           # requests in flight to one host:port
    max_redirects=10,
    max_retry_after=30.0,        # longest Retry-After to wait for; longer ones are reported
    allow_private_networks=False,
    resolver=None,               # an aiohttp AbstractResolver, e.g. aiohttp.AsyncResolver()
)
```

Use it as an async context manager, or call `close()` when done:

```python
async with WebsiteStatusChecker(timeout=5) as checker:
    one = await checker.check_website("python.org")
    many = await checker.check_websites_batch(["a.example.org", "b.example.org"])
```

- `check_website(url) -> CheckResult` checks one URL with retries.
- `check_websites_batch(urls) -> list[CheckResult]` checks many concurrently and
  returns results in input order. URLs that normalise to the same address are
  requested once.
- `normalize_url(value) -> str | None` returns the URL that would be requested,
  or `None` if the value would be rejected.
- `get_stats() -> CheckerStats` counts every result returned so far
  (`total_checked`, `active_found`, `inactive_found`, `errors`, `timeouts`,
  `invalid_urls`, `success_rate`, `checks_per_second`).

### CheckResult

A dataclass with `url`, `normalized_url`, `status_result` (`StatusResult`),
`status_code`, `error_category` (`ErrorCategory` or `None`), `error_message`,
`response_time`, `timestamp`, `retry_count` and `final_url`.
`result.to_dict()` returns the same fields with the enums as plain strings,
the form used in output files.

`StatusResult`: `ACTIVE` (2xx), `INACTIVE` (other HTTP status), `ERROR`,
`TIMEOUT`, `INVALID_URL` (rejected before any request).

`ErrorCategory`: `HTTP_ERROR`, `DNS_ERROR`, `CONNECTION_ERROR`, `SSL_ERROR`,
`TIMEOUT_ERROR`, `REDIRECT_ERROR`, `BLOCKED_ERROR`, `INVALID_URL_ERROR`,
`UNKNOWN_ERROR`.

### Private networks

By default the checker refuses loopback, private, link-local and other
non-public addresses, whether they appear in the URL, come back from DNS or
appear in a redirect. The policy lives in `website_status_checker.core.safety`
(`is_public_address`, `validate_url_safety`, `SafeResolver`). On a trusted
network, pass `allow_private_networks=True` to check internal sites. Never do
that when the URLs come from untrusted users.

## BatchProcessor

```python
from pathlib import Path
from website_status_checker import BatchConfig, BatchProcessor

def on_batch(stats, results):
    print(f"{stats.processed}/{stats.total_input_urls}")

processor = BatchProcessor(
    BatchConfig(batch_size=500, max_concurrent=50, timeout=10, retry_count=1),
    progress_callback=on_batch,          # may also be a coroutine function
    should_stop=lambda: False,           # polled between batches
)
stats = await processor.process_file(Path("websites.csv"), Path("results.csv"), url_column="url")
```

`BatchConfig` fields: `batch_size`, `max_concurrent`, `timeout`, `retry_count`,
`limit_per_host`, `verify_ssl`, `allow_private_networks`, `include_inactive`
and `include_errors` (both `True`: every row is written), `resume_on_failure`
(the default for `process_file(resume=...)`). `save_interval`,
`memory_efficient` and `output_format` are accepted for compatibility and have
no effect.

`process_file(input_file, output_file, url_column="url", resume=None)` reads
CSV, Excel or text input in batches, writes CSV, JSON or Excel output, keeps
`<output>.progress.json` up to date and returns `ProcessingStats`
(`total_input_urls`, `processed`, `active_websites`, `inactive_websites`,
`error_websites`, `batches_processed`, `total_batches`, `processing_rate`,
`elapsed_time`, `resumed_rows`, `success_rate`, `completion_percentage`). If
`should_stop` returned true, `processor.stopped` is set and the progress file
is kept so the run can be resumed with `resume=True`.

It raises `FileNotFoundError` for a missing input, `InputFileError` (a
`ValueError`) for an unreadable file or missing column, and `ValueError` for an
unsupported output format.

Other helpers: `process_dataframe(df, output_file, url_column)`,
`generate_report(path)` (JSON summary), `read_input_file(path, column)`
(batches of URLs), and in `website_status_checker.core.batch`:
`inspect_input_file(path)`, `read_results_csv(path)` and `RESULT_COLUMNS`.

See [examples/library_usage.py](../examples/library_usage.py) for a runnable example.
