from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

router = APIRouter()


@router.get("/healthz")
async def healthz(request: Request):
    repo = request.app.state.repo
    return JSONResponse({"ok": True, "career_db": repo.career_ok(), "kanban_db": repo.kanban_ok()})


@router.get("/events/stream")
async def events_stream(request: Request):
    raw = request.headers.get("last-event-id", "")
    last = int(raw) if raw.isdigit() else None
    live = request.app.state.live
    return StreamingResponse(live.stream(last), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
