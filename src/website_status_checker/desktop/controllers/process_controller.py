"""Runs a batch job in a background thread and reports progress to the Tk main loop."""

import asyncio
import queue
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from website_status_checker.core.batch import BatchConfig, BatchProcessor, ProcessingStats
from website_status_checker.core.checker import CheckResult


def stats_to_dict(stats: ProcessingStats, error_breakdown: Optional[Dict[str, int]] = None) -> Dict[str, Any]:
    """Flatten ProcessingStats into the keys the progress and statistics tabs display."""
    total = stats.total_input_urls
    processed = stats.processed
    eta = (total - processed) / stats.processing_rate if stats.processing_rate > 0 and total else -1
    return {
        "total": total,
        "processed": processed,
        "active": stats.active_websites,
        "inactive": stats.inactive_websites,
        "errors": stats.error_websites,
        "processing_rate": stats.processing_rate,
        "elapsed_time": stats.elapsed_time,
        "eta": eta,
        "progress": (processed / total * 100) if total else 0.0,
        "resumed": stats.resumed_rows,
        "error_breakdown": dict(error_breakdown or {}),
    }


class ProcessController:
    """
    Start, pause, resume and stop processing without blocking the GUI.

    Messages are put on :attr:`progress_queue` as ``{"type", "data", "timestamp"}``
    dicts. Types: ``started``, ``batch_complete``, ``complete``, ``paused``,
    ``stopped`` and ``error``. The queue is unbounded so the final message can
    never be dropped (the old bounded queue could lose "complete" and leave
    the GUI waiting forever).

    Pause stops after the current batch and keeps the progress file next to
    the output; resume continues from it with ``resume=True``.
    """

    def __init__(self) -> None:
        self.progress_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self.stop_event = threading.Event()
        self._pause_requested = False
        self.processing_thread: Optional[threading.Thread] = None
        self._last_update = 0.0

    def start_processing(self, input_file: Path, output_file: Path, config: dict, resume: bool = False) -> None:
        if self.processing_thread is not None:
            # The final message is sent just before the thread exits; allow it to finish.
            self.processing_thread.join(timeout=0.5)
        if self.is_running():
            raise RuntimeError("Processing already in progress")
        self.stop_event.clear()
        self._pause_requested = False
        batch_config = BatchConfig(
            batch_size=int(config.get("batch_size", 1000)),
            max_concurrent=int(config.get("concurrent", 100)),
            timeout=int(config.get("timeout", 10)),
            retry_count=int(config.get("retry_count", 2)),
            include_inactive=bool(config.get("include_inactive", True)),
            include_errors=bool(config.get("include_errors", True)),
            verify_ssl=bool(config.get("verify_ssl", True)),
        )
        self.processing_thread = threading.Thread(
            target=self._run,
            args=(Path(input_file), Path(output_file), config.get("url_column", "url"), batch_config, resume),
            name="website-status-checker",
            daemon=True,
        )
        self.processing_thread.start()

    def _send(self, msg_type: str, data: Dict[str, Any]) -> None:
        self.progress_queue.put({"type": msg_type, "data": data, "timestamp": time.time()})

    def _run(self, input_file: Path, output_file: Path, url_column: str, config: BatchConfig, resume: bool) -> None:
        breakdown: Counter = Counter()

        def on_batch(stats: ProcessingStats, results: List[CheckResult]) -> None:
            for result in results:
                if result.error_category is not None:
                    breakdown[result.error_category.value] += 1
            now = time.monotonic()
            # At most ten updates a second; the final state is always sent separately.
            if now - self._last_update >= 0.1:
                self._last_update = now
                self._send("batch_complete", stats_to_dict(stats, breakdown))

        processor = BatchProcessor(config, progress_callback=on_batch, should_stop=self.stop_event.is_set)
        try:
            total = processor.count_input_rows(input_file, url_column)
            self._send("started", {"total_urls": total, "resume": resume})
            stats = asyncio.run(processor.process_file(input_file, output_file, url_column, resume=resume))
            data = stats_to_dict(stats, breakdown)
            data["output_file"] = str(output_file)
            if processor.stopped:
                self._send("paused" if self._pause_requested else "stopped", data)
            else:
                self._send("complete", data)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            self._send("error", {"message": str(exc), "exception": type(exc).__name__})

    def pause_processing(self) -> None:
        """Stop after the current batch, keeping progress so the run can be resumed."""
        self._pause_requested = True
        self.stop_event.set()

    def stop_processing(self) -> None:
        """Stop after the current batch."""
        self._pause_requested = False
        self.stop_event.set()

    def get_progress_update(self) -> Optional[Dict[str, Any]]:
        try:
            return self.progress_queue.get_nowait()
        except queue.Empty:
            return None

    def is_running(self) -> bool:
        return self.processing_thread is not None and self.processing_thread.is_alive()

    def wait(self, timeout: Optional[float] = None) -> bool:
        """Wait for the background thread to finish (used by tests and on exit)."""
        if self.processing_thread is not None:
            self.processing_thread.join(timeout)
        return not self.is_running()
