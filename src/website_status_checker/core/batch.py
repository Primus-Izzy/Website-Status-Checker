"""
Batch processing of URL lists from CSV, Excel or text files.

:class:`BatchProcessor` reads the input in batches, checks each batch with
:class:`~website_status_checker.core.checker.WebsiteStatusChecker`, appends
the results to the output after every batch and records its progress next to
the output file, so an interrupted run can be resumed with ``resume=True``.

Output formats are chosen by the output file extension:

* ``.csv``  - rows are appended as they are produced.
* ``.json`` / ``.xlsx`` - rows are streamed to ``<output>.partial.csv`` and
  converted in one pass when the run completes.
"""

import asyncio
import csv
import inspect
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterator, List, NamedTuple, Optional, Tuple, Union

import pandas as pd

from ..utils.logging_config import get_logger, log_performance
from .checker import CheckResult, StatusResult, WebsiteStatusChecker

# Column order of every output file.
RESULT_COLUMNS = [
    "url",
    "normalized_url",
    "status_result",
    "status_code",
    "error_category",
    "error_message",
    "response_time",
    "timestamp",
    "retry_count",
    "final_url",
]

SUPPORTED_INPUT_FORMATS = (".csv", ".xlsx", ".xls", ".txt")
SUPPORTED_OUTPUT_FORMATS = (".csv", ".json", ".xlsx")
PROGRESS_VERSION = 1

ProgressCallback = Callable[["ProcessingStats", List[CheckResult]], Union[None, Awaitable[None]]]


class InputFileError(ValueError):
    """The input file cannot be read or does not contain the URL column."""


@dataclass
class BatchConfig:
    """Configuration for batch processing."""

    batch_size: int = 1000
    max_concurrent: int = 100
    timeout: int = 10
    retry_count: int = 2
    save_interval: int = 10  # deprecated: progress is now saved after every batch
    resume_on_failure: bool = False  # resume from the progress file if one matches
    output_format: str = "csv"  # informational; the output extension decides
    include_inactive: bool = True
    include_errors: bool = True  # errors, timeouts and invalid URLs
    memory_efficient: bool = True  # deprecated: input is always streamed
    verify_ssl: bool = True
    limit_per_host: int = 10
    allow_private_networks: bool = False

    def __post_init__(self) -> None:
        if self.batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        if self.max_concurrent < 1:
            raise ValueError("max_concurrent must be at least 1")
        if self.timeout <= 0:
            raise ValueError("timeout must be positive")
        if self.retry_count < 0:
            raise ValueError("retry_count cannot be negative")


@dataclass
class ProcessingStats:
    """Statistics for a batch run. ``error_websites`` includes timeouts and invalid URLs."""

    total_input_urls: int = 0
    batches_processed: int = 0
    total_batches: int = 0
    active_websites: int = 0
    inactive_websites: int = 0
    error_websites: int = 0
    processing_rate: float = 0.0
    estimated_completion: str = ""
    elapsed_time: float = 0.0
    resumed_rows: int = 0  # rows taken over from an interrupted run

    @property
    def processed(self) -> int:
        return self.active_websites + self.inactive_websites + self.error_websites

    @property
    def completion_percentage(self) -> float:
        if self.total_input_urls:
            return min(100.0, self.processed / self.total_input_urls * 100)
        if self.total_batches == 0:
            return 0.0
        return (self.batches_processed / self.total_batches) * 100

    @property
    def success_rate(self) -> float:
        if self.processed == 0:
            return 0.0
        return (self.active_websites / self.processed) * 100


def progress_path_for(output_file: Path) -> Path:
    """Where the progress of a run writing ``output_file`` is recorded."""
    return output_file.with_name(output_file.name + ".progress.json")


def partial_path_for(output_file: Path) -> Path:
    """Staging CSV used while producing JSON or Excel output."""
    return output_file.with_name(output_file.name + ".partial.csv")


def _resolve_column(columns: List[str], wanted: str) -> Optional[str]:
    """Find ``wanted`` among ``columns``; fall back to a case-insensitive match."""
    if wanted in columns:
        return wanted
    folded = wanted.strip().lower()
    for column in columns:
        if str(column).strip().lower() == folded:
            return column
    return None


_URL_COLUMN_HINTS = ("url", "website", "web site", "site", "domain", "link", "homepage")


def suggest_url_column(columns: List[str]) -> Optional[str]:
    """Pick the column most likely to hold URLs (exact 'url' first, then name hints, then the first column)."""
    if not columns:
        return None
    lowered = [str(c).strip().lower() for c in columns]
    if "url" in lowered:
        return columns[lowered.index("url")]
    for hint in _URL_COLUMN_HINTS:
        for column, name in zip(columns, lowered):
            if hint in name:
                return column
    return columns[0]


class InputInfo(NamedTuple):
    rows: int
    columns: List[str]  # empty for .txt files
    suggested_column: Optional[str]


def inspect_input_file(path: Path) -> InputInfo:
    """
    Read the header and count the rows of an input file.

    Raises:
        InputFileError: unsupported format, empty or unreadable file
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_INPUT_FORMATS:
        raise InputFileError(
            f"Unsupported input format '{suffix}'. Supported: {', '.join(SUPPORTED_INPUT_FORMATS)}"
        )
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
    except Exception as exc:
        raise InputFileError(f"Could not read the file: {exc}") from exc
    suggested = suggest_url_column(columns)
    rows = BatchProcessor(BatchConfig()).count_input_rows(path, suggested or "url")
    return InputInfo(rows=rows, columns=columns, suggested_column=suggested)


def _cell_to_url(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value != value:  # NaN
        return ""
    return str(value).strip()


class _ResultWriter:
    """Appends result rows to a CSV file and reports its size after each flush."""

    def __init__(self, path: Path, resume_bytes: Optional[int]):
        self.path = path
        if resume_bytes is not None and path.exists():
            with open(path, "r+b") as handle:
                handle.truncate(resume_bytes)
            self._has_header = resume_bytes > 0
        else:
            path.unlink(missing_ok=True)
            self._has_header = False

    def append(self, results: List[CheckResult]) -> int:
        with open(self.path, "a", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=RESULT_COLUMNS)
            if not self._has_header:
                writer.writeheader()
                self._has_header = True
            for result in results:
                row = result.to_dict()
                row["response_time"] = round(float(row["response_time"]), 4)
                row["timestamp"] = round(float(row["timestamp"]), 3)
                writer.writerow(row)
            handle.flush()
            os.fsync(handle.fileno())
        return self.path.stat().st_size

    def size(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0


def read_results_csv(path: Path) -> pd.DataFrame:
    """Read a results CSV written by this package with the right column types."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")
    for column in ("status_code", "retry_count"):
        if column in df.columns:
            df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0).astype(int)
    for column in ("response_time", "timestamp"):
        if column in df.columns:
            df[column] = pd.to_numeric(df[column], errors="coerce").fillna(0.0).astype(float)
    return df


class BatchProcessor:
    """
    Process large URL lists in batches with bounded memory.

    Args:
        config: Processing settings
        progress_callback: Called after every batch with the cumulative
            :class:`ProcessingStats` and that batch's results. May be a
            coroutine function.
        should_stop: Polled between batches; returning True stops the run
            after the current batch (the progress file is kept, so the run
            can be resumed).
    """

    def __init__(
        self,
        config: BatchConfig,
        progress_callback: Optional[ProgressCallback] = None,
        should_stop: Optional[Callable[[], bool]] = None,
    ):
        self.config = config
        self.progress_callback = progress_callback
        self.should_stop = should_stop
        self.correlation_id = str(uuid.uuid4())
        self.logger = get_logger(__name__, correlation_id=self.correlation_id)
        self.checker = WebsiteStatusChecker(
            max_concurrent=config.max_concurrent,
            timeout=config.timeout,
            retry_count=config.retry_count,
            verify_ssl=config.verify_ssl,
            limit_per_host=config.limit_per_host,
            allow_private_networks=config.allow_private_networks,
        )
        self.stats = ProcessingStats()
        self.start_time = time.time()
        self.stopped = False
        self._excel_cache: Dict[Tuple[str, str], List[str]] = {}

        self.logger.info(
            "Batch processor initialized",
            extra={
                "batch_size": config.batch_size,
                "max_concurrent": config.max_concurrent,
                "timeout": config.timeout,
                "verify_ssl": config.verify_ssl,
            },
        )

    # ------------------------------------------------------------------ #
    # Input
    # ------------------------------------------------------------------ #

    def _excel_urls(self, input_file: Path, url_column: str) -> List[str]:
        key = (str(input_file), url_column)
        if key not in self._excel_cache:
            try:
                df = pd.read_excel(input_file, dtype=str)
            except Exception as exc:
                raise InputFileError(f"Could not read {input_file.name}: {exc}") from exc
            column = _resolve_column([str(c) for c in df.columns], url_column)
            if column is None:
                raise InputFileError(
                    f"Column '{url_column}' not found in {input_file.name}. "
                    f"Available columns: {', '.join(map(str, df.columns))}"
                )
            self._excel_cache[key] = [_cell_to_url(v) for v in df[column].tolist()]
        return self._excel_cache[key]

    def _csv_column(self, input_file: Path, url_column: str) -> str:
        try:
            header = pd.read_csv(input_file, nrows=0, encoding="utf-8-sig", encoding_errors="replace")
        except pd.errors.EmptyDataError as exc:
            raise InputFileError(f"{input_file.name} is empty") from exc
        except Exception as exc:
            raise InputFileError(f"Could not read {input_file.name}: {exc}") from exc
        columns = [str(c) for c in header.columns]
        column = _resolve_column(columns, url_column)
        if column is None:
            raise InputFileError(
                f"Column '{url_column}' not found in {input_file.name}. "
                f"Available columns: {', '.join(columns) or '(none)'}"
            )
        return column

    def count_input_rows(self, input_file: Path, url_column: str = "url") -> int:
        """Count data rows without loading a CSV or text file into memory."""
        suffix = input_file.suffix.lower()
        if suffix == ".csv":
            self._csv_column(input_file, url_column)  # validates the header
            with open(input_file, "r", newline="", encoding="utf-8-sig", errors="replace") as handle:
                rows = sum(1 for record in csv.reader(handle) if record)
            return max(0, rows - 1)
        if suffix in (".xlsx", ".xls"):
            return len(self._excel_urls(input_file, url_column))
        if suffix == ".txt":
            with open(input_file, "r", encoding="utf-8-sig", errors="replace") as handle:
                return sum(1 for line in handle if line.strip())
        raise InputFileError(
            f"Unsupported input format '{suffix}'. Supported: {', '.join(SUPPORTED_INPUT_FORMATS)}"
        )

    def _iter_batches(self, input_file: Path, url_column: str, skip_rows: int = 0) -> Iterator[List[str]]:
        """Yield lists of URL cells (one per input row, blank cells kept) after ``skip_rows`` rows."""
        size = self.config.batch_size
        suffix = input_file.suffix.lower()
        if suffix == ".csv":
            column = self._csv_column(input_file, url_column)
            reader = pd.read_csv(
                input_file,
                usecols=[column],
                dtype=str,
                keep_default_na=False,
                chunksize=size,
                encoding="utf-8-sig",
                encoding_errors="replace",
            )
            # Skip already-processed rows from the parsed stream rather than with
            # skiprows, which counts physical lines, not records.
            to_skip = skip_rows
            with reader:
                for chunk in reader:
                    urls = [_cell_to_url(v) for v in chunk[column].tolist()]
                    if to_skip:
                        dropped = min(to_skip, len(urls))
                        urls = urls[dropped:]
                        to_skip -= dropped
                    if urls:
                        yield urls
        elif suffix in (".xlsx", ".xls"):
            urls = self._excel_urls(input_file, url_column)
            for start in range(skip_rows, len(urls), size):
                yield urls[start:start + size]
        elif suffix == ".txt":
            batch: List[str] = []
            seen = 0
            with open(input_file, "r", encoding="utf-8-sig", errors="replace") as handle:
                for line in handle:
                    url = line.strip()
                    if not url:
                        continue
                    seen += 1
                    if seen <= skip_rows:
                        continue
                    batch.append(url)
                    if len(batch) >= size:
                        yield batch
                        batch = []
            if batch:
                yield batch
        else:
            raise InputFileError(
                f"Unsupported input format '{suffix}'. Supported: {', '.join(SUPPORTED_INPUT_FORMATS)}"
            )

    def read_input_file(self, input_file: Path, url_column: str = "url") -> Iterator[List[str]]:
        """
        Read the input in batches of URLs (blank cells are skipped).

        Raises:
            InputFileError: unsupported format, unreadable file or missing column
        """
        for batch in self._iter_batches(Path(input_file), url_column):
            urls = [url for url in batch if url]
            if urls:
                yield urls

    # ------------------------------------------------------------------ #
    # Output and progress
    # ------------------------------------------------------------------ #

    def _wanted(self, result: CheckResult) -> bool:
        status = result.status_result
        if status is StatusResult.ACTIVE:
            return True
        if status is StatusResult.INACTIVE:
            return self.config.include_inactive
        return self.config.include_errors

    def save_results_batch(self, results: List[CheckResult], output_file: Path, append: bool = True) -> None:
        """
        Write results to ``output_file`` (CSV, JSON or XLSX) in one call.

        Long runs should use :meth:`process_file`, which appends CSV rows
        incrementally; this helper rewrites JSON and Excel files on each call.
        """
        output_file = Path(output_file)
        suffix = output_file.suffix.lower()
        if suffix not in SUPPORTED_OUTPUT_FORMATS:
            raise ValueError(
                f"Unsupported output format '{suffix}'. Supported: {', '.join(SUPPORTED_OUTPUT_FORMATS)}"
            )
        rows = [r for r in results if self._wanted(r)]
        if suffix == ".csv":
            writer = _ResultWriter(output_file, resume_bytes=output_file.stat().st_size if (
                append and output_file.exists()) else None)
            if rows or not output_file.exists():
                writer.append(rows)
            return
        frame = pd.DataFrame([r.to_dict() for r in rows], columns=RESULT_COLUMNS)
        if append and output_file.exists():
            if suffix == ".json":
                existing = pd.read_json(output_file, orient="records", dtype=False)
            else:
                existing = pd.read_excel(output_file, dtype=str).fillna("")
            frame = pd.concat([existing, frame], ignore_index=True)
        self._write_final(frame, output_file)

    @staticmethod
    def _write_final(frame: pd.DataFrame, output_file: Path) -> None:
        tmp = output_file.with_name(output_file.name + ".tmp")
        if output_file.suffix.lower() == ".json":
            records = frame.to_dict(orient="records")
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(records, handle, indent=2, ensure_ascii=False, default=str)
        else:
            frame.to_excel(tmp, index=False, engine="openpyxl")
        os.replace(tmp, output_file)

    def _finalize(self, staging: Path, output_file: Path) -> None:
        """Convert the staging CSV into the requested JSON/XLSX output."""
        if staging.exists() and staging.stat().st_size > 0:
            frame = read_results_csv(staging)
        else:
            frame = pd.DataFrame(columns=RESULT_COLUMNS)
        self._write_final(frame, output_file)
        staging.unlink()

    @staticmethod
    def _fingerprint(input_file: Path) -> Dict[str, Any]:
        stat = input_file.stat()
        return {"path": str(input_file.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}

    def _load_progress(self, progress_file: Path, input_file: Path, url_column: str) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(progress_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            self.logger.warning(f"Ignoring unreadable progress file {progress_file}: {exc}")
            return None
        if (
            data.get("version") != PROGRESS_VERSION
            or data.get("input") != self._fingerprint(input_file)
            or data.get("url_column") != url_column
        ):
            self.logger.warning(
                f"Progress file {progress_file} belongs to a different input or settings; starting over"
            )
            return None
        return data

    def _save_progress(self, progress_file: Path, input_file: Path, url_column: str,
                       rows_done: int, output_bytes: int) -> None:
        data = {
            "version": PROGRESS_VERSION,
            "input": self._fingerprint(input_file),
            "url_column": url_column,
            "rows_done": rows_done,
            "output_bytes": output_bytes,
            "stats": {
                "active_websites": self.stats.active_websites,
                "inactive_websites": self.stats.inactive_websites,
                "error_websites": self.stats.error_websites,
                "batches_processed": self.stats.batches_processed,
            },
            "updated_at": time.time(),
        }
        tmp = progress_file.with_name(progress_file.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, progress_file)

    # ------------------------------------------------------------------ #
    # Statistics
    # ------------------------------------------------------------------ #

    def update_stats(self, results: List[CheckResult]) -> None:
        """Add a batch of results to the running statistics."""
        for result in results:
            if result.status_result is StatusResult.ACTIVE:
                self.stats.active_websites += 1
            elif result.status_result is StatusResult.INACTIVE:
                self.stats.inactive_websites += 1
            else:
                self.stats.error_websites += 1

        self.stats.elapsed_time = time.time() - self.start_time
        done_this_run = self.stats.processed - self.stats.resumed_rows
        if self.stats.elapsed_time > 0:
            self.stats.processing_rate = done_this_run / self.stats.elapsed_time
        if self.stats.processing_rate > 0 and self.stats.total_input_urls > 0:
            remaining = max(0, self.stats.total_input_urls - self.stats.processed)
            seconds = int(remaining / self.stats.processing_rate)
            hours, rest = divmod(seconds, 3600)
            minutes, secs = divmod(rest, 60)
            self.stats.estimated_completion = f"{hours:02d}:{minutes:02d}:{secs:02d}"

    def print_progress(self) -> None:
        """Log the current progress."""
        self.logger.info(
            f"Progress: {self.stats.processed:,}/{self.stats.total_input_urls:,} URLs "
            f"({self.stats.completion_percentage:.1f}%) | "
            f"batch {self.stats.batches_processed}/{self.stats.total_batches} | "
            f"Active: {self.stats.active_websites:,} ({self.stats.success_rate:.1f}%) | "
            f"Rate: {self.stats.processing_rate:.1f} URLs/sec | "
            f"ETA: {self.stats.estimated_completion or '--'}"
        )

    async def _notify(self, results: List[CheckResult]) -> None:
        if self.progress_callback is None:
            return
        outcome = self.progress_callback(self.stats, results)
        if inspect.isawaitable(outcome):
            await outcome

    # ------------------------------------------------------------------ #
    # Processing
    # ------------------------------------------------------------------ #

    async def process_file(
        self,
        input_file: Path,
        output_file: Path,
        url_column: str = "url",
        resume: Optional[bool] = None,
    ) -> ProcessingStats:
        """
        Check every row of ``input_file`` and write the results to ``output_file``.

        Args:
            input_file: CSV, XLSX, XLS or TXT file
            output_file: .csv, .json or .xlsx file
            url_column: Column holding the URLs (case-insensitive fallback)
            resume: Continue an interrupted run from its progress file
                (defaults to ``config.resume_on_failure``)

        Returns:
            Final statistics. ``self.stopped`` is True if ``should_stop``
            ended the run early.

        Raises:
            FileNotFoundError: the input file does not exist
            InputFileError: unsupported input, unreadable file or missing column
            ValueError: unsupported output format
        """
        input_file = Path(input_file)
        output_file = Path(output_file)
        resume = self.config.resume_on_failure if resume is None else resume

        if not input_file.exists():
            raise FileNotFoundError(f"Input file not found: {input_file}")
        if output_file.suffix.lower() not in SUPPORTED_OUTPUT_FORMATS:
            raise ValueError(
                f"Unsupported output format '{output_file.suffix}'. "
                f"Supported: {', '.join(SUPPORTED_OUTPUT_FORMATS)}"
            )
        if output_file.resolve() == input_file.resolve():
            raise ValueError("The output file must be different from the input file")

        self.logger.info(f"Starting batch processing: {input_file} -> {output_file}")
        self.start_time = time.time()
        self.stopped = False
        output_file.parent.mkdir(parents=True, exist_ok=True)

        try:
            self.stats.total_input_urls = self.count_input_rows(input_file, url_column)
            self.stats.total_batches = -(-self.stats.total_input_urls // self.config.batch_size)

            staging = output_file if output_file.suffix.lower() == ".csv" else partial_path_for(output_file)
            progress_file = progress_path_for(output_file)

            rows_done = 0
            resume_bytes: Optional[int] = None
            if resume:
                progress = self._load_progress(progress_file, input_file, url_column)
                if progress is not None and not staging.exists() and progress.get("output_bytes", 0) > 0:
                    self.logger.warning(f"{staging} is missing, so the run cannot be resumed; starting over")
                    progress = None
                if progress is not None:
                    rows_done = int(progress["rows_done"])
                    resume_bytes = int(progress["output_bytes"])
                    saved = progress.get("stats", {})
                    self.stats.active_websites = int(saved.get("active_websites", 0))
                    self.stats.inactive_websites = int(saved.get("inactive_websites", 0))
                    self.stats.error_websites = int(saved.get("error_websites", 0))
                    self.stats.batches_processed = int(saved.get("batches_processed", 0))
                    self.stats.resumed_rows = self.stats.processed
                    self.logger.info(f"Resuming after {rows_done:,} rows")
                else:
                    self.logger.warning("Nothing to resume; starting from the beginning")
            if resume_bytes is None:
                progress_file.unlink(missing_ok=True)

            writer = _ResultWriter(staging, resume_bytes)
            if resume_bytes is None:
                writer.append([])  # header only, so an empty run still produces a valid file
            self._save_progress(progress_file, input_file, url_column, rows_done, writer.size())

            for batch in self._iter_batches(input_file, url_column, skip_rows=rows_done):
                if self.should_stop is not None and self.should_stop():
                    self.stopped = True
                    break
                self.logger.info(
                    f"Processing batch {self.stats.batches_processed + 1}/{self.stats.total_batches} "
                    f"({len(batch)} URLs)"
                )
                results = await self.checker.check_websites_batch(batch)
                output_bytes = writer.append([r for r in results if self._wanted(r)])
                rows_done += len(batch)
                self.stats.batches_processed += 1
                self.update_stats(results)
                self._save_progress(progress_file, input_file, url_column, rows_done, output_bytes)
                await self._notify(results)
                self.print_progress()
                await asyncio.sleep(0)  # let other tasks run between batches

            if self.should_stop is not None and not self.stopped and self.should_stop():
                self.stopped = rows_done < self.stats.total_input_urls

            self.stats.elapsed_time = time.time() - self.start_time
            if self.stopped:
                self.logger.info(f"Stopped after {rows_done:,} rows; progress saved to {progress_file}")
                return self.stats

            if staging != output_file:
                self._finalize(staging, output_file)
            progress_file.unlink(missing_ok=True)

            log_performance(
                self.logger,
                "batch_processing",
                self.stats.elapsed_time * 1000,
                extra={
                    "total_urls": self.stats.total_input_urls,
                    "active_websites": self.stats.active_websites,
                    "inactive_websites": self.stats.inactive_websites,
                    "error_websites": self.stats.error_websites,
                    "processing_rate": self.stats.processing_rate,
                    "batches_processed": self.stats.batches_processed,
                },
            )
            self.logger.info("Batch processing completed")
            return self.stats
        finally:
            await self.checker.close()

    async def process_dataframe(
        self, df: pd.DataFrame, output_file: Path, url_column: str = "url"
    ) -> ProcessingStats:
        """Check the URLs in ``df[url_column]`` and write them to ``output_file``."""
        column = _resolve_column([str(c) for c in df.columns], url_column)
        if column is None:
            raise ValueError(f"Column '{url_column}' not found in DataFrame")
        output_file = Path(output_file)
        if output_file.suffix.lower() not in SUPPORTED_OUTPUT_FORMATS:
            raise ValueError(f"Unsupported output format '{output_file.suffix}'")
        output_file.parent.mkdir(parents=True, exist_ok=True)

        urls = [_cell_to_url(v) for v in df[column].tolist()]
        self.start_time = time.time()
        self.stats.total_input_urls = len(urls)
        self.stats.total_batches = -(-len(urls) // self.config.batch_size)
        staging = output_file if output_file.suffix.lower() == ".csv" else partial_path_for(output_file)
        writer = _ResultWriter(staging, None)
        writer.append([])
        try:
            for start in range(0, len(urls), self.config.batch_size):
                batch = urls[start:start + self.config.batch_size]
                results = await self.checker.check_websites_batch(batch)
                writer.append([r for r in results if self._wanted(r)])
                self.stats.batches_processed += 1
                self.update_stats(results)
                await self._notify(results)
                self.print_progress()
            if staging != output_file:
                self._finalize(staging, output_file)
            return self.stats
        finally:
            await self.checker.close()

    def generate_report(self, output_file: Path) -> Dict[str, Any]:
        """Write a JSON summary of the run to ``output_file`` and return it."""
        report = {
            "processing_summary": {
                "total_input_urls": self.stats.total_input_urls,
                "processed_urls": self.stats.processed,
                "active_websites": self.stats.active_websites,
                "inactive_websites": self.stats.inactive_websites,
                "error_websites": self.stats.error_websites,
                "success_rate": f"{self.stats.success_rate:.2f}%",
                "processing_time": f"{self.stats.elapsed_time / 60:.2f} minutes",
                "processing_rate": f"{self.stats.processing_rate:.2f} URLs/second",
            },
            "configuration": asdict(self.config),
            "checker_stats": asdict(self.checker.get_stats()),
            "timestamp": time.time(),
        }
        try:
            with open(output_file, "w", encoding="utf-8") as handle:
                json.dump(report, handle, indent=2, default=str)
            self.logger.info(f"Processing report saved to {output_file}")
        except OSError as exc:
            self.logger.error(f"Error saving report: {exc}")
        return report
