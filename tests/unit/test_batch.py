"""Unit tests for BatchProcessor (network calls are faked at WebsiteStatusChecker._fetch)."""

import json
import logging
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest

from website_status_checker.core.batch import (
    RESULT_COLUMNS,
    BatchConfig,
    BatchProcessor,
    InputFileError,
    ProcessingStats,
    partial_path_for,
    progress_path_for,
    read_results_csv,
)
from website_status_checker.core.checker import StatusResult, _Response


async def fake_fetch(url: str) -> _Response:
    """'down' URLs answer 404, everything else 200."""
    return _Response(status=404 if "down" in url else 200, reason="", url=url, retry_after=None)


def write_csv(path: Path, urls, column: str = "url") -> Path:
    pd.DataFrame({column: urls}).to_csv(path, index=False)
    return path


@pytest.mark.unit
class TestBatchConfig:
    def test_defaults_write_every_row(self):
        config = BatchConfig()
        assert (config.batch_size, config.max_concurrent, config.timeout, config.retry_count) == (1000, 100, 10, 2)
        assert config.verify_ssl is True
        assert config.include_inactive is True and config.include_errors is True
        assert config.allow_private_networks is False

    @pytest.mark.parametrize("kwargs", [{"batch_size": 0}, {"max_concurrent": 0}, {"timeout": 0}, {"retry_count": -1}])
    def test_validation(self, kwargs):
        with pytest.raises(ValueError):
            BatchConfig(**kwargs)


@pytest.mark.unit
class TestProcessingStats:
    def test_initial(self):
        stats = ProcessingStats()
        assert (stats.total_input_urls, stats.batches_processed, stats.processed) == (0, 0, 0)
        assert stats.completion_percentage == 0.0 and stats.success_rate == 0.0

    def test_completion_by_rows_or_batches(self):
        assert ProcessingStats(total_batches=10, batches_processed=5).completion_percentage == 50.0
        assert ProcessingStats(total_input_urls=200, active_websites=50).completion_percentage == 25.0

    def test_success_rate(self):
        assert ProcessingStats(active_websites=75, inactive_websites=20, error_websites=5).success_rate == 75.0


@pytest.mark.unit
class TestBatchProcessorInitialization:
    def test_checker_inherits_config(self):
        processor = BatchProcessor(BatchConfig(max_concurrent=50, timeout=15, verify_ssl=False, limit_per_host=3))
        assert processor.checker.max_concurrent == 50
        assert processor.checker.timeout == 15
        assert processor.checker.verify_ssl is False
        assert processor.checker.limit_per_host == 3

    def test_logger_filters_do_not_accumulate(self):
        """Regression: every BatchProcessor added a filter to the shared module logger."""
        logger = logging.getLogger("website_status_checker.core.batch")
        before = len(logger.filters)
        for _ in range(20):
            BatchProcessor(BatchConfig())
        assert len(logger.filters) == before


@pytest.mark.unit
class TestFileReading:
    def test_read_csv_batches(self, temp_dir):
        csv_file = write_csv(temp_dir / "in.csv", [f"https://site{i}.example.org" for i in range(25)])
        batches = list(BatchProcessor(BatchConfig(batch_size=10)).read_input_file(csv_file))
        assert [len(b) for b in batches] == [10, 10, 5]

    def test_custom_and_case_insensitive_column(self, temp_dir):
        csv_file = write_csv(temp_dir / "in.csv", ["https://a.example.org", "https://b.example.org"], column="Website")
        processor = BatchProcessor(BatchConfig())
        assert list(processor.read_input_file(csv_file, url_column="Website")) == [
            ["https://a.example.org", "https://b.example.org"]
        ]
        assert len(list(processor.read_input_file(csv_file, url_column="website"))[0]) == 2

    def test_utf8_bom_header(self, temp_dir):
        """Excel's 'CSV UTF-8' export starts with a BOM, which used to hide the 'url' column."""
        csv_file = temp_dir / "bom.csv"
        csv_file.write_bytes("﻿url\nhttps://a.example.org\n".encode("utf-8"))
        assert list(BatchProcessor(BatchConfig()).read_input_file(csv_file)) == [["https://a.example.org"]]

    def test_missing_column_raises(self, temp_dir):
        """Regression: a missing column was logged and the run 'completed' with zero URLs."""
        csv_file = write_csv(temp_dir / "in.csv", ["x"], column="other")
        with pytest.raises(InputFileError, match="Column 'url' not found"):
            list(BatchProcessor(BatchConfig()).read_input_file(csv_file))

    def test_unsupported_and_missing_files(self, temp_dir):
        processor = BatchProcessor(BatchConfig())
        (temp_dir / "in.pdf").write_text("x")
        with pytest.raises(InputFileError):
            list(processor.read_input_file(temp_dir / "in.pdf"))
        with pytest.raises(Exception):
            list(processor.read_input_file(temp_dir / "missing.csv"))

    def test_text_and_excel_inputs(self, temp_dir):
        txt = temp_dir / "in.txt"
        txt.write_text("https://a.example.org\n\nhttps://b.example.org\n")
        xlsx = temp_dir / "in.xlsx"
        pd.DataFrame({"url": ["https://a.example.org", None, "https://b.example.org"]}).to_excel(xlsx, index=False)
        processor = BatchProcessor(BatchConfig())
        assert list(processor.read_input_file(txt)) == [["https://a.example.org", "https://b.example.org"]]
        assert list(processor.read_input_file(xlsx)) == [["https://a.example.org", "https://b.example.org"]]
        assert processor.count_input_rows(xlsx) == 3
        assert processor.count_input_rows(txt) == 2

    def test_count_rows_handles_quoted_newlines(self, temp_dir):
        csv_file = temp_dir / "in.csv"
        csv_file.write_text('url,note\nhttps://a.example.org,"line one\nline two"\nhttps://b.example.org,x\n')
        assert BatchProcessor(BatchConfig()).count_input_rows(csv_file) == 2


@pytest.mark.unit
class TestResultSaving:
    def test_csv_uses_plain_values(self, temp_dir, mock_check_result, mock_error_result):
        """Regression: CSV output contained 'StatusResult.ACTIVE' and 'None'."""
        output = temp_dir / "results.csv"
        BatchProcessor(BatchConfig()).save_results_batch([mock_check_result, mock_error_result], output, append=False)
        df = read_results_csv(output)
        assert list(df.columns) == RESULT_COLUMNS
        assert df["status_result"].tolist() == ["active", "error"]
        assert df["error_category"].tolist() == ["", "dns_error"]

    def test_append(self, temp_dir, mock_check_result):
        output = temp_dir / "results.csv"
        processor = BatchProcessor(BatchConfig())
        processor.save_results_batch([mock_check_result], output, append=False)
        processor.save_results_batch([mock_check_result], output, append=True)
        assert len(pd.read_csv(output)) == 2

    def test_filters(self, temp_dir, mock_check_result, mock_error_result):
        output = temp_dir / "results.csv"
        processor = BatchProcessor(BatchConfig(include_inactive=False, include_errors=False))
        processor.save_results_batch([mock_check_result, mock_error_result], output, append=False)
        assert len(pd.read_csv(output)) == 1

    @pytest.mark.parametrize("suffix", [".json", ".xlsx"])
    def test_json_and_excel(self, temp_dir, suffix, mock_check_result):
        output = temp_dir / f"results{suffix}"
        BatchProcessor(BatchConfig()).save_results_batch([mock_check_result], output, append=False)
        if suffix == ".json":
            data = json.loads(output.read_text())
            assert data[0]["status_result"] == "active" and data[0]["status_code"] == 200
        else:
            assert pd.read_excel(output)["status_result"].tolist() == ["active"]

    def test_unsupported_output_format_raises(self, temp_dir, mock_check_result):
        """Regression: unsupported formats were logged and the results silently lost."""
        with pytest.raises(ValueError, match="Unsupported output format"):
            BatchProcessor(BatchConfig()).save_results_batch([mock_check_result], temp_dir / "results.txt")


@pytest.mark.unit
class TestProcessFile:
    async def test_every_row_is_written_by_default(self, temp_dir):
        """Regression: invalid rows were never written and errors were dropped by default."""
        rows = ["https://up.example.org", "https://down.example.org", "", "not a url", "https://up.example.org"]
        csv_file = write_csv(temp_dir / "in.csv", rows)
        output = temp_dir / "out.csv"
        processor = BatchProcessor(BatchConfig(batch_size=2, retry_count=0))
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch):
            stats = await processor.process_file(csv_file, output)
        df = read_results_csv(output)
        assert len(df) == len(rows)
        assert df["status_result"].tolist() == ["active", "inactive", "invalid_url", "invalid_url", "active"]
        assert df["error_message"][2] == "Empty URL"
        assert (stats.total_input_urls, stats.processed, stats.batches_processed, stats.total_batches) == (5, 5, 3, 3)
        assert (stats.active_websites, stats.inactive_websites, stats.error_websites) == (2, 1, 2)
        assert not progress_path_for(output).exists()

    async def test_total_is_counted_when_streaming(self, temp_dir):
        """Regression: memory-efficient mode reported 'Total URLs processed: 0'."""
        csv_file = write_csv(temp_dir / "in.csv", [f"https://s{i}.example.org" for i in range(7)])
        processor = BatchProcessor(BatchConfig(batch_size=3, memory_efficient=True))
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch):
            stats = await processor.process_file(csv_file, temp_dir / "out.csv")
        assert stats.total_input_urls == 7

    async def test_active_only_filter(self, temp_dir):
        csv_file = write_csv(temp_dir / "in.csv", ["https://up.example.org", "https://down.example.org", "x"])
        output = temp_dir / "out.csv"
        processor = BatchProcessor(BatchConfig(include_inactive=False, include_errors=False))
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch):
            await processor.process_file(csv_file, output)
        assert read_results_csv(output)["url"].tolist() == ["https://up.example.org"]

    async def test_fresh_run_replaces_stale_output(self, temp_dir):
        """Regression: a run whose first batch wrote nothing appended to the previous run's file."""
        csv_file = write_csv(temp_dir / "in.csv", ["https://up.example.org"])
        output = temp_dir / "out.csv"
        output.write_text("url,status_result\nhttps://stale.example.org,active\n")
        processor = BatchProcessor(BatchConfig())
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch):
            await processor.process_file(csv_file, output)
        assert read_results_csv(output)["url"].tolist() == ["https://up.example.org"]

    @pytest.mark.parametrize("suffix", [".json", ".xlsx"])
    async def test_json_and_excel_outputs(self, temp_dir, suffix):
        csv_file = write_csv(temp_dir / "in.csv", ["https://up.example.org", "https://down.example.org"])
        output = temp_dir / f"out{suffix}"
        processor = BatchProcessor(BatchConfig(batch_size=1))
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch):
            await processor.process_file(csv_file, output)
        assert not partial_path_for(output).exists()
        if suffix == ".json":
            data = json.loads(output.read_text(encoding="utf-8"))
            assert [d["status_code"] for d in data] == [200, 404]
        else:
            assert pd.read_excel(output)["status_code"].tolist() == [200, 404]

    async def test_input_errors(self, temp_dir):
        processor = BatchProcessor(BatchConfig())
        with pytest.raises(FileNotFoundError):
            await processor.process_file(temp_dir / "missing.csv", temp_dir / "out.csv")
        csv_file = write_csv(temp_dir / "in.csv", ["x"], column="other")
        with pytest.raises(InputFileError):
            await BatchProcessor(BatchConfig()).process_file(csv_file, temp_dir / "out.csv")
        with pytest.raises(ValueError, match="Unsupported output format"):
            await BatchProcessor(BatchConfig()).process_file(csv_file, temp_dir / "out.txt")

    async def test_progress_callback_receives_cumulative_stats(self, temp_dir):
        csv_file = write_csv(temp_dir / "in.csv", [f"https://s{i}.example.org" for i in range(5)])
        seen = []

        async def callback(stats, results):
            seen.append((stats.processed, len(results)))

        processor = BatchProcessor(BatchConfig(batch_size=2), progress_callback=callback)
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch):
            await processor.process_file(csv_file, temp_dir / "out.csv")
        assert seen == [(2, 2), (4, 2), (5, 1)]

    async def test_dataframe(self, temp_dir):
        processor = BatchProcessor(BatchConfig(batch_size=5))
        df = pd.DataFrame({"url": [f"https://s{i}.example.org" for i in range(10)]})
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch):
            stats = await processor.process_dataframe(df, temp_dir / "out.csv")
        assert stats.batches_processed == 2
        assert len(read_results_csv(temp_dir / "out.csv")) == 10


@pytest.mark.unit
class TestResume:
    async def _run(self, csv_file, output, stop_after_batches=None, resume=False, batch_size=3):
        calls = {"batches": 0}

        def callback(stats, results):
            calls["batches"] += 1

        def should_stop():
            return stop_after_batches is not None and calls["batches"] >= stop_after_batches

        processor = BatchProcessor(BatchConfig(batch_size=batch_size), progress_callback=callback, should_stop=should_stop)
        with patch.object(processor.checker, "_fetch", side_effect=fake_fetch) as fetch:
            stats = await processor.process_file(csv_file, output, resume=resume)
        return processor, stats, fetch.call_count

    async def test_stop_and_resume_without_duplicates(self, temp_dir):
        urls = [f"https://site{i}.example.org" for i in range(10)]
        csv_file = write_csv(temp_dir / "in.csv", urls)
        output = temp_dir / "out.csv"

        first, _, _ = await self._run(csv_file, output, stop_after_batches=2)
        assert first.stopped is True
        assert progress_path_for(output).exists()
        assert len(read_results_csv(output)) == 6

        second, stats, requests = await self._run(csv_file, output, resume=True)
        assert second.stopped is False
        assert requests == 4  # only the remaining rows were checked
        df = read_results_csv(output)
        assert df["url"].tolist() == urls
        assert (stats.processed, stats.resumed_rows, stats.total_input_urls) == (10, 6, 10)
        assert not progress_path_for(output).exists()

    async def test_resume_truncates_rows_written_after_the_last_checkpoint(self, temp_dir):
        """A crash between writing a batch and saving progress must not duplicate rows."""
        urls = [f"https://site{i}.example.org" for i in range(6)]
        csv_file = write_csv(temp_dir / "in.csv", urls)
        output = temp_dir / "out.csv"
        await self._run(csv_file, output, stop_after_batches=1)
        with open(output, "a", encoding="utf-8") as handle:  # simulate a half-committed batch
            handle.write("https://site3.example.org,partial,row\n")
        await self._run(csv_file, output, resume=True)
        assert read_results_csv(output)["url"].tolist() == urls

    async def test_resume_with_changed_input_starts_over(self, temp_dir):
        csv_file = write_csv(temp_dir / "in.csv", [f"https://site{i}.example.org" for i in range(6)])
        output = temp_dir / "out.csv"
        await self._run(csv_file, output, stop_after_batches=1)
        write_csv(csv_file, [f"https://other{i}.example.org" for i in range(4)])
        _, stats, requests = await self._run(csv_file, output, resume=True)
        assert requests == 4 and stats.resumed_rows == 0
        assert len(read_results_csv(output)) == 4

    async def test_resume_json_output(self, temp_dir):
        urls = [f"https://site{i}.example.org" for i in range(7)]
        csv_file = write_csv(temp_dir / "in.csv", urls)
        output = temp_dir / "out.json"
        await self._run(csv_file, output, stop_after_batches=1, batch_size=2)
        assert partial_path_for(output).exists() and not output.exists()
        await self._run(csv_file, output, resume=True, batch_size=2)
        assert [row["url"] for row in json.loads(output.read_text())] == urls


@pytest.mark.unit
class TestReportGeneration:
    def test_generate_report(self, temp_dir):
        processor = BatchProcessor(BatchConfig())
        processor.stats.total_input_urls = 100
        processor.stats.active_websites = 75
        processor.stats.inactive_websites = 20
        processor.stats.error_websites = 5
        report = processor.generate_report(temp_dir / "report.json")
        assert (temp_dir / "report.json").exists()
        assert report["processing_summary"]["total_input_urls"] == 100
        assert report["processing_summary"]["processed_urls"] == 100
        assert report["processing_summary"]["active_websites"] == 75
        assert StatusResult.ACTIVE.value == "active"
