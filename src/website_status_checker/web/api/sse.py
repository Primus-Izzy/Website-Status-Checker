"""Server-Sent Events stream of job progress."""

import asyncio
import json

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from website_status_checker.web.models.schemas import TERMINAL_STATUSES
from website_status_checker.web.services import get_services
from website_status_checker.web.services.file_handler import is_valid_job_id

router = APIRouter()

POLL_INTERVAL = 0.25  # seconds between checks for changes
HEARTBEAT_INTERVAL = 15.0  # keep proxies from closing an idle stream


def _event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@router.get("/progress/{job_id}")
async def stream_progress(job_id: str, request: Request):
    """
    Stream the job's progress as JSON events until it finishes.

    Any number of clients can follow the same job; each receives the current
    state immediately and then every change.
    """
    jobs = get_services().jobs

    async def events():
        record = jobs.get_record(job_id) if is_valid_job_id(job_id) else None
        if record is None:
            yield _event({"error": "Job not found"})
            return
        last_version = -1
        loop = asyncio.get_running_loop()
        last_sent = loop.time()
        while True:
            if await request.is_disconnected():
                return
            record = jobs.get_record(job_id)
            if record is None:
                yield _event({"error": "Job expired"})
                return
            if record.version != last_version:
                last_version = record.version
                last_sent = loop.time()
                yield _event(json.loads(record.progress.model_dump_json()))
                if record.progress.status in TERMINAL_STATUSES:
                    return
            elif loop.time() - last_sent >= HEARTBEAT_INTERVAL:
                last_sent = loop.time()
                yield ": keep-alive\n\n"
            await asyncio.sleep(POLL_INTERVAL)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
