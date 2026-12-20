"""Chrome extension API (/api/ext/*). Identity, Origin allowlist, CORS and rate limit live in auth.SecurityMiddleware."""
from __future__ import annotations

import asyncio
import json
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import ValidationError

from .. import ext
from ..actions import SUBMITTABLE

router = APIRouter(prefix="/api/ext")
LIST_STATUSES = {"ready_to_submit", "package_ready", "awaiting_approval"}
STATUS_RE = re.compile(r"^[a-z_]{1,30}$")


def _err(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _job(request: Request, jid: int) -> dict | None:
    return await request.app.state.repo.career_one(
        "SELECT j.id, j.status, j.title, j.apply_url, j.package_path, co.name company FROM jobs j "
        "JOIN companies co ON co.id=j.company_id WHERE j.id=?", [jid])


@router.get("/jobs")
async def jobs(request: Request, status: str = "ready_to_submit,package_ready"):
    wanted = [s for s in status.split(",") if s]
    if not wanted or len(wanted) > 4 or not all(STATUS_RE.match(s) and s in LIST_STATUSES for s in wanted):
        return _err(422, "status must be a comma list of: " + ", ".join(sorted(LIST_STATUSES)))
    rows = await request.app.state.repo.career(
        f"SELECT j.id, co.name company, j.title, j.apply_url, j.status FROM jobs j JOIN companies co ON co.id=j.company_id "
        f"WHERE j.status IN ({','.join('?' * len(wanted))}) ORDER BY j.id DESC LIMIT 100", wanted)
    return {"jobs": rows}


@router.get("/jobs/{jid}/fill-plan")
async def fill_plan(request: Request, jid: int):
    job = await _job(request, jid)
    if not job:
        return _err(404, "job not found")
    try:
        plan, _ = await asyncio.to_thread(ext.load_plan, request.app.state.settings.packages_dir,
                                          job["package_path"], jid)
    except ext.ExtError as e:
        return _err(e.status, e.message)
    body = plan.public()
    body["status"] = job["status"]
    return body


@router.get("/jobs/{jid}/file/{role}")
async def file(request: Request, jid: int, role: str):
    if role not in ext.ROLES:
        return _err(404, "unknown file role")
    job = await _job(request, jid)
    if not job:
        return _err(404, "job not found")
    try:
        plan, d = await asyncio.to_thread(ext.load_plan, request.app.state.settings.packages_dir,
                                          job["package_path"], jid)
        entry = next((f for f in plan.files if f.role == role), None)
        if entry is None:
            return _err(404, f"the fill plan has no {role}")
        data = await asyncio.to_thread(ext.read_regular, d, entry.filename, ext.PDF_MAX_BYTES)
    except ext.ExtError as e:
        return _err(e.status, e.message)
    if not data.startswith(b"%PDF-"):
        return _err(415, "file is not a PDF")
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{role}.pdf"', "X-Filename": entry.filename})


@router.post("/jobs/{jid}/form-snapshot")
async def form_snapshot(request: Request, jid: int):
    job = await _job(request, jid)
    if not job:
        return _err(404, "job not found")
    try:
        snap = ext.SnapshotIn.model_validate_json(await request.body())
    except ValidationError as e:
        return _err(422, "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:5])[:400])
    s = request.app.state.settings
    payload = json.dumps([f.model_dump() for f in snap.fields], ensure_ascii=False)
    r = await request.app.state.db.run("form-snapshot", "add", str(jid), f"--origin={snap.url_origin}",
                                       "--fields-file", "-", stdin=payload, actor=s.ext_actor)
    if not r.ok:
        return _err(422, r.message)
    return {"ok": True, "id": r.data.get("id"), "fields": len(snap.fields)}


@router.post("/jobs/{jid}/submitted")
async def submitted(request: Request, jid: int):
    # Body is ignored but must be JSON (middleware); the operator's explicit click in the extension popup is the trigger.
    job = await _job(request, jid)
    if not job:
        return _err(404, "job not found")
    if job["status"] not in (*SUBMITTABLE, "package_ready"):
        return _err(409, f"job is {job['status']}, not ready to submit")
    r = await request.app.state.db.run("job", "status", str(jid), "applied",
                                       "--note=Marked submitted from the Chrome extension",
                                       actor=request.app.state.settings.ext_actor)
    if not r.ok:
        return _err(422, r.message)
    request.app.state.live.poke()
    return {"ok": True, "status": "applied"}
