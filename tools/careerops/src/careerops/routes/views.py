"""Saved views (wave 8, W2): `POST /views` and `POST /views/<id>/delete`.

A view is (page, name, query). The posted query is never stored as typed: it is parsed with the page's filter Spec and
re-serialised (`filters.canonical_query`), so only whitelisted keys, valid operators and clipped values survive.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from .. import filters as flt
from ..actions import WriteResult
from .writes import _flash as _write_flash

router = APIRouter()
NAME_MAX = 40


def _flash(request: Request, result: WriteResult, status: int):
    """Error toast only: HX-Reswap none keeps #view-bar as it is (the flash becomes a toast in requests.js)."""
    resp = _write_flash(request, result, status)
    resp.headers["HX-Reswap"] = "none"
    return resp


def register_globals(env, store) -> None:
    """Jinja globals used by the filter / bulk macros and pages."""
    from . import bulk
    env.globals.update(
        norm_options=flt.norm_options, op_choices=flt.op_choices, bulk_actions=bulk.bulk_actions,
        saved_views=lambda page, params=None: view_items(store, page, params),
        current_query=current_canonical)


def view_items(store, page: str, params=None) -> list[dict]:
    """Saved views of a page as `{id, name, href, query, active}` (active = the current canonical query equals the view's)."""
    spec = flt.PAGES.get(page)
    if spec is None:
        return []
    cur = current_canonical(page, params) if params is not None else None
    return [{**v, "href": spec.base + ("?" + v["query"] if v["query"] else ""), "active": cur is not None and v["query"] == cur}
            for v in store.views(page)]


def current_canonical(page: str, params) -> str:
    spec = flt.PAGES.get(page)
    if spec is None:
        return ""
    return flt.canonical_query(flt.parse(params, spec), spec, params)


def _fragment(request: Request, page: str, query: str, flash: WriteResult, status: int = 200):
    """Re-render #view-bar (saved views + chips + save button) for `page` at `query`, with the flash inside a .flashbox."""
    spec = flt.PAGES[page]
    st = flt.parse(query, spec)
    html = request.app.state.templates.get_template("partials/view_bar.html").render(
        request=request, csrf=request.state.csrf_token, page=page, base=spec.base, state=st, spec=spec,
        chips=flt.chips(st, spec, spec.base, query), params=flt._params(query),
        query=flt.canonical_query(st, spec, query), flash=flash, saved=view_items(request.app.state.state, page, query),
        add_fields=[(f.key, f.label) for f in spec.fields])
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


@router.post("/views")
async def add_view(request: Request):
    form = await request.form()
    page, raw_query = str(form.get("page", "")), str(form.get("query", ""))[:4000]
    name = " ".join(str(form.get("name", "")).split())[:NAME_MAX]
    spec = flt.PAGES.get(page)
    if spec is None:
        return _flash(request, WriteResult(ok=False, message="Unknown page"), 422)
    if not name:
        return _flash(request, WriteResult(ok=False, message="Give the view a name"), 422)
    canonical = flt.canonical_query(flt.parse(raw_query, spec), spec, raw_query)
    store = request.app.state.state
    if store.add_view(page, name, canonical) is None:
        return _flash(request, WriteResult(ok=False, message="Could not save the view (limit reached or state storage unavailable)"), 422)
    return _fragment(request, page, canonical, WriteResult(ok=True, message=f"Saved view “{name}”"))


@router.post("/views/{vid}/delete")
async def delete_view(request: Request, vid: int):
    form = await request.form()
    store = request.app.state.state
    v = store.view(vid)
    if not v or v["page"] not in flt.PAGES:
        return _flash(request, WriteResult(ok=False, message="View not found"), 404)
    store.delete_view(vid)
    return _fragment(request, v["page"], str(form.get("query", ""))[:4000], WriteResult(ok=True, message=f"Deleted view “{v['name']}”"))
