"""File upload endpoint."""

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile

from website_status_checker.core.batch import InputFileError
from website_status_checker.web.config import get_settings
from website_status_checker.web.middleware import limiter, upload_limit
from website_status_checker.web.middleware import metrics
from website_status_checker.web.models.schemas import UploadResponse
from website_status_checker.web.services import get_services
from website_status_checker.web.services.file_handler import ALLOWED_EXTENSIONS, UploadTooLarge

router = APIRouter()
logger = logging.getLogger(__name__)

# Browsers report CSV files inconsistently, so the extension and the parser
# decide; the content type only screens out obvious mismatches.
ALLOWED_CONTENT_TYPES = {
    "text/csv", "application/csv", "text/x-csv", "application/x-csv", "text/comma-separated-values",
    "text/plain", "application/vnd.ms-excel", "application/octet-stream", "",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


@router.post("/", response_model=UploadResponse)
@limiter.limit(upload_limit)
async def upload_file(request: Request, response: Response, file: UploadFile = File(...)):
    """Upload a CSV, Excel or text file. Returns the job ID, row count and columns."""
    settings = get_settings()
    services = get_services()
    filename = Path(file.filename or "").name
    suffix = Path(filename).suffix.lower()

    if suffix not in ALLOWED_EXTENSIONS:
        metrics.file_uploads_total.labels(status="rejected", file_type="other").inc()
        raise HTTPException(status_code=400, detail=f"Invalid file extension. Allowed: {', '.join(ALLOWED_EXTENSIONS)}")
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        metrics.file_uploads_total.labels(status="rejected", file_type=suffix[1:]).inc()
        raise HTTPException(status_code=400, detail=f"Invalid file type: {content_type}")
    if file.size is not None and file.size > settings.max_upload_size_bytes:
        raise HTTPException(status_code=413, detail=f"File too large. Maximum size is {settings.max_upload_size_mb}MB")

    logger.info(f"Processing upload: {filename} ({file.size or 0} bytes)")
    try:
        job_id, path, size = await services.files.save_upload(file, settings.max_upload_size_bytes)
    except UploadTooLarge:
        raise HTTPException(
            status_code=413, detail=f"File too large. Maximum size is {settings.max_upload_size_mb}MB"
        ) from None

    try:
        rows, columns, suggested = await asyncio.to_thread(services.files.inspect, path)
    except InputFileError as exc:
        path.unlink(missing_ok=True)
        metrics.file_uploads_total.labels(status="rejected", file_type=suffix[1:]).inc()
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if rows == 0:
        path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="The file contains no rows")
    if rows > settings.max_urls_per_job:
        path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=413,
            detail=f"The file has {rows:,} rows; this server accepts up to {settings.max_urls_per_job:,} per job",
        )

    services.jobs.create_job(job_id, filename, path, rows)
    metrics.file_uploads_total.labels(status="accepted", file_type=suffix[1:]).inc()
    logger.info(f"Upload accepted: job_id={job_id}, rows={rows}")
    return UploadResponse(
        job_id=job_id, filename=filename, size=size, url_count=rows, columns=columns, suggested_column=suggested,
    )
