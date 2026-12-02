"""In-memory registry of jobs and their progress."""

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from website_status_checker.web.models.schemas import TERMINAL_STATUSES, JobProgress, JobStatus


@dataclass
class JobRecord:
    progress: JobProgress
    upload_path: Path
    created: float = field(default_factory=time.time)
    task: Optional["asyncio.Task[None]"] = None
    cancel_requested: bool = False
    version: int = 0  # bumped on every change, used by the SSE stream


class JobManager:
    """
    Tracks jobs for the lifetime of the process.

    Job state is kept in memory, so the web app must run as a single process
    (one uvicorn worker). Jobs and their files are removed after
    ``JOB_RETENTION_HOURS``.
    """

    def __init__(self) -> None:
        self._jobs: Dict[str, JobRecord] = {}

    def create_job(self, job_id: str, filename: str, upload_path: Path, total_urls: int) -> JobProgress:
        progress = JobProgress(
            job_id=job_id,
            status=JobStatus.PENDING,
            filename=filename,
            total_urls=total_urls,
            start_time=datetime.now(),
        )
        self._jobs[job_id] = JobRecord(progress=progress, upload_path=upload_path)
        return progress

    def get_record(self, job_id: str) -> Optional[JobRecord]:
        return self._jobs.get(job_id)

    def get_job(self, job_id: str) -> Optional[JobProgress]:
        record = self._jobs.get(job_id)
        return record.progress if record else None

    def update(self, job_id: str, **fields) -> None:
        record = self._jobs.get(job_id)
        if record is None:
            return
        for key, value in fields.items():
            setattr(record.progress, key, value)
        if fields.get("status") in TERMINAL_STATUSES and record.progress.finished_time is None:
            record.progress.finished_time = datetime.now()
        record.version += 1

    def add_error(self, job_id: str, message: str) -> None:
        record = self._jobs.get(job_id)
        if record is not None:
            record.progress.errors.append(message)
            record.version += 1

    def running_count(self) -> int:
        return sum(1 for r in self._jobs.values() if r.progress.status is JobStatus.PROCESSING)

    def request_cancel(self, job_id: str) -> bool:
        record = self._jobs.get(job_id)
        if record is None or record.progress.status is not JobStatus.PROCESSING:
            return False
        record.cancel_requested = True
        record.version += 1
        return True

    def expired_jobs(self, max_age_hours: float) -> List[str]:
        """IDs of finished or never-started jobs older than ``max_age_hours``."""
        cutoff = time.time() - max_age_hours * 3600
        return [
            job_id
            for job_id, record in self._jobs.items()
            if record.created < cutoff and record.progress.status is not JobStatus.PROCESSING
        ]

    def remove(self, job_id: str) -> None:
        self._jobs.pop(job_id, None)

    def running_tasks(self) -> List["asyncio.Task[None]"]:
        return [r.task for r in self._jobs.values() if r.task is not None and not r.task.done()]

    def __len__(self) -> int:
        return len(self._jobs)
