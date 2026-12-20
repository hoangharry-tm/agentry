"""Company pages (wave 8, owner W4): list/board, detail, edit drawer, status / priority popovers."""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from .. import companies_q as cq
from .. import filters as flt
from ..actions import CompanyEditForm, WriteResult
from .pages import _404, render
from .writes import _bad, _errors, _flash, _form, _plain

router = APIRouter()


@router.get("/companies")
async def companies(request: Request):
    repo = request.app.state.repo
    opts = await cq.company_options(repo)
    spec = cq.bound_spec(opts)
    f = cq.company_filters(request.query_params, spec)
    st = f["state"]
    board = f["layout"] == "board"
    data = await (cq.companies_board(repo, f) if board else cq.companies_table(repo, f))
    facet_keys = ["priority", "tier", "industry", "ats_type", "tags"] + ([] if board else ["target_status"])
    counts = await flt.facets(repo, spec, st, facet_keys, (cq.VIEWS[f["view"]][1], []))
    return await render(
        request, "companies.html", "companies", f=f, data=data, state=st, spec=spec, counts=counts, opts=opts,
        views=cq.VIEWS, layout=f["layout"], status_label=cq.STATUS_LABEL, chips=flt.chips(st, spec, "/companies", request.query_params),
        described=flt.describe(st), page_query=flt.canonical_query(st, spec, request.query_params),
        add_fields=[(x.key, x.label) for x in spec.fields if not (board and x.key == "target_status")],
        priority_name=cq.PRIORITY_NAME)


@router.get("/companies/{cid}")
async def company(request: Request, cid: int):
    d = await cq.company_page(request.app.state.repo, cid)
    if not d:
        _404("company")
    return await render(request, "company.html", "companies", d=d, priority_name=cq.PRIORITY_NAME, status_label=cq.STATUS_LABEL,
                        **cq.edit_options())


async def _edit_fragment(request: Request, cid: int, form: dict, errs: dict, status: int = 422):
    row = await request.app.state.repo.career_one("SELECT * FROM companies WHERE id=?", [cid])
    if not row:
        return _flash(request, WriteResult(ok=False, message="Company not found"), 404)
    orig = {k[2:]: v for k, v in form.items() if k.startswith("o_")}
    html = request.app.state.templates.get_template("partials/company_edit.html").render(
        c=row, v=_plain(form), errs=errs, orig=orig, request=request, **cq.edit_options())
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


@router.get("/companies/{cid}/edit")
async def company_edit_form(request: Request, cid: int):
    """Edit drawer body, rendered fresh on every open (current values + fresh o_* originals)."""
    row = await request.app.state.repo.career_one("SELECT * FROM companies WHERE id=?", [cid])
    if not row:
        _404("company")
    resp = request.app.state.templates.get_template("partials/company_edit.html").render(
        c=row, v={}, errs={}, orig=None, request=request, **cq.edit_options())
    return HTMLResponse(resp, headers={"Cache-Control": "no-store"})


@router.post("/companies/{cid}/edit")
async def company_edit(request: Request, cid: int):
    """Drawer (`ui=drawer`) and the status / priority popovers (only the posted fields change)."""
    form = await _form(request)
    drawer = form.get("ui") == "drawer"
    row = await request.app.state.repo.career_one("SELECT id, name FROM companies WHERE id=?", [cid])
    if not row:
        return _flash(request, WriteResult(ok=False, message="Company not found"), 404)
    try:
        f = CompanyEditForm.model_validate(form)
    except ValidationError as e:
        return await _edit_fragment(request, cid, form, _errors(e)) if drawer else _bad(request, e)
    result = await request.app.state.db.company_update(cid, row["name"], f)
    if not result.ok and result.message == "No changes to save":
        result = WriteResult(ok=True, message="No changes to save")
    elif not result.ok and drawer:
        return await _edit_fragment(request, cid, form, {"_form": result.message})
    resp = _flash(request, result)
    if drawer:
        resp.headers["HX-Reswap"] = "none"
    return resp
