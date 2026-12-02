"""Main window of the desktop GUI."""

import queue
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import List, Optional

from website_status_checker import __version__
from website_status_checker.core.batch import read_results_csv
from website_status_checker.desktop.controllers.export_controller import ExportController
from website_status_checker.desktop.controllers.file_controller import FileController, default_output_path
from website_status_checker.desktop.controllers.process_controller import ProcessController
from website_status_checker.desktop.models.app_state import AppState, StateManager
from website_status_checker.desktop.models.config import DesktopConfig
from website_status_checker.desktop.resources.styles import WINDOW
from website_status_checker.desktop.utils.validators import (
    validate_batch_size,
    validate_column_name,
    validate_concurrent,
    validate_retry_count,
    validate_timeout,
)
from website_status_checker.desktop.widgets.control_panel import ControlPanel
from website_status_checker.desktop.widgets.progress_tab import ProgressTab
from website_status_checker.desktop.widgets.results_table import ResultsTable
from website_status_checker.desktop.widgets.stats_tab import StatsTab


def load_results_file(path: Path) -> List[dict]:
    """Read a results file written by the batch processor (CSV, Excel or JSON)."""
    suffix = path.suffix.lower()
    if suffix == ".csv":
        frame = read_results_csv(path)
    elif suffix == ".xlsx":
        import pandas as pd

        frame = pd.read_excel(path, dtype=str).fillna("")
    elif suffix == ".json":
        import json

        return json.loads(path.read_text(encoding="utf-8"))
    else:
        raise ValueError(f"Unsupported results file: {path.name}")
    return frame.to_dict("records")


class MainWindow:
    """Main application window."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.config = DesktopConfig.load()
        self.state_manager = StateManager()
        self.file_controller = FileController()
        self.export_controller = ExportController()
        self.process_controller = ProcessController()
        self.current_file: Optional[Path] = None
        self.output_file: Optional[Path] = None
        # Worker threads must not call Tk directly; they post here and the
        # main thread drains the queue in _poll_progress().
        self._ui_queue: "queue.Queue" = queue.Queue()
        self._poll_id: Optional[str] = None

        self._setup_window()
        self._build_ui()
        self._setup_callbacks()
        self._setup_keyboard_shortcuts()
        self.state_manager.register_callback(self._on_state_changed)
        self._load_configuration()
        self._on_state_changed(AppState.IDLE, AppState.IDLE, None)
        self._poll_progress()

    # ------------------------------------------------------------------ setup

    def _setup_window(self):
        self.root.title(f"Website Status Checker {__version__}")
        self.root.geometry(
            f"{self.config.window_width}x{self.config.window_height}+{self.config.window_x}+{self.config.window_y}"
        )
        self.root.minsize(WINDOW["min_width"], WINDOW["min_height"])
        self.root.protocol("WM_DELETE_WINDOW", self._on_closing)

    def _build_ui(self):
        self._create_menu_bar()
        main_container = ttk.Frame(self.root)
        main_container.pack(fill=tk.BOTH, expand=True)
        main_container.grid_rowconfigure(0, weight=1)
        main_container.grid_columnconfigure(0, weight=0)
        main_container.grid_columnconfigure(1, weight=1)

        self.control_panel = ControlPanel(main_container)
        self.control_panel.grid(row=0, column=0, sticky="ns", padx=(10, 5), pady=10)

        self.notebook = ttk.Notebook(main_container)
        self.notebook.grid(row=0, column=1, sticky="nsew", padx=(5, 10), pady=10)
        self.progress_tab = ProgressTab(self.notebook)
        self.results_tab = ResultsTable(self.notebook)
        self.stats_tab = StatsTab(self.notebook)
        self.notebook.add(self.progress_tab, text="Progress")
        self.notebook.add(self.results_tab, text="Results")
        self.notebook.add(self.stats_tab, text="Statistics")

        self.status_bar = ttk.Label(self.root, text="Choose a file to start", relief=tk.SUNKEN, anchor=tk.W)
        self.status_bar.pack(side=tk.BOTTOM, fill=tk.X)

    def _create_menu_bar(self):
        menubar = tk.Menu(self.root)
        self.root.config(menu=menubar)
        file_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="File", menu=file_menu)
        file_menu.add_command(label="Open File... (Ctrl+O)", command=self._on_browse_file)
        file_menu.add_command(label="Export Results... (Ctrl+S)", command=self._on_export_results)
        file_menu.add_separator()
        file_menu.add_command(label="Exit (Ctrl+Q)", command=self._on_closing)
        help_menu = tk.Menu(menubar, tearoff=0)
        menubar.add_cascade(label="Help", menu=help_menu)
        help_menu.add_command(label="About (F1)", command=self._show_about)

    def _setup_callbacks(self):
        self.control_panel.on_browse_callback = self._on_browse_file
        self.control_panel.on_start_callback = self._on_start_processing
        self.control_panel.on_pause_callback = self._on_pause_processing
        self.control_panel.on_stop_callback = self._on_stop_processing
        self.control_panel.on_export_callback = self._on_export_results

    def _setup_keyboard_shortcuts(self):
        self.root.bind("<Control-o>", lambda e: self._on_browse_file())
        self.root.bind("<Control-s>", lambda e: self._on_export_results())
        self.root.bind("<Control-q>", lambda e: self._on_closing())
        self.root.bind("<F5>", lambda e: self._on_start_processing())
        self.root.bind("<Escape>", lambda e: self._on_stop_processing())
        self.root.bind("<F1>", lambda e: self._show_about())

    def _load_configuration(self):
        self.control_panel.set_config(
            {
                "url_column": self.config.last_url_column,
                "batch_size": self.config.last_batch_size,
                "concurrent": self.config.last_concurrent,
                "timeout": self.config.last_timeout,
                "retry_count": self.config.last_retry_count,
                "include_inactive": self.config.include_inactive,
                "include_errors": self.config.include_errors,
                "verify_ssl": self.config.verify_ssl,
            }
        )

    # ------------------------------------------------------------------ file

    def _on_browse_file(self):
        if not self.state_manager.can_load_file():
            return
        file_path = self.file_controller.ask_for_file(self.config.last_directory)
        if file_path is None:  # dialog cancelled: keep the current state
            return
        self.open_file(file_path)

    def open_file(self, file_path: Path):
        """Load ``file_path`` (also used by tests and by drag-and-drop integrations)."""
        self.update_status(f"Loading {file_path.name}...")
        self.state_manager.set_state(AppState.LOADING)
        self.file_controller.load_file_async(
            file_path,
            on_success=lambda p, cols, rows, suggested: self._ui_queue.put(
                (self._on_file_loaded, (p, cols, rows, suggested))
            ),
            on_error=lambda message: self._ui_queue.put((self._on_file_error, (message,))),
        )

    def _on_file_loaded(self, file_path: Path, columns: list, row_count: int, suggested: Optional[str]):
        self.current_file = file_path
        self.output_file = default_output_path(file_path)
        self.config.last_directory = str(file_path.parent)
        self.control_panel.set_file_path(str(file_path))
        self.control_panel.set_columns(columns, suggested)
        self.update_status(f"Loaded {row_count:,} rows from {file_path.name}. Results will go to {self.output_file.name}")
        self.progress_tab.reset()
        self.progress_tab.update_statistics(total_urls=row_count)
        self.results_tab.clear_results()
        self.stats_tab.clear()
        self.state_manager.set_state(AppState.READY)

    def _on_file_error(self, error_msg: str):
        self.update_status("Could not load the file")
        self.state_manager.set_state(AppState.READY if self.current_file else AppState.IDLE)
        messagebox.showerror("File error", error_msg)

    # ------------------------------------------------------------------ processing

    def _read_config(self) -> Optional[dict]:
        """Read and validate the settings; show an error and return None if invalid."""
        try:
            config = self.control_panel.get_config()
        except tk.TclError:
            messagebox.showerror("Invalid settings", "Batch size, concurrency, timeout and retries must be whole numbers.")
            return None
        checks = [
            validate_batch_size(config["batch_size"]),
            validate_concurrent(config["concurrent"]),
            validate_timeout(config["timeout"]),
            validate_retry_count(config["retry_count"]),
            validate_column_name(config["url_column"]),
        ]
        problems = [message for ok, message in checks if not ok]
        if not problems and not self.file_controller.has_column(config["url_column"]):
            problems.append(f"The file has no column named '{config['url_column']}'.")
        if problems:
            messagebox.showerror("Invalid settings", "\n".join(problems))
            return None
        return config

    def _on_start_processing(self):
        resuming = self.state_manager.current is AppState.PAUSED
        if not (resuming or self.state_manager.can_start_processing()) or not self.current_file:
            return
        config = self._read_config()
        if config is None:
            return
        self.config.update_processing_settings(
            batch_size=config["batch_size"],
            concurrent=config["concurrent"],
            timeout=config["timeout"],
            retry_count=config["retry_count"],
            include_inactive=config["include_inactive"],
            include_errors=config["include_errors"],
            verify_ssl=config["verify_ssl"],
        )
        self.config.last_url_column = config["url_column"]
        self.config.save()
        try:
            self.process_controller.start_processing(self.current_file, self.output_file, config, resume=resuming)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            messagebox.showerror("Error", f"Could not start processing:\n{exc}")
            return
        if not resuming:
            self.results_tab.clear_results()
        self.state_manager.set_state(AppState.PROCESSING)
        self.update_status("Resuming..." if resuming else "Processing...")
        self.progress_tab.update_status("Checking URLs...")
        self.notebook.select(self.progress_tab)

    def _on_pause_processing(self):
        if not self.state_manager.can_pause_processing():
            return
        self.process_controller.pause_processing()
        self.update_status("Pausing after the current batch...")

    def _on_stop_processing(self):
        state = self.state_manager.current
        if state is AppState.PAUSED:
            self.state_manager.set_state(AppState.READY)
            self.update_status("Stopped. Start again to check the whole file from the beginning.")
            return
        if state is not AppState.PROCESSING:
            return
        if messagebox.askyesno("Stop processing", "Stop after the current batch?\nResults so far are kept."):
            self.process_controller.stop_processing()
            self.update_status("Stopping after the current batch...")

    def _on_export_results(self):
        results = self.results_tab.get_all_results()
        if not results:
            messagebox.showwarning("No results", "There are no results to export yet.")
            return
        name = f"{self.current_file.stem}_results" if self.current_file else "results"
        self.export_controller.export_results(results, name)

    def _poll_progress(self):
        while True:
            try:
                handler, args = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            handler(*args)
        while True:
            update = self.process_controller.get_progress_update()
            if update is None:
                break
            self._handle_progress_update(update)
        self._poll_id = self.root.after(100, self._poll_progress)

    def shutdown(self):
        """Stop polling and any running job (before destroying the window)."""
        if self._poll_id is not None:
            self.root.after_cancel(self._poll_id)
            self._poll_id = None
        if self.process_controller.is_running():
            self.process_controller.stop_processing()

    def _handle_progress_update(self, update: dict):
        msg_type = update.get("type")
        data = update.get("data", {})
        if msg_type == "started":
            self.progress_tab.update_statistics(total_urls=data.get("total_urls", 0))
        elif msg_type == "batch_complete":
            self._show_progress(data)
            self.update_status(f"Processing: {data.get('processed', 0):,} / {data.get('total', 0):,} URLs")
        elif msg_type == "complete":
            self._show_progress(data)
            self._on_processing_complete(data)
        elif msg_type == "paused":
            self._show_progress(data)
            self.state_manager.set_state(AppState.PAUSED)
            self.progress_tab.update_status("Paused. Press Resume to continue where it stopped.")
            self.update_status(f"Paused after {data.get('processed', 0):,} URLs")
            self._load_results()
        elif msg_type == "stopped":
            self._show_progress(data)
            self.state_manager.set_state(AppState.READY)
            self.progress_tab.update_status("Stopped. Results so far are shown in the Results tab.")
            self.update_status(f"Stopped after {data.get('processed', 0):,} URLs; partial results saved to {self.output_file}")
            self._load_results()
        elif msg_type == "error":
            self._on_processing_error(data.get("message", "Unknown error"))

    def _show_progress(self, data: dict):
        self.progress_tab.update_progress(data.get("progress", 0))
        self.progress_tab.update_statistics(
            total_urls=data.get("total", 0),
            processed=data.get("processed", 0),
            active=data.get("active", 0),
            inactive=data.get("inactive", 0),
            errors=data.get("errors", 0),
            rate=data.get("processing_rate", 0),
            elapsed=data.get("elapsed_time", 0),
            eta=data.get("eta", -1),
        )

    def _on_processing_complete(self, stats: dict):
        self.state_manager.set_state(AppState.COMPLETED)
        self.update_status(
            f"Done: {stats.get('processed', 0):,} URLs in {stats.get('elapsed_time', 0):.1f}s. Results: {self.output_file}"
        )
        self.progress_tab.update_status(f"Complete. {stats.get('active', 0):,} active websites.")
        self._load_results()
        stats["config"] = self.control_panel.get_config()
        self.stats_tab.update_statistics(stats)
        messagebox.showinfo(
            "Processing complete",
            f"Checked {stats.get('processed', 0):,} URLs.\n\nActive: {stats.get('active', 0):,}\n"
            f"Results saved to:\n{self.output_file}",
        )

    def _on_processing_error(self, error_msg: str):
        self.state_manager.set_state(AppState.ERROR)
        self.update_status(f"Error: {error_msg}")
        messagebox.showerror("Processing error", f"Processing failed:\n{error_msg}")

    def _load_results(self):
        if not self.output_file:
            return
        source = self.output_file
        if not source.exists():
            partial = source.with_name(source.name + ".partial.csv")
            if not partial.exists():
                return
            source = partial
        try:
            self.results_tab.set_results(load_results_file(source))
            self.notebook.select(self.results_tab)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            messagebox.showerror("Results", f"Could not read the results file:\n{exc}")

    # ------------------------------------------------------------------ state

    def _on_state_changed(self, old_state: AppState, new_state: AppState, message: Optional[str]):
        panel = self.control_panel
        has_file = self.current_file is not None
        panel.set_start_button_text("Resume" if new_state is AppState.PAUSED else "Start Processing")
        panel.enable_start_button(new_state in (AppState.READY, AppState.COMPLETED, AppState.ERROR, AppState.PAUSED)
                                  and has_file)
        panel.enable_pause_button(new_state is AppState.PROCESSING)
        panel.enable_stop_button(new_state in (AppState.PROCESSING, AppState.PAUSED))
        panel.enable_browse_button(new_state not in (AppState.PROCESSING, AppState.PAUSED, AppState.LOADING))
        panel.enable_export_button(bool(self.results_tab.get_all_results()) or new_state is AppState.COMPLETED)

    def update_status(self, message: str):
        self.status_bar.config(text=message)

    def _show_about(self):
        messagebox.showinfo(
            "About",
            f"Website Status Checker {__version__}\n\n"
            "Checks the HTTP status of the websites listed in a CSV, Excel or text file.\n\n"
            "https://github.com/Primus-Izzy/Website-Status-Checker",
        )

    def _on_closing(self):
        geometry = self.root.geometry()
        size, _, position = geometry.partition("+")
        width, _, height = size.partition("x")
        x, _, y = position.partition("+")
        try:
            self.config.update_window_geometry(int(width), int(height), int(x or 100), int(y or 100))
        except ValueError:
            pass
        self.config.save()
        if self.process_controller.is_running():
            if not messagebox.askyesno("Processing in progress", "Processing is still running. Exit anyway?"):
                return
        self.shutdown()
        self.root.destroy()
