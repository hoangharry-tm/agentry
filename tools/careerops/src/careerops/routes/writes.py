"""POST endpoints. Each validates with Pydantic, then calls the careerdb CLI (the only write path)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from .. import queries as q
from ..actions import (
    JD_MAX,
    SUBMITTABLE,
    CadenceForm,
    ContactEditForm,
    ContactLinkForm,
    ContactUnlinkForm,
    DraftStatusForm,
    InteractionForm,
    JobAddForm,
    JobEditForm,
    JobNotesForm,
    JobStatusForm,
    LinkEditForm,
    NewLinkForm,
    NextActionForm,
    WriteResult,
)

router = APIRouter()


def _flash(request: Request, result: WriteResult, status: int | None = None):
    templates = request.app.state.templates
    if result.ok:
        request.app.state.live.poke()  # publish our own change right away
    return templates.TemplateResponse(request, "partials/flash.html", {"result": result},
                                      status_code=status or (200 if result.ok else 422))


def _bad(request: Request, exc: ValidationError):
    parts = []
    for e in exc.errors():
        loc = ".".join(str(x) for x in e["loc"])
        parts.append(f"{loc}: {e['msg']}" if loc else e["msg"])
    return _flash(request, WriteResult(ok=False, message="; ".join(parts)[:400]), 422)


async def _form(request: Request) -> dict:
    form = await request.form()
    return {k: v for k, v in form.items() if isinstance(v, str)}


async def _job_add_fragment(request: Request, form: dict, errs: dict, status: int = 422):
    html = request.app.state.templates.get_template("partials/job_add.html").render(
        v=_plain(form), errs=errs, jd_max=JD_MAX, companies=await q.company_names(request.app.state.repo), request=request)
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/jobs/new")
async def job_add(request: Request):
    form = await _form(request)
    try:
        f = JobAddForm.model_validate(form)
    except ValidationError as e:
        return await _job_add_fragment(request, form, _errors(e))
    result = await request.app.state.db.job_add(f)
    if not result.ok:
        field = "url" if "already saved" in result.message else "_form"
        return await _job_add_fragment(request, form, {field: result.message})
    resp = _flash(request, WriteResult(ok=True, message=f"Added job {result.data.get('id')}", data=result.data))
    resp.headers["HX-Reswap"] = "none"
    return resp


@router.post("/jobs/{jid}/status")
async def job_status(request: Request, jid: int):
    try:
        f = JobStatusForm.model_validate(await _form(request))
    except ValidationError as e:
        return _bad(request, e)
    return _flash(request, await request.app.state.db.job_status(jid, f))


@router.post("/jobs/{jid}/submitted")
async def job_submitted(request: Request, jid: int):
    """the operator's explicit click: ready_to_submit / awaiting_approval -> applied."""
    row = await request.app.state.repo.career_one("SELECT status FROM jobs WHERE id=?", [jid])
    if not row:
        return _flash(request, WriteResult(ok=False, message="Job not found"), 404)
    if row["status"] not in SUBMITTABLE:
        return _flash(request, WriteResult(ok=False, message=f"Job is {row['status']}, not ready to submit"), 409)
    return _flash(request, await request.app.state.db.job_submitted(jid))


@router.post("/jobs/{jid}/notes")
async def job_notes(request: Request, jid: int):
    try:
        f = JobNotesForm.model_validate(await _form(request))
    except ValidationError as e:
        return _bad(request, e)
    return _flash(request, await request.app.state.db.job_notes(jid, f))


@router.post("/jobs/{jid}/edit")
async def job_edit(request: Request, jid: int):
    try:
        f = JobEditForm.model_validate(await _form(request))
    except ValidationError as e:
        return _bad(request, e)
    result = await request.app.state.db.job_edit(jid, f)
    if not result.ok and result.message == "No changes to save":  # same as the contact drawer: close quietly
        result = WriteResult(ok=True, message="No changes to save")
    return _flash(request, result)


@router.post("/drafts/{did}/status")
async def draft_status(request: Request, did: int):
    try:
        f = DraftStatusForm.model_validate(await _form(request))
    except ValidationError as e:
        return _bad(request, e)
    row = await request.app.state.repo.career_one("SELECT status FROM drafts WHERE id=?", [did])
    if not row:
        return _flash(request, WriteResult(ok=False, message="Draft not found"), 404)
    if row["status"] != "draft":
        return _flash(request, WriteResult(ok=False, message=f"Draft is already {row['status']}"), 409)
    return _flash(request, await request.app.state.db.draft_status(did, f))


def _errors(exc: ValidationError) -> dict[str, str]:
    """{field: message} for inline field errors; the first message per field wins."""
    out: dict[str, str] = {}
    for e in exc.errors():
        key = str(e["loc"][0]) if e["loc"] else "_form"
        msg = "This field is required" if e["type"] in ("missing", "string_too_short") else \
            e["msg"].removeprefix("Value error, ")
        out.setdefault(key, msg)
    return out


def _with_flash(request: Request, html: str, result: WriteResult | None, status: int) -> HTMLResponse:
    """Fragment + (on success) an out-of-band flash into #flash, so the page still announces the write."""
    if result is not None and result.ok:
        flash = request.app.state.templates.get_template("partials/flash.html").render(result=result, request=request)
        html += f'<div id="flash" hx-swap-oob="innerHTML">{flash}</div>'
        request.app.state.live.poke()
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


def _plain(form: dict) -> dict:
    return {k: v for k, v in form.items() if k != "ui" and not k.startswith("o_")}


async def _connections(request: Request, cid: int, result: WriteResult | None, errs: dict | None = None):
    from .pages import contact_page_ctx  # local import: pages is a sibling router module
    d = await q.contact_detail(request.app.state.repo, cid)
    if not d:
        return _flash(request, WriteResult(ok=False, message="Contact not found"), 404)
    ctx = await contact_page_ctx(request, d)
    html = request.app.state.templates.get_template("partials/contact_connections.html").render(
        {**ctx, "errs": errs or {}, "request": request})
    return _with_flash(request, html, result, 422 if errs else 200)


@router.post("/contacts/{cid}/links")
async def contact_link(request: Request, cid: int):
    try:
        f = ContactLinkForm.model_validate(await _form(request))
    except ValidationError as e:
        return await _connections(request, cid, None, _errors(e))
    result = await request.app.state.db.contact_link(cid, f)
    if not result.ok:
        return await _connections(request, cid, None, {"_form": result.message})
    return await _connections(request, cid, result)


@router.post("/contacts/{cid}/unlink")
async def contact_unlink(request: Request, cid: int):
    try:
        f = ContactUnlinkForm.model_validate(await _form(request))
    except ValidationError as e:
        return _bad(request, e)
    if cid not in (f.a, f.b):
        return _flash(request, WriteResult(ok=False, message="That connection does not involve this contact"), 422)
    result = await request.app.state.db.contact_unlink(f)
    if not result.ok:
        return _flash(request, result)
    return await _connections(request, cid, result)


async def _edit_fragment(request: Request, cid: int, form: dict, errs: dict, status: int = 422):
    row = await request.app.state.repo.career_one("SELECT * FROM contacts WHERE id=?", [cid])
    if not row:
        return _flash(request, WriteResult(ok=False, message="Contact not found"), 404)
    orig = {k[2:]: v for k, v in form.items() if k.startswith("o_")}
    html = request.app.state.templates.get_template("partials/contact_edit.html").render(
        c=row, stages=q.STAGES, warmths=q.WARMTH, v=_plain(form), errs=errs, orig=orig, request=request)
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/contacts/{cid}/edit")
async def contact_edit(request: Request, cid: int):
    form = await _form(request)
    drawer = form.get("ui") == "drawer"
    try:
        f = ContactEditForm.model_validate(form)
    except ValidationError as e:
        if drawer:
            return await _edit_fragment(request, cid, form, _errors(e))
        return _bad(request, e)
    result = await request.app.state.db.contact_update(cid, f)
    if drawer:
        if not result.ok and result.message == "No changes to save":
            result = WriteResult(ok=True, message="No changes to save")
        elif not result.ok:
            return await _edit_fragment(request, cid, form, {"_form": result.message})
        # Success keeps the (soon closed) form in place: the drawer script needs the submitting form attached.
        resp = _flash(request, result)
        resp.headers["HX-Reswap"] = "none"
        return resp
    return _flash(request, result)


@router.post("/contacts/{cid}/next")
async def contact_next(request: Request, cid: int):
    try:
        n = NextActionForm.model_validate(await _form(request))
    except ValidationError as e:
        return _bad(request, e)
    if n.op == "done":
        data = {"next_action": "", "next_action_date": ""}
    else:
        days = 3 if n.op == "snooze_3" else 7
        data = {"next_action_date": (dt.date.fromisoformat(q.today()) + dt.timedelta(days=days)).isoformat()}
    try:
        f = ContactEditForm.model_validate({**data, "o_next_action": n.o_next_action, "o_next_action_date": n.o_next_action_date})
    except ValidationError as e:
        return _bad(request, e)
    result = await request.app.state.db.contact_update(cid, f)
    if result.ok:
        result = WriteResult(ok=True, message="Next action cleared" if n.op == "done" else "Snoozed")
    return _flash(request, result)


@router.post("/contacts/{cid}/interaction")
async def interaction(request: Request, cid: int):
    form = await _form(request)
    composer = form.get("ui") == "composer"
    try:
        f = InteractionForm.model_validate(form)
    except ValidationError as e:
        if composer:
            return await _composer(request, cid, form, None, _errors(e))
        return _bad(request, e)
    result = await request.app.state.db.interaction_add(cid, f)
    if composer:
        if not result.ok:
            return await _composer(request, cid, form, None, {"_form": result.message})
        return await _composer(request, cid, {}, result, {})
    return _flash(request, result)


async def _composer(request: Request, cid: int, form: dict, result: WriteResult | None, errs: dict):
    ctx = await q.composer_ctx(request.app.state.repo, cid)
    if not ctx:
        return _flash(request, WriteResult(ok=False, message="Contact not found"), 404)
    html = request.app.state.templates.get_template("partials/contact_composer.html").render(
        **ctx, v=_plain(form), errs=errs, open_=bool(errs), request=request)
    return _with_flash(request, html, result, 422 if errs else 200)


@router.post("/contacts/{cid}/cadence")
async def contact_cadence(request: Request, cid: int):
    try:
        f = CadenceForm.model_validate(await _form(request))
        f.days()
    except (ValidationError, ValueError) as e:
        return _bad(request, e) if isinstance(e, ValidationError) else _flash(request, WriteResult(ok=False, message=str(e)), 422)
    result = await request.app.state.db.contact_cadence(cid, f)
    if result.ok:
        result = WriteResult(ok=True, message="Keep-in-touch updated")
    elif result.message == "No changes to save":
        result = WriteResult(ok=True, message="Keep-in-touch updated")
    return _flash(request, result)


@router.post("/contacts/{cid}/links/edit")
async def contact_link_edit(request: Request, cid: int):
    try:
        f = LinkEditForm.model_validate(await _form(request))
    except ValidationError as e:
        return _bad(request, e)
    if cid not in (f.a, f.b):
        return _flash(request, WriteResult(ok=False, message="That connection does not involve this contact"), 422)
    result = await request.app.state.db.contact_link_edit(f)
    if not result.ok:
        return await _connections(request, cid, None, {"_form": result.message})
    return await _connections(request, cid, WriteResult(ok=True, message="Connection updated"))


@router.post("/contacts/{cid}/links/new")
async def contact_link_new(request: Request, cid: int):
    try:
        f = NewLinkForm.model_validate(await _form(request))
    except ValidationError as e:
        return await _connections(request, cid, None, _errors(e))
    result = await request.app.state.db.contact_add_link(cid, f)
    if not result.ok:
        return await _connections(request, cid, None, {"_form": result.message})
    return await _connections(request, cid, result)
