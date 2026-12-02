"""Drive the real Tkinter window (skipped when Tkinter or a display is not available)."""

import gc
import time

import pandas as pd
import pytest

tk = pytest.importorskip("tkinter")

from website_status_checker.desktop.models.app_state import AppState  # noqa: E402

pytestmark = [pytest.mark.e2e]


@pytest.fixture
def window(monkeypatch, temp_dir):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    from website_status_checker.desktop import main_window as mw

    monkeypatch.setattr(mw.DesktopConfig, "get_config_file", classmethod(lambda cls: temp_dir / "desktop.json"))
    dialogs = []
    monkeypatch.setattr(mw.messagebox, "showinfo", lambda *a, **k: dialogs.append(("info",) + a))
    monkeypatch.setattr(mw.messagebox, "showerror", lambda *a, **k: dialogs.append(("error",) + a))
    monkeypatch.setattr(mw.messagebox, "showwarning", lambda *a, **k: dialogs.append(("warning",) + a))
    monkeypatch.setattr(mw.messagebox, "askyesno", lambda *a, **k: True)
    win = mw.MainWindow(root)
    win.dialogs = dialogs
    yield win
    win.shutdown()
    win.process_controller.wait(10)
    root.destroy()
    # Tk variables finalised later in another thread (e.g. a TestClient worker)
    # warn "main thread is not in main loop"; detach them from the destroyed
    # interpreter so their finalizer does nothing.
    for obj in gc.get_objects():
        if isinstance(obj, tk.Variable):
            obj._tk = None


def pump(window, condition, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        window.root.update()
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out in state {window.state_manager.current}; dialogs: {window.dialogs}")


def test_open_check_and_show_results(window, fixture_server, allow_loopback, temp_dir):
    urls = [fixture_server.url("/ok"), fixture_server.url("/status/404"), fixture_server.url("/redirect/1"), "not a url"]
    input_file = temp_dir / "companies.csv"
    pd.DataFrame({"Company": list("ABCD"), "Website": urls}).to_csv(input_file, index=False)

    window.open_file(input_file)
    pump(window, lambda: window.state_manager.current is AppState.READY)
    assert window.control_panel.url_column_var.get() == "Website"
    assert str(window.control_panel.start_button["state"]) == "normal"
    window.control_panel.retry_var.set(0)

    window._on_start_processing()
    pump(window, lambda: window.state_manager.current is AppState.COMPLETED)

    results = window.results_tab.get_all_results()
    assert [r["status_result"] for r in results] == ["active", "inactive", "active", "invalid_url"]
    tags = [window.results_tab.tree.item(item)["tags"][0] for item in window.results_tab.tree.get_children()]
    assert tags == ["active", "inactive", "active", "error"]
    stats_text = window.stats_tab.stats_text.get("1.0", "end")
    assert "Total URLs:              4" in stats_text  # regression: the tab read keys the controller never sent
    assert window.output_file.exists()
    assert window.dialogs[-1][1] == "Processing complete"

    # A second file can be opened after a run (used to raise an invalid state transition).
    second = temp_dir / "more.txt"
    second.write_text(fixture_server.url("/ok") + "\n")
    window.open_file(second)
    pump(window, lambda: window.state_manager.current is AppState.READY)
    assert window.output_file.name == "more_results.csv"


def test_pause_and_resume(window, fixture_server, allow_loopback, temp_dir):
    urls = [fixture_server.url(f"/bulk/{i}?delay=0.05") for i in range(250)]
    input_file = temp_dir / "slow.csv"
    pd.DataFrame({"url": urls}).to_csv(input_file, index=False)
    window.open_file(input_file)
    pump(window, lambda: window.state_manager.current is AppState.READY)
    # The smallest batch the GUI allows is 100 rows; three batches of ~0.5 s each.
    window.control_panel.set_config({"batch_size": 100, "concurrent": 10, "retry_count": 0})

    window._on_start_processing()
    pump(window, lambda: window.progress_tab.processed_var.get() not in ("", "0"))  # first batch done
    window._on_pause_processing()
    pump(window, lambda: window.state_manager.current is AppState.PAUSED)
    assert window.control_panel.start_button["text"] == "Resume"
    assert 0 < len(window.results_tab.get_all_results()) < 250  # partial results are shown while paused

    window._on_start_processing()
    pump(window, lambda: window.state_manager.current is AppState.COMPLETED)
    assert window.control_panel.start_button["text"] == "Start Processing"
    assert [r["url"] for r in window.results_tab.get_all_results()] == urls


def test_invalid_settings_are_reported(window, fixture_server, allow_loopback, temp_dir):
    input_file = temp_dir / "in.csv"
    pd.DataFrame({"url": [fixture_server.url("/ok")]}).to_csv(input_file, index=False)
    window.open_file(input_file)
    pump(window, lambda: window.state_manager.current is AppState.READY)
    window.control_panel.url_column_var.set("missing")
    window._on_start_processing()
    assert window.state_manager.current is AppState.READY
    assert window.dialogs[-1][0] == "error" and "missing" in window.dialogs[-1][2]
    window.control_panel.batch_size_spinbox.set("abc")  # not a number: used to raise TclError
    window.control_panel.url_column_var.set("url")
    window._on_start_processing()
    assert "whole numbers" in window.dialogs[-1][2]
