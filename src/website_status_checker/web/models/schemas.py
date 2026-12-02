"""Pydantic schemas for the web API."""

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class JobStatus(str, Enum):
    PENDING = "pending"  # uploaded, not started
    PROCESSING = "processing"
    COMPLETED = "completed"
    CANCELLED = "cancelled"  # stopped by the user; partial results are kept
    FAILED = "failed"


TERMINAL_STATUSES = (JobStatus.COMPLETED, JobStatus.CANCELLED, JobStatus.FAILED)


class ProcessingConfig(BaseModel):
    """Options for one job. Values above the server limits are clamped."""

    batch_size: int = Field(default=500, ge=1, le=10000)
    concurrent: int = Field(default=50, ge=1, le=1000)
    timeout: int = Field(default=10, ge=1, le=300)
    retry_count: int = Field(default=1, ge=0, le=10)
    url_column: str = Field(default="url", min_length=1, max_length=200)


class JobProgress(BaseModel):
    job_id: str
    status: JobStatus
    filename: str = ""
    total_urls: int = 0
    processed_urls: int = 0
    active_count: int = 0
    inactive_count: int = 0
    error_count: int = 0
    current_batch: int = 0
    total_batches: int = 0
    processing_rate: float = 0.0
    eta_seconds: float = 0.0
    start_time: datetime
    finished_time: Optional[datetime] = None
    errors: List[str] = Field(default_factory=list)


class UploadResponse(BaseModel):
    job_id: str
    filename: str
    size: int
    url_count: int
    columns: List[str] = Field(default_factory=list, description="Column names (CSV/Excel)")
    suggested_column: Optional[str] = None


class ProcessingResponse(BaseModel):
    status: str
    job_id: str
    message: str = ""
    config: Optional[ProcessingConfig] = None


class ResultsResponse(BaseModel):
    job_id: str
    total_count: int
    page: int
    limit: int
    total_pages: int
    results: List[Dict[str, Any]]


class StatisticsResponse(BaseModel):
    job_id: str
    active_count: int
    inactive_count: int
    error_count: int
    timeout_count: int
    invalid_url_count: int
    error_breakdown: Dict[str, int]
    response_time_avg: float
    response_time_min: float
    response_time_max: float
    processing_rate: float
