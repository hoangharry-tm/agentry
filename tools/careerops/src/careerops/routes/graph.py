"""Read-only connection-graph endpoints (JSON + an SVG fragment for htmx). Auth is the app-wide middleware."""
from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from markupsafe import escape

from .. import graph as g
from .. import viz

router = APIRouter()

STAGES = {"identified", "contacted", "replied", "call_booked", "call_done", "referral_asked", "referred", "dormant"}
WARMTHS = {"cold", "warm", "hot"}
SINCE_RE = re.compile(r"^([0-9]{1,4})d?$")
NO_STORE = {"Cache-Control": "no-store"}


def _bad(msg: str):
    raise HTTPException(422, msg)


def _params(focus: str | None, hops: str | None, types: str | None, since: str | None, limit: str | None,
            stage: str | None = None, warmth: str | None = None) -> dict:
    fid = g.parse_focus(focus)
    if fid is None:
        _bad("focus must be 'me' or contact:<id> / job:<id> / company:<id>")
    for name, raw in (("hops", hops), ("limit", limit)):
        if raw not in (None, "") and not re.fullmatch(r"-?[0-9]{1,6}", raw):
            _bad(f"{name} must be an integer")
    tset: set[str] | None = None
    if types:
        tset = {t.strip() for t in types.split(",") if t.strip()}
        if not tset or not tset <= set(g.TYPES):
            _bad("types must be a comma-separated subset of company,job,contact")
    days = None
    if since:
        m = SINCE_RE.match(since)
        if not m:
            _bad("since must look like 90 or 90d")
        days = max(1, min(3650, int(m.group(1))))
    if stage and stage not in STAGES:
        _bad("unknown stage")
    if warmth and warmth not in WARMTHS:
        _bad("unknown warmth")
    return {"focus": fid, "hops": g.clamp(hops, 1, g.MAX_HOPS, 1), "types": tset, "since_days": days,
            "limit": g.clamp(limit, 1, g.MAX_LIMIT, g.DEFAULT_LIMIT), "stage": stage or None, "warmth": warmth or None}


async def _ego(request: Request, p: dict) -> dict:
    repo = request.app.state.repo
    if not repo.career_ok():
        raise HTTPException(503, "career.db not available")
    data = g.ego(await g.load(repo), p["focus"], p["hops"], types=p["types"], stage=p["stage"], warmth=p["warmth"],
                 since_days=p["since_days"], limit=p["limit"])
    if data is None:
        raise HTTPException(404, "node not found")
    return data


@router.get("/api/graph")
async def api_graph(request: Request, focus: str | None = None, hops: str | None = None, types: str | None = None,
                    since: str | None = None, limit: str | None = None, stage: str | None = None,
                    warmth: str | None = None):
    p = _params(focus, hops, types, since, limit, stage, warmth)
    return JSONResponse(await _ego(request, p), headers=NO_STORE)


@router.get("/api/graph/path")
async def api_graph_path(request: Request, to: str | None = None, max: str | None = None):
    target = g.parse_focus(to)
    if not to or target in (None, "me"):
        _bad("to must be contact:<id>, job:<id> or company:<id>")
    if max not in (None, "") and not re.fullmatch(r"[0-9]{1,3}", max):
        _bad("max must be an integer")
    repo = request.app.state.repo
    if not repo.career_ok():
        raise HTTPException(503, "career.db not available")
    paths = g.warm_path(await g.load(repo), target, max_depth=g.clamp(max, 1, g.PATH_MAX_DEPTH, g.PATH_MAX_DEPTH))
    if paths is None:
        raise HTTPException(404, "node not found")
    return JSONResponse({"to": target, "paths": paths}, headers=NO_STORE)


@router.get("/graph/ego")
async def graph_ego(request: Request, focus: str | None = None, hops: str | None = None, types: str | None = None,
                    since: str | None = None, limit: str | None = None, stage: str | None = None,
                    warmth: str | None = None, w: str | None = None, h: str | None = None):
    """HTML fragment (no layout) for hx-get: the ego SVG, its hidden list, and an "Open in graph" link."""
    p = _params(focus, hops, types, since, limit, stage, warmth)
    data = await _ego(request, p)
    width, height = g.clamp(w, 240, 1200, 640), g.clamp(h, 200, 900, 420)
    svg = viz.ego_svg(data, width, height)
    note = '<p class="graph-note">Showing the strongest connections only.</p>' if data["truncated"] else ""
    link = f'/graph?focus={quote(p["focus"], safe=":")}&hops={p["hops"]}'
    html = (f'<div class="graph-ego-panel">{svg}{note}<p class="graph-open">'
            f'<a href="{escape(link)}">Open in graph</a></p></div>')
    return HTMLResponse(html, headers=NO_STORE)


# ---------------------------------------------------------------------------------------------- the /graph page

SINCE_OPTIONS = [("30", "Last 30 days"), ("90", "Last 90 days"), ("180", "Last 6 months"), ("365", "Last year")]


def _list_rows(data: dict) -> list[dict]:
    """Server-rendered fallback table: one row per node with how it connects to its neighbours."""
    byid = {n["id"]: n for n in data["nodes"]}
    out = []
    for n in sorted(data["nodes"], key=lambda n: (n["hop"], n["type"], str(n["label"]).lower())):
        via = [f'{e["label"]} {byid[e["target" if e["source"] == n["id"] else "source"]]["label"]}'
               for e in data["edges"] if n["id"] in (e["source"], e["target"])
               and e["source"] in byid and e["target"] in byid]
        out.append({**n, "via": via})
    return out


@router.get("/graph")
async def graph_page(request: Request, focus: str | None = None, hops: str | None = None, since: str | None = None,
                     limit: str | None = None, stage: str | None = None, warmth: str | None = None):
    from .pages import render  # late import: pages imports nothing from here

    types = ",".join(request.query_params.getlist("types")) or None
    p = _params(focus, hops if hops not in (None, "") else "2", types, since, limit, stage, warmth)
    repo = request.app.state.repo
    data = {"focus": p["focus"], "hops": p["hops"], "truncated": False, "nodes": [], "edges": []}
    if repo.career_ok():
        data = await _ego(request, p)
    return await render(
        request, "graph.html", "graph", data=data, rows=_list_rows(data), p=p,
        f={"focus": p["focus"], "hops": str(p["hops"]), "since": since or "", "stage": stage or "", "warmth": warmth or "",
           "types": sorted(p["types"] or set(g.TYPES))},
        stages=sorted(STAGES, key=lambda s: ["identified", "contacted", "replied", "call_booked", "call_done",
                                             "referral_asked", "referred", "dormant"].index(s)),
        warmths=["cold", "warm", "hot"], since_options=SINCE_OPTIONS, type_options=list(g.TYPES))
