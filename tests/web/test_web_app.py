"""End-to-end tests of the web GUI API with the fixture server."""

import io
import json
import time
from pathlib import Path

import pandas as pd
import pytest

from website_status_checker.web.config import Settings, get_settings

pytestmark = [pytest.mark.e2e]

STATIC = Path(__file__).resolve().parents[2] / "src" / "website_status_checker" / "web" / "static"


def upload(client, urls, name="sites.csv", column="url"):
    body = f"{column},note\n" + "\n".join(f'"{u}",x' for u in urls) + "\n"
    response = client.post("/api/upload/", files={"file": (name, body.encode(), "text/csv")})
    assert response.status_code == 200, response.text
    return response.json()


def wait_until_done(client, job_id, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = client.get(f"/api/process/status/{job_id}").json()
        if status["status"] in ("completed", "cancelled", "failed"):
            return status
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_full_flow(test_client, fixture_server, allow_loopback):
    urls = [
        fixture_server.url("/ok"),
        fixture_server.url("/status/404"),
        fixture_server.url("/redirect/2"),
        "not a url",
        "http://10.0.0.1/",
        fixture_server.url("/status/500"),
    ]
    uploaded = upload(test_client, urls)
    assert uploaded["url_count"] == 6
    assert uploaded["columns"] == ["url", "note"] and uploaded["suggested_column"] == "url"
    job_id = uploaded["job_id"]

    # Regression: the upload and process routers each had their own JobManager,
    # so starting an uploaded job always returned 404.
    started = test_client.post(f"/api/process/start/{job_id}", json={"timeout": 5, "retry_count": 0})
    assert started.status_code == 200, started.text

    status = wait_until_done(test_client, job_id)
    assert status["status"] == "completed"
    assert (status["processed_urls"], status["active_count"], status["inactive_count"], status["error_count"]) == (6, 2, 2, 2)
    assert status["finished_time"] is not None

    page = test_client.get(f"/api/results/{job_id}", params={"limit": 4, "page": 2}).json()
    assert (page["total_count"], page["total_pages"], len(page["results"])) == (6, 2, 2)

    # Regression: results held "StatusResult.ACTIVE", so filters and statistics found nothing.
    errors = test_client.get(f"/api/results/{job_id}", params={"filter_status": "errors"}).json()
    assert [r["url"] for r in errors["results"]] == ["not a url", "http://10.0.0.1/"]
    assert errors["results"][1]["error_category"] == "blocked_error"
    stats = test_client.get(f"/api/stats/{job_id}").json()
    assert (stats["active_count"], stats["inactive_count"], stats["invalid_url_count"]) == (2, 2, 2)
    assert stats["error_breakdown"] == {"http_error": 2, "invalid_url_error": 1, "blocked_error": 1}
    redirect = test_client.get(f"/api/results/{job_id}", params={"sort_by": "url"}).json()["results"]
    assert any(r["final_url"] == fixture_server.url("/ok") for r in redirect)

    csv_export = test_client.get(f"/api/results/{job_id}/export", params={"format": "csv"})
    assert csv_export.status_code == 200
    assert len(pd.read_csv(io.BytesIO(csv_export.content))) == 6
    json_export = test_client.get(f"/api/results/{job_id}/export", params={"format": "json"})
    assert [r["status_code"] for r in json.loads(json_export.content)] == [200, 404, 200, 0, 0, 500]
    xlsx_export = test_client.get(f"/api/results/{job_id}/export", params={"format": "xlsx"})
    assert pd.read_excel(io.BytesIO(xlsx_export.content))["status_result"].tolist()[:3] == ["active", "inactive", "active"]
    assert test_client.get(f"/api/results/{job_id}/export", params={"format": "pdf"}).status_code == 422

    assert test_client.post(f"/api/process/start/{job_id}", json={}).status_code == 409


def test_sse_streams_progress_until_done(test_client, fixture_server, allow_loopback):
    urls = [fixture_server.url(f"/bulk/{i}?delay=0.1") for i in range(12)]
    job_id = upload(test_client, urls)["job_id"]
    test_client.post(f"/api/process/start/{job_id}", json={"batch_size": 3, "concurrent": 3, "retry_count": 0})
    events = []
    with test_client.stream("GET", f"/api/sse/progress/{job_id}") as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    assert len(events) >= 3
    processed = [e["processed_urls"] for e in events]
    assert processed == sorted(processed)
    assert events[-1]["status"] == "completed" and events[-1]["processed_urls"] == 12


def test_cancel_keeps_partial_results(test_client, fixture_server, allow_loopback):
    urls = [fixture_server.url(f"/bulk/{i}?delay=0.3") for i in range(40)]
    job_id = upload(test_client, urls)["job_id"]
    test_client.post(f"/api/process/start/{job_id}", json={"batch_size": 2, "concurrent": 2, "retry_count": 0})
    time.sleep(0.5)
    assert test_client.post(f"/api/process/cancel/{job_id}").status_code == 200
    status = wait_until_done(test_client, job_id)
    assert status["status"] == "cancelled"
    assert 0 < status["processed_urls"] < 40
    results = test_client.get(f"/api/results/{job_id}").json()
    assert results["total_count"] == status["processed_urls"]
    assert test_client.post(f"/api/process/cancel/{job_id}").status_code == 409


def test_options_are_clamped_to_server_limits(test_client, fixture_server, allow_loopback, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "max_concurrency_per_job", 4)
    monkeypatch.setattr(settings, "max_timeout_seconds", 3)
    monkeypatch.setattr(settings, "max_retries", 0)
    job_id = upload(test_client, [fixture_server.url("/ok")])["job_id"]
    response = test_client.post(f"/api/process/start/{job_id}", json={"concurrent": 500, "timeout": 60, "retry_count": 5})
    assert response.json()["config"]["concurrent"] == 4
    assert response.json()["config"]["timeout"] == 3
    assert response.json()["config"]["retry_count"] == 0
    wait_until_done(test_client, job_id)


def test_concurrent_job_limit(test_client, fixture_server, allow_loopback, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_concurrent_jobs", 1)
    slow = upload(test_client, [fixture_server.url(f"/bulk/{i}?delay=0.5") for i in range(4)])["job_id"]
    other = upload(test_client, [fixture_server.url("/ok")])["job_id"]
    assert test_client.post(f"/api/process/start/{slow}", json={"concurrent": 1, "batch_size": 1}).status_code == 200
    second = test_client.post(f"/api/process/start/{other}", json={})
    assert second.status_code == 429
    assert second.headers["retry-after"] == "60"
    test_client.post(f"/api/process/cancel/{slow}")
    wait_until_done(test_client, slow)


def test_private_targets_are_blocked_in_the_web_app(test_client, fixture_server):
    job_id = upload(test_client, [fixture_server.url("/ok"), "http://169.254.169.254/latest/meta-data/"])["job_id"]
    test_client.post(f"/api/process/start/{job_id}", json={})
    assert wait_until_done(test_client, job_id)["status"] == "completed"
    rows = test_client.get(f"/api/results/{job_id}").json()["results"]
    assert {r["error_category"] for r in rows} == {"blocked_error"}
    assert fixture_server.total_requests == 0


def test_upload_rate_limit_per_client(test_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "rate_limit_uploads_per_minute", 2)
    statuses = []
    for i in range(3):
        response = test_client.post(
            "/api/upload/",
            files={"file": ("a.csv", b"url\nhttps://example.com\n", "text/csv")},
            # Regression: the first X-Forwarded-For entry was trusted, so a client could
            # send a new value with every request and never be limited.
            headers={"X-Forwarded-For": f"203.0.113.{i}"},
        )
        statuses.append(response.status_code)
    assert statuses == [200, 200, 429]
    assert 0 < int(response.headers["retry-after"]) <= 61
    assert "Rate limit exceeded" in response.json()["detail"]


def test_forwarded_for_used_only_with_trusted_proxies(test_client, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "rate_limit_uploads_per_minute", 1)
    monkeypatch.setattr(settings, "trusted_proxy_hops", 1)
    statuses = [
        test_client.post(
            "/api/upload/",
            files={"file": ("a.csv", b"url\nhttps://example.com\n", "text/csv")},
            headers={"X-Forwarded-For": f"198.51.100.7, 203.0.113.{i}"},
        ).status_code
        for i in range(3)
    ]
    assert statuses == [200, 200, 200]  # the proxy-added (right-most) address differs each time


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/api/process/status/not-a-job"),
        ("post", "/api/process/cancel/not-a-job"),
        ("get", "/api/results/not-a-job"),
        ("get", "/api/results/not-a-job/export"),
        ("get", "/api/stats/not-a-job"),
        ("get", "/api/results/00000000-0000-4000-8000-000000000000"),
    ],
)
def test_unknown_or_malformed_job_ids(test_client, method, path):
    assert getattr(test_client, method)(path).status_code == 404


def test_unknown_job_sse(test_client):
    with test_client.stream("GET", "/api/sse/progress/nope") as stream:
        lines = [line for line in stream.iter_lines() if line]
    assert json.loads(lines[0][6:]) == {"error": "Job not found"}


def test_job_listing_is_not_exposed(test_client):
    """Listing every job ID would let anyone read other people's results."""
    assert test_client.get("/api/process/jobs").status_code in (404, 405)


def test_index_page_is_self_contained(test_client):
    response = test_client.get("/")
    assert response.status_code == 200
    assert "cdn." not in response.text and "https://cdn" not in response.text
    assert response.headers["content-security-policy"].startswith("default-src 'self'")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    for asset in ("/static/css/styles.css", "/static/js/app.js", "/static/js/charts.js"):
        assert test_client.get(asset).status_code == 200


def test_frontend_never_injects_html():
    """Regression: result URLs and messages were inserted with innerHTML (stored XSS)."""
    for script in ("app.js", "charts.js"):
        source = (STATIC / "js" / script).read_text(encoding="utf-8")
        assert "innerHTML" not in source and "insertAdjacentHTML" not in source


def test_health_endpoints(test_client):
    assert test_client.get("/health").json()["status"] == "healthy"
    assert test_client.get("/health/live").json() == {"status": "alive"}
    assert test_client.get("/health/ready").json() == {"status": "ready"}
    assert "jobs" in test_client.get("/health/detailed").json()
    metrics = test_client.get("/metrics")
    assert metrics.status_code == 200 and "urls_checked_total" in metrics.text


def test_cors_disabled_by_default(test_client):
    response = test_client.options(
        "/api/upload/", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}
    )
    assert "access-control-allow-origin" not in {k.lower() for k in response.headers}


def test_production_settings():
    settings = Settings(env="production", allowed_origins="https://a.example, https://b.example")
    assert settings.docs_enabled is False
    assert settings.cors_origins == ["https://a.example", "https://b.example"]
    assert Settings(env="production", allowed_origins="*").validate_production_config()[0].startswith("CRITICAL")
    with pytest.raises(ValueError):
        Settings(env="prod")


def test_empty_directory_settings_use_the_default():
    """UPLOAD_DIR= copied from .env.example used to store uploads in the current directory."""
    settings = Settings(upload_dir="", export_dir="  ")
    assert settings.upload_dir.endswith("uploads") and Path(settings.upload_dir).is_absolute()
    assert settings.export_dir.endswith("exports") and Path(settings.export_dir).is_absolute()
