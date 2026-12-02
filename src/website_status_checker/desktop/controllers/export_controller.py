"""Exporting the results shown in the desktop GUI."""

import json
from pathlib import Path
from typing import Dict, List

import pandas as pd

from website_status_checker.core.batch import RESULT_COLUMNS

EXPORT_TYPES = [("CSV files", "*.csv"), ("Excel files", "*.xlsx"), ("JSON files", "*.json")]


def results_frame(results: List[Dict]) -> pd.DataFrame:
    """Results as a DataFrame with the standard columns first."""
    frame = pd.DataFrame(results)
    ordered = [c for c in RESULT_COLUMNS if c in frame.columns]
    return frame[ordered + [c for c in frame.columns if c not in ordered]]


class ExportController:
    """Writes results to CSV, Excel or JSON."""

    def export(self, results: List[Dict], file_path: Path) -> Path:
        """
        Write ``results`` to ``file_path``; the extension picks the format.

        Raises:
            ValueError: no results or unsupported extension
        """
        if not results:
            raise ValueError("There are no results to export")
        file_path = Path(file_path)
        suffix = file_path.suffix.lower()
        frame = results_frame(results)
        if suffix == ".csv":
            frame.to_csv(file_path, index=False, encoding="utf-8")
        elif suffix == ".xlsx":
            frame.to_excel(file_path, index=False, engine="openpyxl")
        elif suffix == ".json":
            records = json.loads(frame.to_json(orient="records"))
            file_path.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            raise ValueError(f"Unsupported export format '{suffix}'. Use .csv, .xlsx or .json")
        return file_path

    def export_results(self, results: List[Dict], initial_filename: str = "results") -> bool:
        """Ask where to save, then export. Returns True on success."""
        from tkinter import filedialog, messagebox

        if not results:
            messagebox.showwarning("No results", "There are no results to export yet.")
            return False
        chosen = filedialog.asksaveasfilename(
            title="Export results", defaultextension=".csv", initialfile=initial_filename, filetypes=EXPORT_TYPES
        )
        if not chosen:
            return False
        try:
            path = self.export(results, Path(chosen))
        except (OSError, ValueError) as exc:
            messagebox.showerror("Export failed", f"Could not export the results:\n{exc}")
            return False
        messagebox.showinfo("Export complete", f"Results exported to:\n{path}")
        return True
