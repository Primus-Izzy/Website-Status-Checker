"""Results and export endpoints."""

import asyncio
import json
import math
import threading
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from website_status_checker.core.batch import RESULT_COLUMNS, read_results_csv
from website_status_checker.web.models.schemas import ResultsResponse
from website_status_checker.web.services import get_services
from website_status_checker.web.services.file_handler import is_valid_job_id

router = APIRouter()

# The "Errors" filter in the UI covers every status that is not an HTTP answer.
STATUS_GROUPS = {"errors": ["error", "timeout", "invalid_url"]}
SORTABLE = {"url", "status_result", "status_code", "response_time", "error_category", "final_url"}

_cache: Dict[str, Tuple[Tuple[int, int], pd.DataFrame]] = {}
_cache_lock = threading.Lock()


def load_results(path: Path) -> pd.DataFrame:
    """Read a results CSV, re-using the parsed frame while the file is unchanged."""
    stat = path.stat()
    key = (stat.st_mtime_ns, stat.st_size)
    with _cache_lock:
        cached = _cache.get(str(path))
        if cached and cached[0] == key:
            return cached[1]
    frame = read_results_csv(path) if stat.st_size else pd.DataFrame(columns=RESULT_COLUMNS)
    with _cache_lock:
        if len(_cache) > 32:
            _cache.clear()
        _cache[str(path)] = (key, frame)
    return frame


def results_file(job_id: str) -> Path:
    services = get_services()
    if not is_valid_job_id(job_id) or services.jobs.get_record(job_id) is None:
        raise HTTPException(status_code=404, detail="Job not found")
    path = services.files.results_path(job_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="No results yet")
    return path


def parse_status_filter(value: Optional[str]):
    if not value:
        return None
    statuses = []
    for part in value.split(","):
        part = part.strip().lower()
        statuses.extend(STATUS_GROUPS.get(part, [part]))
    return statuses


@router.get("/{job_id}", response_model=ResultsResponse)
async def get_results(
    job_id: str,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=1000),
    filter_status: Optional[str] = Query(None, description="Status(es), comma-separated; 'errors' = error,timeout,invalid_url"),
    sort_by: Optional[str] = Query(None, description="Column to sort by (default: input order)"),
    descending: bool = False,
):
    """A page of results. Available while the job runs (partial results) and after it finishes."""
    df = await asyncio.to_thread(load_results, results_file(job_id))
    statuses = parse_status_filter(filter_status)
    if statuses:
        df = df[df["status_result"].isin(statuses)]
    if sort_by:
        if sort_by not in SORTABLE:
            raise HTTPException(status_code=400, detail=f"sort_by must be one of: {', '.join(sorted(SORTABLE))}")
        df = df.sort_values(by=sort_by, ascending=not descending, kind="stable")
    total = len(df)
    start = (page - 1) * limit
    page_rows = df.iloc[start:start + limit]
    return ResultsResponse(
        job_id=job_id,
        total_count=total,
        page=page,
        limit=limit,
        total_pages=max(1, math.ceil(total / limit)),
        results=json.loads(page_rows.to_json(orient="records")),
    )


@router.get("/{job_id}/export")
async def export_results(job_id: str, format: str = Query("csv", pattern="^(csv|json|xlsx)$")):
    """Download all results as CSV, JSON or Excel."""
    source = results_file(job_id)
    if format == "csv":
        return FileResponse(source, media_type="text/csv", filename=f"results_{job_id}.csv")

    target = get_services().files.export_path(job_id, format)

    def convert() -> None:
        if target.exists() and target.stat().st_mtime_ns >= source.stat().st_mtime_ns:
            return
        df = load_results(source)
        tmp = target.with_name(target.name + ".tmp")
        if format == "json":
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(json.loads(df.to_json(orient="records")), handle, indent=2, ensure_ascii=False)
        else:
            df.to_excel(tmp, index=False, engine="openpyxl")
        tmp.replace(target)

    await asyncio.to_thread(convert)
    media = "application/json" if format == "json" else (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return FileResponse(target, media_type=media, filename=f"results_{job_id}.{format}")
