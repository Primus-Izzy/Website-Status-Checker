"""End-to-end tests of the command-line interface against the fixture server."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import pytest

from website_status_checker.cli.main import main
from website_status_checker.core import safety
from website_status_checker.core.batch import progress_path_for, read_results_csv
from tests.support.fixture_server import fixture_resolver

pytestmark = [pytest.mark.e2e]

HARNESS = Path(__file__).resolve().parent.parent / "support" / "run_cli_with_loopback.py"


def run_cli(*args: str) -> int:
    return asyncio.run(main([str(a) for a in args]))


@pytest.fixture
def idn_resolver(monkeypatch):
    """Resolve the fixture host names (including IDN ones) for code that uses the default resolver."""
    monkeypatch.setattr(safety, "DefaultResolver", lambda: fixture_resolver())


def scenario_rows(server):
    return [
        (server.url("/ok"), "active", 200, "", server.url("/ok")),
        (server.url("/redirect/2"), "active", 200, "", server.url("/ok")),
        (server.url("/loop-a"), "error", 0, "redirect_error", ""),
        (server.url("/status/403"), "inactive", 403, "http_error", server.url("/status/403")),
        (server.url("/status/404"), "inactive", 404, "http_error", server.url("/status/404")),
        (server.url("/status/410"), "inactive", 410, "http_error", server.url("/status/410")),
        (server.url("/status/500"), "inactive", 500, "http_error", server.url("/status/500")),
        (server.url("/unavailable"), "inactive", 503, "http_error", server.url("/unavailable")),
        (server.url("/rate-limited?retry_after=3600"), "inactive", 429, "http_error",
         server.url("/rate-limited?retry_after=3600")),
        (server.url("/slow?delay=5"), "timeout", 0, "timeout_error", ""),
        (server.url("/reset"), "error", 0, "connection_error", ""),
        (server.tls_url("/ok"), "error", 0, "ssl_error", ""),
        (server.url("/large"), "active", 200, "", server.url("/large")),
        (server.url("/pdf"), "active", 200, "", server.url("/pdf")),
        (server.url("/ok", host="münchen.example.net"), "active", 200, "", None),
        (server.url("/redirect-to?target=http://10.1.2.3/"), "error", 0, "blocked_error", ""),
        ("http://192.168.1.1/", "invalid_url", 0, "blocked_error", ""),
        ("mailto:someone@example.org", "invalid_url", 0, "invalid_url_error", ""),
        ("", "invalid_url", 0, "invalid_url_error", ""),
    ]


def check_rows(rows, expected):
    assert len(rows) == len(expected)
    for row, (url, status, code, category, final_url) in zip(rows, expected):
        assert row["url"] == url
        assert row["status_result"] == status, (url, row["error_message"])
        assert int(row["status_code"]) == code, url
        assert (row["error_category"] or "") == category, url
        if final_url is not None:
            assert (row["final_url"] or "") == final_url, url
        assert 0 <= float(row["response_time"]) < 2.5, url


def test_csv_to_csv_all_scenarios(fixture_server, allow_loopback, idn_resolver, temp_dir, capsys):
    expected = scenario_rows(fixture_server)
    input_file = temp_dir / "websites.csv"
    pd.DataFrame({"url": [r[0] for r in expected]}).to_csv(input_file, index=False)
    output = temp_dir / "results.csv"

    code = run_cli(input_file, "-o", output, "--timeout", "1.5", "--retry-count", "0", "--batch-size", "7")

    assert code == 0
    check_rows(read_results_csv(output).to_dict(orient="records"), expected)
    out = capsys.readouterr().out
    assert f"Rows checked:      {len(expected)}" in out
    assert "Active:            5 " in out
    assert not progress_path_for(output).exists()


def test_xlsx_with_custom_column_to_xlsx(fixture_server, allow_loopback, temp_dir):
    urls = [fixture_server.url("/ok"), fixture_server.url("/status/404"), "not a url"]
    input_file = temp_dir / "companies.xlsx"
    pd.DataFrame({"Company": ["A", "B", "C"], "Website URL": urls}).to_excel(input_file, index=False)
    output = temp_dir / "results.xlsx"

    assert run_cli(input_file, "-o", output, "--url-column", "website url", "--retry-count", "0") == 0

    df = pd.read_excel(output, dtype=str).fillna("")
    assert df["url"].tolist() == urls
    assert df["status_result"].tolist() == ["active", "inactive", "invalid_url"]


def test_txt_to_json_and_report(fixture_server, allow_loopback, temp_dir):
    urls = [fixture_server.url("/ok"), fixture_server.url("/created"), fixture_server.url("/status/410")]
    input_file = temp_dir / "urls.txt"
    input_file.write_text("\n".join(urls) + "\n\n")
    output = temp_dir / "results"  # no extension: --format decides

    assert run_cli(input_file, "-o", output, "--format", "json", "--report", temp_dir / "report.json") == 0

    data = json.loads((temp_dir / "results.json").read_text())
    assert [d["status_code"] for d in data] == [200, 201, 410]
    report = json.loads((temp_dir / "report.json").read_text())
    assert report["processing_summary"]["active_websites"] == 2


def test_active_only(fixture_server, allow_loopback, temp_dir):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": [fixture_server.url("/ok"), fixture_server.url("/status/404"), "x"]}).to_csv(
        input_file, index=False
    )
    assert run_cli(input_file, "-o", temp_dir / "out.csv", "--active-only") == 0
    assert read_results_csv(temp_dir / "out.csv")["url"].tolist() == [fixture_server.url("/ok")]


def test_concurrency_flags_are_respected(fixture_server, allow_loopback, temp_dir):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": [fixture_server.url(f"/bulk/{i}?delay=0.05") for i in range(30)]}).to_csv(
        input_file, index=False
    )
    assert run_cli(input_file, "-o", temp_dir / "out.csv", "--concurrent", "3", "--per-host", "50") == 0
    assert fixture_server.max_in_flight == 3
    fixture_server.reset_counters()
    assert run_cli(input_file, "-o", temp_dir / "out.csv", "--concurrent", "50", "--per-host", "4") == 0
    assert fixture_server.max_in_flight_by_host["127.0.0.1"] == 4


def test_usage_errors(temp_dir, capsys):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"other": ["x"]}).to_csv(input_file, index=False)

    assert run_cli(temp_dir / "missing.csv") == 2
    assert run_cli(input_file, "-o", temp_dir / "out.txt") == 2
    assert run_cli(input_file, "-o", temp_dir / "out.csv", "--concurrent", "0") == 2
    assert run_cli(input_file, "-o", input_file) == 2
    assert run_cli(input_file, "-o", temp_dir / "out.csv") == 1
    err = capsys.readouterr().err
    assert "Input file not found" in err
    assert "Unsupported output format '.txt'" in err
    assert "Column 'url' not found" in err
    assert not (temp_dir / "out.txt").exists()


def test_version(capsys):
    with pytest.raises(SystemExit) as excinfo:
        run_cli("--version")
    assert excinfo.value.code == 0
    assert "website-status-checker" in capsys.readouterr().out


def test_invalid_environment_default(monkeypatch, temp_dir, capsys):
    monkeypatch.setenv("DEFAULT_TIMEOUT", "not-a-number")
    assert run_cli(temp_dir / "x.csv") == 2
    assert "environment" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Interruption and --resume with the real console entry point
# ---------------------------------------------------------------------------

def _start_cli(args, cwd):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    return subprocess.Popen(
        [sys.executable, str(HARNESS), *map(str, args)],
        cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _wait_for_progress(progress_file: Path, minimum_rows: int, timeout: float = 60) -> int:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            rows = json.loads(progress_file.read_text())["rows_done"]
            if rows >= minimum_rows:
                return rows
        except (FileNotFoundError, ValueError, KeyError):
            pass
        time.sleep(0.05)
    raise AssertionError("the CLI did not record progress in time")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGKILL], ids=["SIGINT", "SIGKILL"])
def test_interrupt_and_resume(fixture_server, temp_dir, sig):
    total = 400
    urls = [fixture_server.url(f"/bulk/{i}?delay=0.02") for i in range(total)]
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": urls}).to_csv(input_file, index=False)
    output = temp_dir / "out.csv"
    args = [input_file, "-o", output, "--batch-size", "25", "--concurrent", "5", "--retry-count", "0"]

    process = _start_cli(args, temp_dir)
    done_before = _wait_for_progress(progress_path_for(output), 50)
    process.send_signal(sig)
    _, stderr = process.communicate(timeout=60)

    if sig == signal.SIGINT:
        assert process.returncode == 130, stderr
        assert "--resume" in stderr
    else:
        assert process.returncode == -signal.SIGKILL
    assert progress_path_for(output).exists()
    first_pass_requests = fixture_server.total_requests
    assert first_pass_requests < total

    process = _start_cli([*args, "--resume"], temp_dir)
    stdout, stderr = process.communicate(timeout=120)
    assert process.returncode == 0, stderr
    assert "from the previous run" in stdout

    df = read_results_csv(output)
    assert df["url"].tolist() == urls  # every row exactly once, in input order
    assert (df["status_result"] == "active").all()
    assert not progress_path_for(output).exists()
    # The resumed run only checked rows that were not committed before the signal.
    assert fixture_server.total_requests - first_pass_requests <= total - done_before
