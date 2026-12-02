"""The example script and sample input in examples/ work as documented."""

import asyncio
import importlib.util
from pathlib import Path

import pandas as pd
import pytest

from website_status_checker.core.batch import inspect_input_file, read_results_csv

pytestmark = [pytest.mark.e2e]

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


@pytest.fixture(scope="module")
def example():
    spec = importlib.util.spec_from_file_location("library_usage", EXAMPLES / "library_usage.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sample_input(example):
    info = inspect_input_file(EXAMPLES / "sample_websites.csv")
    assert info.columns == ["url"] and info.rows == 20


def test_check_urls(example, fixture_server, allow_loopback, capsys):
    asyncio.run(example.check_urls([fixture_server.url("/ok"), fixture_server.url("/status/404")]))
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("active") and " 200 " in out[0]
    assert out[1].startswith("inactive") and "HTTP 404 Not Found" in out[1]


def test_check_file(example, fixture_server, allow_loopback, temp_dir, capsys):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": [fixture_server.url("/ok"), "not a url", fixture_server.url("/redirect/1")]}).to_csv(
        input_file, index=False
    )
    output = temp_dir / "out.csv"
    asyncio.run(example.check_file(input_file, output, batch_size=2, retry_count=0))
    assert read_results_csv(output)["status_result"].tolist() == ["active", "invalid_url", "active"]
    assert "Done: 2 active, 0 inactive, 1 errors/timeouts/invalid" in capsys.readouterr().out
