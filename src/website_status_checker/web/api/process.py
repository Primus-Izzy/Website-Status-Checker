"""Job control endpoints."""

from fastapi import APIRouter, HTTPException, Request, Response

from website_status_checker.web.config import get_settings
from website_status_checker.web.middleware import jobs_limit, limiter
from website_status_checker.web.models.schemas import JobProgress, JobStatus, ProcessingConfig, ProcessingResponse
from website_status_checker.web.services import get_services
from website_status_checker.web.services.file_handler import is_valid_job_id
from website_status_checker.web.services.processor import clamp_config

router = APIRouter()


def _record_or_404(job_id: str):
    record = get_services().jobs.get_record(job_id) if is_valid_job_id(job_id) else None
    if record is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return record


@router.post("/start/{job_id}", response_model=ProcessingResponse)
@limiter.limit(jobs_limit)
async def start_processing(job_id: str, config: ProcessingConfig, request: Request, response: Response):
    """Start checking the uploaded file. Options above the server limits are lowered to the limit."""
    services = get_services()
    record = _record_or_404(job_id)
    if record.progress.status is not JobStatus.PENDING:
        raise HTTPException(status_code=409, detail=f"Job is already {record.progress.status.value}")
    if services.jobs.running_count() >= get_settings().max_concurrent_jobs:
        raise HTTPException(status_code=429, detail="Too many jobs are running. Try again in a minute.",
                            headers={"Retry-After": "60"})
    effective = clamp_config(config)
    services.processor.start(job_id, effective)
    return ProcessingResponse(status="started", job_id=job_id, message="Processing started", config=effective)


@router.post("/cancel/{job_id}", response_model=ProcessingResponse)
async def cancel_processing(job_id: str):
    """Stop a running job after the current batch. Results so far are kept."""
    record = _record_or_404(job_id)
    if not get_services().jobs.request_cancel(job_id):
        raise HTTPException(status_code=409, detail=f"Job is {record.progress.status.value}, not processing")
    return ProcessingResponse(status="cancelling", job_id=job_id, message="The job will stop after the current batch")


@router.get("/status/{job_id}", response_model=JobProgress)
async def get_status(job_id: str):
    """Current progress of a job."""
    return _record_or_404(job_id).progress
