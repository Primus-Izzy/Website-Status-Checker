"""Desktop GUI logic that does not need a display (controllers, models, utilities)."""

import json
import time

import pandas as pd
import pytest

from website_status_checker.core.batch import InputFileError, progress_path_for, read_results_csv
from website_status_checker.desktop.controllers.export_controller import ExportController
from website_status_checker.desktop.controllers.file_controller import FileController, default_output_path
from website_status_checker.desktop.controllers.process_controller import ProcessController
from website_status_checker.desktop.models.app_state import AppState, StateManager
from website_status_checker.desktop.models.config import DesktopConfig
from website_status_checker.desktop.models.results import matches_filter, result_status, result_to_values, status_tag
from website_status_checker.desktop.utils import formatters, validators

pytestmark = [pytest.mark.unit]


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------

class TestStateManager:
    def test_loading_another_file_is_allowed_when_idle(self):
        """Regression: READY/COMPLETED/ERROR -> LOADING raised, so a second file could not be opened."""
        for state_path in (
            [AppState.LOADING, AppState.READY],
            [AppState.LOADING, AppState.READY, AppState.PROCESSING, AppState.COMPLETED],
            [AppState.LOADING, AppState.READY, AppState.PROCESSING, AppState.ERROR],
        ):
            manager = StateManager()
            for state in state_path:
                manager.set_state(state)
            assert manager.can_load_file()
            manager.set_state(AppState.LOADING)

    def test_no_new_file_while_running_or_paused(self):
        manager = StateManager()
        for state in (AppState.LOADING, AppState.READY, AppState.PROCESSING):
            manager.set_state(state)
        assert not manager.can_load_file()
        with pytest.raises(ValueError):
            manager.set_state(AppState.LOADING)
        manager.set_state(AppState.PAUSED)
        assert not manager.can_load_file() and manager.can_resume_processing() and manager.can_stop_processing()

    def test_rerun_after_completion_and_stop(self):
        manager = StateManager()
        for state in (AppState.LOADING, AppState.READY, AppState.PROCESSING, AppState.COMPLETED):
            manager.set_state(state)
        assert manager.can_start_processing()
        manager.set_state(AppState.PROCESSING)
        manager.set_state(AppState.READY)  # stopped by the user
        assert manager.can_start_processing()

    def test_callbacks(self):
        manager = StateManager()
        seen = []
        manager.register_callback(lambda old, new, message: seen.append((old, new, message)))
        manager.set_state(AppState.LOADING, "go")
        assert seen == [(AppState.IDLE, AppState.LOADING, "go")]


# ---------------------------------------------------------------------------
# Configuration, formatting and validation
# ---------------------------------------------------------------------------

class TestDesktopConfig:
    def test_save_and_load(self, temp_dir, monkeypatch):
        monkeypatch.setattr(DesktopConfig, "get_config_file", classmethod(lambda cls: temp_dir / "config.json"))
        config = DesktopConfig()
        config.update_processing_settings(batch_size=500, concurrent=20, verify_ssl=False)
        config.update_window_geometry(900, 700, 10, 20)
        config.save()
        loaded = DesktopConfig.load()
        assert (loaded.last_batch_size, loaded.last_concurrent, loaded.verify_ssl) == (500, 20, False)
        assert (loaded.window_width, loaded.window_y) == (900, 20)

    def test_unknown_or_corrupt_files_fall_back_to_defaults(self, temp_dir, monkeypatch):
        path = temp_dir / "config.json"
        monkeypatch.setattr(DesktopConfig, "get_config_file", classmethod(lambda cls: path))
        path.write_text(json.dumps({"last_batch_size": 250, "removed_option": True}))
        assert DesktopConfig.load().last_batch_size == 250  # unknown keys from older versions are ignored
        path.write_text("{not json")
        assert DesktopConfig.load() == DesktopConfig()


class TestFormatters:
    def test_format_time(self):
        assert formatters.format_time(3661) == "01:01:01"
        assert formatters.format_time(-1) == "--:--:--"
        assert formatters.format_time(90000) == "25:00:00"  # regression: days were dropped ("01:00:00")

    def test_other_formatters(self):
        assert formatters.format_rate(12.345) == "12.3 URLs/sec"
        assert formatters.format_percentage(1, 4) == "25.0%"
        assert formatters.format_percentage(1, 0) == "0%"
        assert formatters.format_number(1234567) == "1,234,567"
        assert formatters.format_response_time(250) == "250 ms"
        assert formatters.format_response_time(2500) == "2.50 s"
        assert formatters.truncate_text("abcdefghij", 6) == "abc..."
        assert formatters.format_file_size(2048) == "2.0 KB"


class TestValidators:
    @pytest.mark.parametrize(
        "func, good, bad",
        [
            (validators.validate_batch_size, 1000, 50),
            (validators.validate_concurrent, 100, 0),
            (validators.validate_timeout, 10, 1),
            (validators.validate_retry_count, 2, -1),
            (validators.validate_column_name, "url", ""),
        ],
    )
    def test_ranges(self, func, good, bad):
        assert func(good) == (True, None)
        ok, message = func(bad)
        assert ok is False and message

    def test_file_path(self, temp_dir):
        csv_file = temp_dir / "a.csv"
        csv_file.write_text("url\nhttps://example.com\n")
        assert validators.validate_file_path(str(csv_file)) == (True, None)
        assert validators.validate_file_path(str(temp_dir / "missing.csv"))[0] is False


# ---------------------------------------------------------------------------
# Controllers
# ---------------------------------------------------------------------------

class TestFileController:
    def test_csv_excel_and_text_files(self, temp_dir):
        controller = FileController()
        csv_file = temp_dir / "sites.csv"
        pd.DataFrame({"Name": ["a", "b"], "Website": ["https://a.example.org", "https://b.example.org"]}).to_csv(
            csv_file, index=False
        )
        assert controller.load_file(csv_file) == (["Name", "Website"], 2, "Website")
        assert controller.has_column("website") and not controller.has_column("email")

        xlsx = temp_dir / "sites.xlsx"
        pd.DataFrame({"url": ["https://a.example.org"]}).to_excel(xlsx, index=False)
        assert controller.load_file(xlsx) == (["url"], 1, "url")

        # Regression: text files were parsed as CSV, so their first URL became a column name.
        txt = temp_dir / "sites.txt"
        txt.write_text("https://a.example.org\nhttps://b.example.org\n\nhttps://c.example.org\n")
        assert controller.load_file(txt) == ([], 3, None)
        assert controller.has_column("url")

    def test_errors(self, temp_dir):
        controller = FileController()
        with pytest.raises(InputFileError):
            controller.load_file(temp_dir / "missing.csv")
        (temp_dir / "notes.pdf").write_text("x")
        with pytest.raises(InputFileError):
            controller.load_file(temp_dir / "notes.pdf")
        (temp_dir / "empty.csv").write_text("url\n")
        with pytest.raises(InputFileError, match="no rows"):
            controller.load_file(temp_dir / "empty.csv")

    @pytest.mark.parametrize(
        "name, expected",
        [("a.csv", "a_results.csv"), ("a.txt", "a_results.csv"), ("a.xlsx", "a_results.xlsx"), ("a.xls", "a_results.xlsx")],
    )
    def test_default_output_path(self, temp_dir, name, expected):
        """Regression: .txt and .xls inputs got a results path the writer could not produce."""
        assert default_output_path(temp_dir / name) == temp_dir / expected


class TestExportController:
    ROWS = [
        {"url": "https://a.example.org", "status_result": "active", "status_code": 200, "error_category": "",
         "error_message": "", "response_time": 0.12, "final_url": "https://a.example.org/", "extra": 1},
        {"url": "bad", "status_result": "invalid_url", "status_code": 0, "error_category": "invalid_url_error",
         "error_message": "Invalid host name: bad", "response_time": 0.0, "final_url": "", "extra": float("nan")},
    ]

    @pytest.mark.parametrize("suffix", [".csv", ".xlsx", ".json"])
    def test_export_formats(self, temp_dir, suffix):
        path = ExportController().export(self.ROWS, temp_dir / f"out{suffix}")
        if suffix == ".csv":
            frame = pd.read_csv(path)
        elif suffix == ".xlsx":
            frame = pd.read_excel(path)
        else:
            frame = pd.DataFrame(json.loads(path.read_text()))
        assert list(frame.columns[:3]) == ["url", "status_result", "status_code"]
        assert frame["status_result"].tolist() == ["active", "invalid_url"]

    def test_export_errors(self, temp_dir):
        with pytest.raises(ValueError):
            ExportController().export([], temp_dir / "out.csv")
        with pytest.raises(ValueError):
            ExportController().export(self.ROWS, temp_dir / "out.txt")


class TestResultRows:
    def test_status_tags(self):
        """Regression: 'active' in 'inactive' was true, so inactive rows were shown as active."""
        assert status_tag("inactive") == "inactive"
        assert status_tag("active") == "active"
        assert status_tag("timeout") == "error"

    def test_filters(self):
        rows = [
            {"url": "https://a.example.org", "status_result": "active", "error_message": ""},
            {"url": "https://b.example.org", "status_result": "inactive", "error_message": "HTTP 404 Not Found"},
            {"url": "https://c.example.org", "status_result": "timeout", "error_message": "No response"},
            {"url": "x", "status_result": "invalid_url", "error_message": "Invalid host name: x"},
        ]
        assert [r["url"] for r in rows if matches_filter(r, "Error", "")] == ["https://c.example.org", "x"]
        assert [r["url"] for r in rows if matches_filter(r, "All", "404")] == ["https://b.example.org"]
        assert result_status({"status": "ACTIVE"}) == "active"  # results from 1.0 files

    def test_values(self):
        row = {"url": "https://a.example.org", "status_result": "invalid_url", "status_code": "200",
               "response_time": "0.25", "error_message": float("nan"), "final_url": "https://a.example.org/"}
        assert result_to_values(row) == ("https://a.example.org", "invalid url", 200, "250 ms", "",
                                         "https://a.example.org/")


class TestProcessController:
    def _run_until(self, controller, terminal=("complete", "stopped", "paused", "error"), timeout=30):
        messages = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            update = controller.get_progress_update()
            if update is None:
                time.sleep(0.02)
                continue
            messages.append(update)
            if update["type"] in terminal:
                controller.wait(5)
                return messages
        raise AssertionError(f"no terminal message; got {[m['type'] for m in messages]}")

    def test_full_run(self, fixture_server, allow_loopback, temp_dir):
        urls = [fixture_server.url("/ok"), fixture_server.url("/status/404"), "not a url"]
        input_file = temp_dir / "in.txt"
        input_file.write_text("\n".join(urls) + "\n")
        output = default_output_path(input_file)
        controller = ProcessController()
        controller.start_processing(input_file, output, {"batch_size": 2, "concurrent": 2, "retry_count": 0})
        messages = self._run_until(controller)
        assert messages[0]["type"] == "started" and messages[0]["data"]["total_urls"] == 3
        final = messages[-1]
        assert final["type"] == "complete", final
        data = final["data"]
        assert (data["total"], data["processed"], data["active"], data["inactive"], data["errors"]) == (3, 3, 1, 1, 1)
        assert data["error_breakdown"] == {"http_error": 1, "invalid_url_error": 1}
        assert read_results_csv(output)["status_result"].tolist() == ["active", "inactive", "invalid_url"]
        assert not controller.is_running()

    def test_pause_and_resume_without_duplicates(self, fixture_server, allow_loopback, temp_dir):
        """The Pause button used to show 'Not Implemented'; it now pauses after a batch and resumes."""
        urls = [fixture_server.url(f"/bulk/{i}?delay=0.1") for i in range(24)]
        input_file = temp_dir / "in.csv"
        pd.DataFrame({"url": urls}).to_csv(input_file, index=False)
        output = temp_dir / "out.csv"
        config = {"batch_size": 4, "concurrent": 2, "retry_count": 0, "url_column": "url"}

        controller = ProcessController()
        controller.start_processing(input_file, output, config)
        time.sleep(0.4)
        controller.pause_processing()
        paused = self._run_until(controller)[-1]
        assert paused["type"] == "paused"
        assert 0 < paused["data"]["processed"] < 24
        assert progress_path_for(output).exists()

        controller.start_processing(input_file, output, config, resume=True)
        done = self._run_until(controller)[-1]
        assert done["type"] == "complete"
        assert done["data"]["resumed"] == paused["data"]["processed"]
        assert read_results_csv(output)["url"].tolist() == urls

    def test_stop(self, fixture_server, allow_loopback, temp_dir):
        input_file = temp_dir / "in.csv"
        pd.DataFrame({"url": [fixture_server.url(f"/bulk/{i}?delay=0.2") for i in range(20)]}).to_csv(input_file, index=False)
        controller = ProcessController()
        controller.start_processing(input_file, temp_dir / "out.csv", {"batch_size": 2, "concurrent": 2, "retry_count": 0})
        time.sleep(0.3)
        controller.stop_processing()
        assert self._run_until(controller)[-1]["type"] == "stopped"

    def test_error_is_reported(self, temp_dir):
        input_file = temp_dir / "in.csv"
        pd.DataFrame({"other": ["x"]}).to_csv(input_file, index=False)
        controller = ProcessController()
        controller.start_processing(input_file, temp_dir / "out.csv", {"url_column": "url"})
        final = self._run_until(controller)[-1]
        assert final["type"] == "error" and "Column 'url' not found" in final["data"]["message"]

    def test_cannot_start_twice(self, fixture_server, allow_loopback, temp_dir):
        input_file = temp_dir / "in.csv"
        pd.DataFrame({"url": [fixture_server.url(f"/bulk/{i}?delay=0.3") for i in range(6)]}).to_csv(input_file, index=False)
        controller = ProcessController()
        controller.start_processing(input_file, temp_dir / "out.csv", {"batch_size": 1, "concurrent": 1})
        with pytest.raises(RuntimeError):
            controller.start_processing(input_file, temp_dir / "out2.csv", {})
        controller.stop_processing()
        self._run_until(controller)
