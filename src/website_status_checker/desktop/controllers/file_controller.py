"""Choosing and inspecting the input file."""

import threading
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from website_status_checker.core.batch import InputFileError, inspect_input_file

FILE_TYPES = [
    ("All supported", "*.csv *.xlsx *.xls *.txt"),
    ("CSV files", "*.csv"),
    ("Excel files", "*.xlsx *.xls"),
    ("Text files (one URL per line)", "*.txt"),
]


def default_output_path(input_file: Path) -> Path:
    """
    Where results go by default: next to the input, as CSV for CSV/text input
    and as .xlsx for Excel input. (The old default kept the input extension,
    so .txt and .xls inputs produced no results file at all.)
    """
    suffix = ".xlsx" if input_file.suffix.lower() in (".xlsx", ".xls") else ".csv"
    return input_file.with_name(f"{input_file.stem}_results{suffix}")


class FileController:
    """Validates the chosen file and reads its columns and row count."""

    def __init__(self) -> None:
        self.current_file: Optional[Path] = None
        self.column_names: List[str] = []
        self.suggested_column: Optional[str] = None
        self.total_rows: int = 0

    def load_file(self, file_path: Path) -> Tuple[List[str], int, Optional[str]]:
        """
        Inspect ``file_path``. Returns (columns, row_count, suggested_url_column).

        Raises:
            InputFileError: missing, unsupported, empty or unreadable file
        """
        file_path = Path(file_path)
        if not file_path.is_file():
            raise InputFileError(f"File not found: {file_path}")
        info = inspect_input_file(file_path)
        if info.rows == 0:
            raise InputFileError("The file contains no rows")
        self.current_file = file_path
        self.column_names = info.columns
        self.suggested_column = info.suggested_column
        self.total_rows = info.rows
        return info.columns, info.rows, info.suggested_column

    def load_file_async(
        self,
        file_path: Path,
        on_success: Callable[[Path, List[str], int, Optional[str]], None],
        on_error: Callable[[str], None],
    ) -> threading.Thread:
        """Inspect the file in a background thread (large Excel files take a while)."""

        def work() -> None:
            try:
                columns, rows, suggested = self.load_file(file_path)
            except InputFileError as exc:
                on_error(str(exc))
            except Exception as exc:  # noqa: BLE001 - shown to the user
                on_error(f"Error loading file: {exc}")
            else:
                on_success(Path(file_path), columns, rows, suggested)

        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return thread

    def ask_for_file(self, initial_dir: str = "") -> Optional[Path]:
        """Show the file dialog. Returns None if the user cancels."""
        from tkinter import filedialog

        chosen = filedialog.askopenfilename(title="Select input file", filetypes=FILE_TYPES, initialdir=initial_dir or None)
        return Path(chosen) if chosen else None

    def get_current_file(self) -> Optional[Path]:
        return self.current_file

    def get_column_names(self) -> List[str]:
        return self.column_names

    def get_total_rows(self) -> int:
        return self.total_rows

    def has_column(self, column_name: str) -> bool:
        if not self.column_names:  # text files have no columns
            return True
        wanted = column_name.strip().lower()
        return any(c.strip().lower() == wanted for c in self.column_names)
