# Architecture

```
src/website_status_checker/
├── core/
│   ├── checker.py   WebsiteStatusChecker: normalise, request, follow redirects, retry, classify
│   ├── safety.py    SSRF policy: is_public_address, validate_url_safety, SafeResolver
│   └── batch.py     BatchProcessor: read input in batches, write output, progress file, resume
├── cli/main.py      website-status-checker / wsc
├── web/             FastAPI app (wsc-web): api/, services/, middleware/, templates/, static/
├── desktop/         Tkinter app (wsc-desktop): controllers/, models/, widgets/, utils/
├── utils/           logging configuration
└── config.py        environment-based defaults used by the CLI
```

## Checking a URL

1. **Normalise** (`WebsiteStatusChecker._normalize`): reject placeholders,
   non-http(s) schemes, malformed or reserved host names and non-public IP
   literals; add `https://` when the scheme is missing; keep port, path and
   query. Rejected values become `invalid_url` results without a request.
2. **Wait for capacity**: a per-host semaphore (`limit_per_host`), then the
   batch-wide semaphore (`max_concurrent`). The timeout only starts after
   both, so queueing never turns into a false timeout.
3. **Fetch** (`_fetch`): `GET` with aiohttp, redirects followed manually so
   that each target can be checked against the SSRF policy, all within one
   timeout budget. The body is never downloaded.
4. **Classify** (`_attempt`): 2xx is `active`; other statuses `inactive`;
   exceptions map to `timeout`, `dns_error`, `connection_error`, `ssl_error`,
   `redirect_error` or `blocked_error`. Transient failures and 429/503 (with
   `Retry-After`) are retried with exponential backoff.

DNS goes through `SafeResolver`, which wraps aiohttp's resolver and drops
non-public addresses, so a public name that resolves to a private address
fails with `blocked_error`. Both the resolver and URL validation ask the same
function, `safety.is_public_address`; `allow_private_networks=True` turns the
whole policy off for trusted use.

## Processing a file

`BatchProcessor.process_file` counts the rows (streaming for CSV and text),
then iterates over batches (pandas chunked reader for CSV, an in-memory list
for Excel, line by line for text). For each batch it:

1. checks the URLs with `check_websites_batch`;
2. appends the rows to the output CSV, or to `<output>.partial.csv` for JSON
   and Excel output, and fsyncs it;
3. writes `<output>.progress.json` atomically with the number of input rows
   done and the size of the output file;
4. calls the progress callback and polls `should_stop`.

On `resume=True` it truncates the output to the recorded size (dropping rows
written after the last checkpoint), skips the recorded number of input rows
and carries on. When the run completes, staged output is converted to JSON or
Excel in one pass and the progress file is deleted.

## Web GUI

One process holds a `JobManager` (job records and progress, in memory), a
`FileHandler` (uploads and results on disk) and a `ProcessorService`, which
runs each job as an asyncio task around a `BatchProcessor` with a progress
callback and a cancellation flag. The routers share these services. The
Server-Sent Events endpoint polls the job record and sends a new event when
its version changes. A background task deletes jobs and files older than
`JOB_RETENTION_HOURS`. Middleware adds request logging, Prometheus metrics,
rate limits (slowapi, in memory) and security headers.

## Desktop GUI

`MainWindow` owns the widgets and a `ProcessController`, which runs a
`BatchProcessor` in a background thread with its own event loop. The thread
reports through a queue that the Tk main loop drains every 100 ms; nothing
outside the main thread touches Tk. Pause uses `should_stop` and resumes with
the core resume mechanism.

## Tests

`tests/support/fixture_server.py` runs an aiohttp server on 127.0.0.1 with one
route per situation (redirect chains and loops, 4xx/5xx, 429/503 with
`Retry-After`, slow responses, resets, an untrusted certificate, large and
non-HTML bodies) and a resolver that maps host names, including IDN names, to
it. Because the SSRF policy refuses loopback addresses, tests either pass
`allow_private_networks=True` or use the `allow_loopback` fixture, which
patches `safety.is_public_address` for the duration of a test. No test needs
internet access.
