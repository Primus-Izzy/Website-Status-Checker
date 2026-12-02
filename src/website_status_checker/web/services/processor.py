"""Runs jobs in the background with the core BatchProcessor."""

import asyncio
import logging
import time
from typing import List

from website_status_checker.core.batch import BatchConfig, BatchProcessor, InputFileError, ProcessingStats
from website_status_checker.core.checker import CheckResult
from website_status_checker.web.config import get_settings
from website_status_checker.web.middleware import metrics
from website_status_checker.web.models.schemas import JobStatus, ProcessingConfig
from website_status_checker.web.services.file_handler import FileHandler
from website_status_checker.web.services.job_manager import JobManager

logger = logging.getLogger(__name__)


def clamp_config(config: ProcessingConfig) -> ProcessingConfig:
    """Apply the server-side limits to the options a client asked for."""
    settings = get_settings()
    return config.model_copy(
        update={
            "concurrent": min(config.concurrent, settings.max_concurrency_per_job),
            "timeout": min(config.timeout, settings.max_timeout_seconds),
            "retry_count": min(config.retry_count, settings.max_retries),
        }
    )


class ProcessorService:
    """Starts, tracks and cancels jobs."""

    def __init__(self, job_manager: JobManager, file_handler: FileHandler):
        self.job_manager = job_manager
        self.file_handler = file_handler

    def start(self, job_id: str, config: ProcessingConfig) -> None:
        record = self.job_manager.get_record(job_id)
        if record is None:
            raise KeyError(job_id)
        self.job_manager.update(job_id, status=JobStatus.PROCESSING)
        record.task = asyncio.create_task(self.process_job(job_id, config), name=f"job-{job_id}")

    async def process_job(self, job_id: str, config: ProcessingConfig) -> None:
        record = self.job_manager.get_record(job_id)
        if record is None:
            return
        settings = get_settings()
        batch_config = BatchConfig(
            batch_size=config.batch_size,
            max_concurrent=config.concurrent,
            timeout=config.timeout,
            retry_count=config.retry_count,
            verify_ssl=settings.ssl_verify_default,
            allow_private_networks=False,  # URLs come from users: never reach internal addresses
        )

        def on_progress(stats: ProcessingStats, results: List[CheckResult]) -> None:
            eta = 0.0
            if stats.processing_rate > 0 and stats.total_input_urls:
                eta = max(0.0, (stats.total_input_urls - stats.processed) / stats.processing_rate)
            self.job_manager.update(
                job_id,
                total_urls=stats.total_input_urls,
                processed_urls=stats.processed,
                active_count=stats.active_websites,
                inactive_count=stats.inactive_websites,
                error_count=stats.error_websites,
                current_batch=stats.batches_processed,
                total_batches=stats.total_batches,
                processing_rate=round(stats.processing_rate, 2),
                eta_seconds=round(eta, 1),
            )
            metrics.record_results(results)

        processor = BatchProcessor(
            batch_config,
            progress_callback=on_progress,
            should_stop=lambda: record.cancel_requested,
        )
        started = time.monotonic()
        metrics.active_jobs.inc()
        outcome = "failed"
        try:
            await processor.process_file(record.upload_path, self.file_handler.results_path(job_id), config.url_column)
            outcome = "cancelled" if processor.stopped else "completed"
            self.job_manager.update(
                job_id,
                status=JobStatus.CANCELLED if processor.stopped else JobStatus.COMPLETED,
                processed_urls=processor.stats.processed,
                eta_seconds=0.0,
            )
        except InputFileError as exc:
            self.job_manager.add_error(job_id, str(exc))
            self.job_manager.update(job_id, status=JobStatus.FAILED)
        except asyncio.CancelledError:
            self.job_manager.add_error(job_id, "The server stopped while the job was running")
            self.job_manager.update(job_id, status=JobStatus.FAILED)
            raise
        except Exception:  # noqa: BLE001 - report failure to the client, details to the log
            logger.exception("Job %s failed", job_id)
            self.job_manager.add_error(job_id, "Processing failed because of an internal error")
            self.job_manager.update(job_id, status=JobStatus.FAILED)
        finally:
            metrics.active_jobs.dec()
            metrics.batch_processing_total.labels(status=outcome).inc()
            metrics.batch_processing_duration_seconds.observe(time.monotonic() - started)
