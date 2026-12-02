# Deploying the web GUI

The web GUI runs as **one process**: jobs are tracked in memory, so do not run
several workers or replicas behind a load balancer, and expect running jobs to
be lost when the process restarts. One process handles many concurrent jobs
(`MAX_CONCURRENT_JOBS`) because the checks are asynchronous.

## Docker

Images are published to GitHub Container Registry for `linux/amd64` and
`linux/arm64` on every release:

```bash
docker run -d --name website-status-checker -p 8000:8000 \
  -v wsc-data:/data \
  -e MAX_URLS_PER_JOB=10000 \
  ghcr.io/primus-izzy/website-status-checker:latest
```

or build it from a checkout with `docker build -t website-status-checker .`.

The image installs the package with the `web` extra, runs uvicorn with one
worker as an unprivileged user (uid 10001), stores uploads and results in the
`/data` volume, logs JSON to stdout, listens on `$PORT` (default 8000) and
defines a health check against `/health/live`. It sets `ENV=production`, which
hides `/api/docs`; pass `-e ENV=development` to see them.

### Docker Compose

```bash
docker compose up -d            # builds the image and starts it on port 8000
```

`docker-compose.yml` passes the common settings through from the environment
or a `.env` file next to it (see [.env.example](../.env.example)).

## Render (public demo)

[render.yaml](../render.yaml) is a Render Blueprint that builds the Dockerfile
and starts a free web service with strict limits suitable for a public demo:
100 rows and 1 MB per upload, 5 concurrent requests per job, 3 jobs at a time,
5 uploads per minute and 10 jobs per hour per visitor, files kept for an hour,
metrics off.

1. In the Render dashboard choose **New > Blueprint** and select the repository.
2. Deploy. Render assigns `PORT`; the container listens on it.
3. Check that the limits apply per visitor. The blueprint sets
   `TRUSTED_PROXY_HOPS=1` because Render's proxy appends the visitor's address
   to `X-Forwarded-For`; if all visitors end up sharing one limit, adjust it.

The free plan sleeps when idle and has an ephemeral disk, which is fine for a
demo: results are only kept for an hour anyway.

## Behind a reverse proxy

Any proxy works (nginx, Caddy, Traefik, a cloud load balancer). Points to
remember:

- Set `TRUSTED_PROXY_HOPS` to the number of proxies that append to
  `X-Forwarded-For`, so rate limits apply per client and not to the proxy.
- Disable response buffering for `/api/sse/` so progress events arrive as they
  happen (for nginx: `proxy_buffering off;`; the app also sends
  `X-Accel-Buffering: no`). If the stream is cut, the page falls back to
  polling.
- Allow uploads up to `MAX_UPLOAD_SIZE_MB` (nginx: `client_max_body_size`).

## Running on a public network

A service that fetches URLs supplied by strangers can be abused to probe or
flood other sites. The app always refuses private, loopback, link-local and
metadata addresses, including through DNS and redirects. In addition:

- lower `MAX_URLS_PER_JOB`, `MAX_CONCURRENCY_PER_JOB`, `MAX_CONCURRENT_JOBS`,
  `MAX_UPLOAD_SIZE_MB` and the rate limits (as `render.yaml` does);
- keep `ENV=production` and consider `ENABLE_METRICS=false`;
- watch the logs for abuse; the app logs every API request.

There is no authentication. To restrict access, put the app behind a proxy
that authenticates users.

## Monitoring

- Health: `/health` (data directories writable), `/health/ready` (503 when not
  ready), `/health/live` (process up). `/health/detailed` adds job counts and
  memory use outside production.
- Metrics: `/metrics` in the Prometheus format (see
  [web-gui.md](web-gui.md#metrics)). Point any Prometheus at it; no dashboard
  is shipped.
- Logs: `LOG_FORMAT=json` writes one JSON object per line with a correlation
  ID per request (also returned as `X-Correlation-ID`).
- Errors: set `SENTRY_DSN` and install the `sentry` extra to report unhandled
  exceptions to Sentry.
