"""Storage of uploaded inputs and result files."""

import asyncio
import re
import time
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd
from fastapi import UploadFile

from website_status_checker.core.batch import BatchConfig, BatchProcessor, InputFileError
from website_status_checker.web.config import get_settings

ALLOWED_EXTENSIONS = (".csv", ".xlsx", ".xls", ".txt")
_JOB_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_URL_HINTS = ("url", "website", "web site", "site", "domain", "link", "homepage")


class UploadTooLarge(Exception):
    """The uploaded file exceeds MAX_UPLOAD_SIZE_MB."""


def is_valid_job_id(job_id: str) -> bool:
    return bool(_JOB_ID.match(job_id or ""))


def suggest_url_column(columns: List[str]) -> Optional[str]:
    """Pick the column most likely to hold URLs."""
    if not columns:
        return None
    lowered = [c.strip().lower() for c in columns]
    if "url" in lowered:
        return columns[lowered.index("url")]
    for hint in _URL_HINTS:
        for column, name in zip(columns, lowered):
            if hint in name:
                return column
    return columns[0]


class FileHandler:
    """Saves uploads and locates result files for a job."""

    def __init__(self, upload_dir: Optional[str] = None, export_dir: Optional[str] = None):
        settings = get_settings()
        self.upload_dir = Path(upload_dir or settings.upload_dir)
        self.export_dir = Path(export_dir or settings.export_dir)
        self.ensure_directories()

    def ensure_directories(self) -> None:
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)

    async def save_upload(self, file: UploadFile, max_bytes: int) -> Tuple[str, Path, int]:
        """Copy the upload to disk. Returns (job_id, path, size)."""
        self.ensure_directories()
        job_id = str(uuid.uuid4())
        suffix = Path(file.filename or "").suffix.lower()
        path = self.upload_dir / f"{job_id}{suffix}"

        def copy() -> int:
            size = 0
            file.file.seek(0)
            with open(path, "wb") as out:
                while True:
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise UploadTooLarge()
                    out.write(chunk)
            return size

        try:
            size = await asyncio.to_thread(copy)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return job_id, path, size

    @staticmethod
    def inspect(path: Path) -> Tuple[int, List[str], Optional[str]]:
        """Return (row_count, columns, suggested_url_column). Raises InputFileError."""
        suffix = path.suffix.lower()
        try:
            if suffix == ".csv":
                header = pd.read_csv(path, nrows=0, encoding="utf-8-sig", encoding_errors="replace")
                columns = [str(c) for c in header.columns]
            elif suffix in (".xlsx", ".xls"):
                columns = [str(c) for c in pd.read_excel(path, nrows=0).columns]
            else:
                columns = []
        except pd.errors.EmptyDataError as exc:
            raise InputFileError("The file is empty") from exc
        except InputFileError:
            raise
        except Exception as exc:
            raise InputFileError(f"Could not read the file: {exc}") from exc
        suggested = suggest_url_column(columns)
        rows = BatchProcessor(BatchConfig()).count_input_rows(path, suggested or "url")
        return rows, columns, suggested

    def results_path(self, job_id: str) -> Path:
        return self.export_dir / f"{job_id}_results.csv"

    def export_path(self, job_id: str, fmt: str) -> Path:
        return self.export_dir / f"{job_id}_results.{fmt}"

    def delete_job_files(self, job_id: str, upload_path: Optional[Path] = None) -> None:
        if upload_path is not None:
            upload_path.unlink(missing_ok=True)
        for path in self.export_dir.glob(f"{job_id}_results*"):
            path.unlink(missing_ok=True)

    def cleanup_old_files(self, max_age_hours: float) -> int:
        """Delete files older than ``max_age_hours``. Returns the number removed."""
        cutoff = time.time() - max_age_hours * 3600
        removed = 0
        for directory in (self.upload_dir, self.export_dir):
            if not directory.exists():
                continue
            for path in directory.iterdir():
                if path.is_file() and path.name != ".gitkeep" and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
                    removed += 1
        return removed
