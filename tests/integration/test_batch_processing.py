"""Integration tests: BatchProcessor reading real files and checking the fixture server."""

import json
from pathlib import Path

import pandas as pd
import pytest

from website_status_checker.core.batch import BatchConfig, BatchProcessor, read_results_csv

pytestmark = [pytest.mark.integration]


def fixture_urls(server):
    return [
        server.url("/ok"),
        server.url("/redirect/2"),
        server.url("/status/404"),
        server.url("/status/500"),
        "not a url",
        server.url("/ok", host="ok.example.net"),
    ]


EXPECTED = ["active", "active", "inactive", "inactive", "invalid_url", "active"]


def config(**overrides) -> BatchConfig:
    values = dict(batch_size=2, max_concurrent=3, timeout=5, retry_count=0, allow_private_networks=True)
    values.update(overrides)
    return BatchConfig(**values)


def processor_with_resolver(cfg, resolver) -> BatchProcessor:
    processor = BatchProcessor(cfg)
    processor.checker._resolver = resolver
    return processor


@pytest.mark.parametrize("input_suffix", [".csv", ".xlsx", ".txt"])
@pytest.mark.parametrize("output_suffix", [".csv", ".json", ".xlsx"])
async def test_input_and_output_formats(fixture_server, resolver, temp_dir, input_suffix, output_suffix):
    urls = fixture_urls(fixture_server)
    input_file = temp_dir / f"in{input_suffix}"
    if input_suffix == ".csv":
        pd.DataFrame({"url": urls}).to_csv(input_file, index=False)
    elif input_suffix == ".xlsx":
        pd.DataFrame({"url": urls}).to_excel(input_file, index=False)
    else:
        input_file.write_text("\n".join(urls) + "\n", encoding="utf-8")
    output = temp_dir / f"out{output_suffix}"

    stats = await processor_with_resolver(config(), resolver).process_file(input_file, output)

    if output_suffix == ".csv":
        rows = read_results_csv(output).to_dict(orient="records")
    elif output_suffix == ".json":
        rows = json.loads(output.read_text(encoding="utf-8"))
    else:
        rows = pd.read_excel(output, dtype=str).fillna("").to_dict(orient="records")
    assert [r["url"] for r in rows] == urls
    assert [r["status_result"] for r in rows] == EXPECTED
    assert [int(r["status_code"]) for r in rows] == [200, 200, 404, 500, 0, 200]
    assert rows[1]["final_url"] == fixture_server.url("/ok")
    assert stats.total_input_urls == len(urls)
    assert (stats.active_websites, stats.inactive_websites, stats.error_websites) == (3, 2, 1)


async def test_batch_size_controls_number_of_batches(fixture_server, resolver, temp_dir):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": [fixture_server.url(f"/bulk/{i}") for i in range(23)]}).to_csv(input_file, index=False)
    sizes = []
    processor = processor_with_resolver(config(batch_size=5), resolver)
    processor.progress_callback = lambda stats, results: sizes.append(len(results))
    stats = await processor.process_file(input_file, temp_dir / "out.csv")
    assert sizes == [5, 5, 5, 5, 3]
    assert stats.total_batches == 5 and stats.batches_processed == 5


async def test_report(fixture_server, resolver, temp_dir):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": fixture_urls(fixture_server)}).to_csv(input_file, index=False)
    processor = processor_with_resolver(config(), resolver)
    await processor.process_file(input_file, temp_dir / "out.csv")
    report = processor.generate_report(temp_dir / "report.json")
    assert json.loads(Path(temp_dir / "report.json").read_text())["processing_summary"]["processed_urls"] == 6
    assert report["checker_stats"]["total_checked"] == 6


async def test_private_addresses_blocked_by_default(fixture_server, temp_dir):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": [fixture_server.url("/ok")]}).to_csv(input_file, index=False)
    await BatchProcessor(BatchConfig(retry_count=0)).process_file(input_file, temp_dir / "out.csv")
    row = read_results_csv(temp_dir / "out.csv").iloc[0]
    assert row["status_result"] == "invalid_url"
    assert row["error_category"] == "blocked_error"
    assert fixture_server.total_requests == 0
