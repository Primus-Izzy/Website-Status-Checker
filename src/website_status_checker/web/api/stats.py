"""Statistics endpoint."""

import asyncio

from fastapi import APIRouter

from website_status_checker.web.api.results import load_results, results_file
from website_status_checker.web.models.schemas import StatisticsResponse

router = APIRouter()


@router.get("/{job_id}", response_model=StatisticsResponse)
async def get_statistics(job_id: str):
    """Counts by status and error category, and response-time figures."""
    df = await asyncio.to_thread(load_results, results_file(job_id))
    counts = df["status_result"].value_counts().to_dict() if len(df) else {}
    categories = df.loc[df["error_category"] != "", "error_category"] if len(df) else df.get("error_category", [])
    answered = df.loc[df["status_code"] > 0, "response_time"] if len(df) else []
    rate = 0.0
    if len(df) > 1:
        span = float(df["timestamp"].max() - df["timestamp"].min())
        if span > 0:
            rate = len(df) / span
    return StatisticsResponse(
        job_id=job_id,
        active_count=int(counts.get("active", 0)),
        inactive_count=int(counts.get("inactive", 0)),
        error_count=int(counts.get("error", 0)),
        timeout_count=int(counts.get("timeout", 0)),
        invalid_url_count=int(counts.get("invalid_url", 0)),
        error_breakdown={str(k): int(v) for k, v in categories.value_counts().to_dict().items()} if len(df) else {},
        response_time_avg=float(answered.mean()) if len(answered) else 0.0,
        response_time_min=float(answered.min()) if len(answered) else 0.0,
        response_time_max=float(answered.max()) if len(answered) else 0.0,
        processing_rate=round(rate, 2),
    )
