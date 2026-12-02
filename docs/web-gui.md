# Web GUI

A FastAPI application with a small, dependency-free front end. Upload a file,
choose the URL column, start the job, follow its progress live, then filter,
page through and download the results.

## Running it

```bash
pip install "website-status-checker[web]"
wsc-web                         # http://127.0.0.1:8000
wsc-web --host 0.0.0.0 --port 8080
```

`wsc-web` runs uvicorn with one worker. The app is also importable as
`website_status_checker.web.main:app` for any ASGI server, but it must run as
a **single process**: jobs and their progress live in memory, so a second
worker or replica would not know about jobs started on the first. Jobs are
lost when the process restarts; their files are deleted after
`JOB_RETENTION_HOURS`.

For Docker, Docker Compose and Render, see [deployment.md](deployment.md).

## Using it

1. Drop a `.csv`, `.xlsx`, `.xls` or `.txt` file on the page (or click to browse).
   The server counts the rows, reads the columns and suggests the URL column.
2. Pick the column and, if you like, change the number of simultaneous
   requests, the timeout, retries and batch size. Values above the server's
   limits are lowered to the limit.
3. Start. Progress, counts, the rate and the estimated time left update live
   (Server-Sent Events, with polling as a fallback). **Cancel** stops after the
   current batch and keeps the results so far.
4. Filter the results (All, Active, Inactive, Errors), page through them and
   download CSV, JSON or Excel.

Result data is always inserted as text, never as HTML. The page loads no
third-party scripts, styles or fonts, so it works offline and under the strict
Content Security Policy the app sends.

## Configuration

Settings are environment variables (or a `.env` file in the working
directory); see [.env.example](../.env.example).

| variable | default | meaning |
|---|---|---|
| `ENV` | `development` | `production` hides `/api/docs`, `/openapi.json` and `/health/detailed` |
| `HOST`, `PORT` | `127.0.0.1`, `8000` | address used by `wsc-web` (the Docker image uses `0.0.0.0`) |
| `UPLOAD_DIR`, `EXPORT_DIR` | `<temp>/website-status-checker/...` | where uploads and results are stored |
| `JOB_RETENTION_HOURS` | 24 | delete jobs and their files after this |
| `MAX_UPLOAD_SIZE_MB` | 100 | largest accepted upload |
| `MAX_URLS_PER_JOB` | 100000 | largest accepted number of rows |
| `MAX_CONCURRENCY_PER_JOB` | 100 | upper bound for "simultaneous requests" |
| `MAX_TIMEOUT_SECONDS` | 60 | upper bound for the timeout |
| `MAX_RETRIES` | 5 | upper bound for retries |
| `MAX_CONCURRENT_JOBS` | 10 | jobs running at once; more are refused with 429 |
| `RATE_LIMIT_ENABLED` | `true` | per-client rate limits |
| `RATE_LIMIT_UPLOADS_PER_MINUTE` | 30 | uploads per client per minute |
| `RATE_LIMIT_JOBS_PER_HOUR` | 60 | job starts per client per hour |
| `TRUSTED_PROXY_HOPS` | 0 | reverse proxies in front of the app (see below) |
| `SSL_VERIFY_DEFAULT` | `true` | verify TLS certificates of checked sites |
| `ENABLE_SECURITY_HEADERS` | `true` | CSP, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy` |
| `ALLOWED_ORIGINS` | empty | comma-separated CORS origins; empty disables CORS (the UI does not need it) |
| `ENABLE_METRICS` | `true` | Prometheus metrics at `/metrics` |
| `SENTRY_DSN`, `SENTRY_ENVIRONMENT` | empty | send errors to Sentry (`pip install "website-status-checker[sentry]"`) |
| `LOG_LEVEL`, `LOG_FORMAT`, `LOG_FILE` | `INFO`, `text`, empty | logging (`json` for log aggregation) |

### Client addresses behind a proxy

Rate limits are per client IP. With `TRUSTED_PROXY_HOPS=0` the app uses the
address of the TCP peer. Behind a reverse proxy that peer is the proxy, so all
visitors would share one limit: set `TRUSTED_PROXY_HOPS` to the number of
proxies that append to `X-Forwarded-For` (usually 1), and the app uses the
address that the outermost trusted proxy saw. Never trust the header without a
proxy that sets it: clients can send any `X-Forwarded-For` they like.

## API

The interactive API documentation is at `/api/docs` when `ENV` is not
`production`. The endpoints the UI uses:

| method and path | purpose |
|---|---|
| `POST /api/upload/` | upload a file (multipart field `file`); returns `job_id`, `url_count`, `columns`, `suggested_column` |
| `POST /api/process/start/{job_id}` | start the job; JSON body `{url_column, concurrent, timeout, retry_count, batch_size}` |
| `POST /api/process/cancel/{job_id}` | stop after the current batch |
| `GET /api/process/status/{job_id}` | current progress |
| `GET /api/sse/progress/{job_id}` | progress as Server-Sent Events until the job ends |
| `GET /api/results/{job_id}?page=&limit=&filter_status=&sort_by=` | a page of results; `filter_status` accepts statuses, comma-separated, or `errors` |
| `GET /api/results/{job_id}/export?format=csv\|json\|xlsx` | download all results |
| `GET /api/stats/{job_id}` | counts by status and error category, response-time figures |
| `GET /health`, `/health/live`, `/health/ready` | health checks |
| `GET /metrics` | Prometheus metrics |

Job IDs are random UUIDs and act as the only key to a job's results; there is
no listing of jobs.

## Metrics

`/metrics` exposes HTTP request counts and durations by endpoint,
`urls_checked_total{status_result}`, `batch_processing_total{status}`,
`batch_processing_duration_seconds`, `active_jobs`,
`file_uploads_total{status,file_type}` and process/system memory and CPU
gauges. Disable it with `ENABLE_METRICS=false` on public deployments if you
do not want to expose these counters.
