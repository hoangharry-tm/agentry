"""Read-only pages."""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from .. import intel, ops
from .. import queries as q

router = APIRouter()


async def render(request: Request, name: str, nav: str, **ctx) -> HTMLResponse:
    repo = request.app.state.repo
    path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    h = request.headers
    frag = h.get("hx-request") == "true" and h.get("hx-target") == "live" and h.get("hx-boosted") != "true"
    # The nav counters live in the layout (outside {% block live %}), so a fragment refresh skips that query.
    counters = ({"due": 0, "drafts": 0, "approvals": 0, "ready": 0} if frag or not repo.career_ok()
                else await q.counters(repo))
    base = {"nav": nav, "counters": counters, "csrf": request.state.csrf_token, "cur": path,
            "params": _multi(request.query_params), "dev": request.app.state.settings.dev}
    if frag:
        return _fragment(request, name, {**base, **ctx})
    resp = request.app.state.templates.TemplateResponse(request, name, {**base, **ctx})
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Vary"] = VARY
    return resp


VARY = "HX-Request, HX-Target, HX-Boosted"


def _fragment(request: Request, name: str, ctx: dict) -> Response:
    """Live refresh: render only `{% block live %}` (no header, filters or view bar) with the same context.

    The template's top-level `{% from ... import ... with context %}` lines only run in its root render function, so
    that function is started (it runs the imports, then begins the parent layout) and dropped at its first output chunk;
    the block then renders against the same context. Weak ETag over the bytes; a matching If-None-Match gets a bodyless
    304. `no-store` (the operator, wave 9: CRM fragments never go to the browser disk cache; the 304 path only fires if a client sends If-None-Match itself) (Vary keeps it apart from
    the full page at the same URL).
    """
    t = request.app.state.templates.env.get_template(name)
    jctx = t.new_context({**ctx, "request": request})
    primer = t.root_render_func(jctx)
    next(primer, None)
    primer.close()
    html = "".join(t.blocks["live"](jctx))
    body = html.encode("utf-8")
    etag = 'W/"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    headers = {"ETag": etag, "Cache-Control": "no-store", "Vary": VARY}
    inm = request.headers.get("if-none-match", "")
    if etag in {x.strip() for x in inm.split(",")} or inm.strip() == "*":
        return Response(status_code=304, headers=headers)
    return HTMLResponse(body, headers=headers)


def _multi(qp) -> dict:
    """Query params as a dict that keeps repeated keys as lists (stage=a&stage=b); qurl / sort_ctl understand lists."""
    out: dict = {}
    for k, v in qp.multi_items():
        if k in out:
            out[k] = [*out[k], v] if isinstance(out[k], list) else [out[k], v]
        else:
            out[k] = v
    return out


def _404(what: str):
    raise HTTPException(404, f"{what} not found")


@router.get("/counters")
async def counters_fragment(request: Request):
    c = await q.counters(request.app.state.repo)
    return request.app.state.templates.TemplateResponse(request, "partials/counters.html", {"counters": c})


@router.get("/")
async def overview(request: Request):
    repo = request.app.state.repo
    intel_d, strip, cnt, overdue = await asyncio.gather(
        repo.cached("intel", lambda: intel.overview_intel(repo)), ops.lane_summary(repo), q.counters(repo),
        _overdue_followups(repo))
    return await render(request, "overview.html", "overview", i=intel_d, strip=strip,
                        att=_attention(intel_d, strip, cnt, overdue), kpi=_kpis(intel_d),
                        approvals_url=_discord_approvals())


async def _overdue_followups(repo) -> int:
    if not repo.career_ok():
        return 0
    return await repo.career_scalar(
        "SELECT COUNT(*) FROM contacts WHERE next_action_date IS NOT NULL AND next_action_date<? AND stage!='dormant'",
        [q.today()], default=0) or 0


def _attention(i: dict, strip: dict, cnt: dict, overdue: int) -> list[dict]:
    """What needs the operator now. Severity is the tone when count > 0; zero renders quiet."""
    failing = sum(1 for j in strip["cron"] if j["failing"])
    dl = i["deadlines"]
    crit = any(x["severity"] == "critical" for x in dl["items"])
    return [
        {"count": overdue, "label": "Overdue follow-ups", "severity": "critical", "href": "/contacts?view=due"},
        {"count": cnt["approvals"], "label": "Approvals waiting", "severity": "warning",
         "href": "/jobs?status=awaiting_approval&view=table"},
        {"count": cnt["ready"], "label": "Ready to submit", "severity": "warning",
         "href": "/jobs?status=ready_to_submit&view=table"},
        {"count": cnt["drafts"], "label": "Drafts to review", "severity": "info", "href": "/activity?entity=draft"},
        {"count": strip["blocked"], "label": "Blocked cards", "severity": "warning", "href": "/ops"},
        {"count": failing, "label": "Failing crons", "severity": "critical", "href": "/ops"},
        {"count": dl["count"], "label": "Deadline risks", "severity": "critical" if crit else "warning",
         "href": "/jobs?view=table&sort=deadline&dir=asc"},
    ]


def _kpis(i: dict) -> dict:
    """Series the intel module does not carry as such: weekly reply rate (replies / outreach) per week."""
    s = i["series"]
    reply = [round(100 * r / o) if o else None for o, r in zip(s["outreach"]["series"], s["replies"]["series"], strict=True)]
    stages = {x["stage"]: x for x in i["funnel"]["stages"]}
    return {"reply_series": reply, "interviews": stages.get("interviewing")}


def _discord_approvals() -> str | None:
    lane = ops.lane_by_profile("career-exec")
    for c in (lane or {}).get("channels", []):
        if c["name"] == "#approvals":
            return c["url"]
    return None


# ----------------------------------------------------------------------------- contacts

q.contact_spec()  # registers the contacts filter spec (saved views and bulk resolve pages through filters.PAGES)


@router.get("/contacts")
async def contacts(request: Request):
    from .. import filters as flt
    repo = request.app.state.repo
    opts = await q.contacts_filter_options(repo)
    spec = q.contact_spec(opts)
    f = q.contact_filters(request.query_params, spec)
    st, board = f["state"], f["layout"] == "board"
    if board:  # columns are stages: a stage filter would be silently ignored, so drop its chip/subtitle too
        st = st.without("stage")
    data = None if board else await q.contacts_list(repo, f)
    boardrows = await q.contacts_board(repo, f) if board else None
    facet_keys = ["warmth", "type", "company", "company.target_status", "company.tier", "cadence", "tags"] + ([] if board else ["stage"])
    counts = await flt.facets(repo, spec, st, facet_keys, q._contact_base({"view": f["view"]}))
    return await render(
        request, "contacts.html", "contacts", f=f, layout=f["layout"], data=data, board=boardrows, opts=opts, views=q.CONTACT_VIEWS,
        state=st, spec=spec, counts=counts, chips=flt.chips(st, spec, "/contacts", request.query_params),
        described=flt.describe(st), page_query=flt.canonical_query(st, spec, request.query_params),
        add_fields=[(x.key, x.label) for x in spec.fields if not (board and x.key == "stage")])


def _csv_cell(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s  # neutralize spreadsheet formulas


@router.get("/contacts.csv")
async def contacts_csv(request: Request):
    spec = q.contact_spec(await q.contacts_filter_options(request.app.state.repo))
    f = q.contact_filters(request.query_params, spec)
    data = await q.contacts_list(request.app.state.repo, f, paged=False)
    out = io.StringIO()
    w = csv.writer(out)
    cols = ["id", "name", "title", "company", "type", "school", "email", "stage", "warmth", "strength", "last_touch_at",
            "keep_in_touch", "next_action", "next_action_date", "tags"]
    w.writerow(cols)
    for r in data["rows"]:
        w.writerow([_csv_cell(r["cadence"]["text"] if c == "keep_in_touch" else r.get(c)) for c in cols])
    return Response(out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="contacts.csv"'})


async def contact_page_ctx(request: Request, d: dict) -> dict:
    """Template context shared by the contact page and the connections panel re-render."""
    repo = request.app.state.repo
    cid = d["c"]["id"]
    opts = await q.contact_link_options(repo, cid)
    return {"d": d, "c": d["c"], "links": d["links"], "stages": q.STAGES, "warmths": q.WARMTH, "channels": q.CHANNELS,
            "stage_options": [("", "No change")] + [(s, s.replace("_", " ")) for s in q.STAGES],
            "job_options": d["job_options"],
            "link_options": [("", "Choose a contact…")] + [(o["id"], o["name"] + (f" · {o['company']}" if o["company"] else ""))
                                                           for o in opts],
            "link_kinds": q.LINK_KINDS, "ego_html": await contact_ego_html(request, cid),
            "default_next": q.default_next_date(), **{k: d[k] for k in _RELATIONSHIP_KEYS}}


_RELATIONSHIP_KEYS = ("strength", "bucket", "monthly", "cadence", "cadence_days", "cadence_own", "warm_paths", "suggested",
                      "duplicates", "prep")


async def contact_ego_html(request: Request, cid: int) -> str:
    """Inline the ego-graph fragment (routes/graph.py) so live morphs never reset it to a loading stub."""
    from . import graph as graph_routes
    try:
        resp = await graph_routes.graph_ego(request, focus=f"contact:{cid}", hops="1", w="296", h="300")  # card is 302-324 wide at every viewport: scale >= 1 keeps the 12px labels >= 12px
        return resp.body.decode()
    except HTTPException:
        return f'<div class="graph-ego-host" hx-get="/graph/ego?focus=contact:{cid}&hops=1" hx-trigger="load" hx-swap="innerHTML">Loading connections…</div>'


@router.get("/contacts/{cid}")
async def contact(request: Request, cid: int):
    d = await q.contact_detail(request.app.state.repo, cid)
    if not d:
        _404("contact")
    return await render(request, "contact.html", "contacts", **await contact_page_ctx(request, d))


@router.get("/contacts/{cid}/edit")
async def contact_edit_form(request: Request, cid: int):
    """Edit drawer body, rendered fresh on every open (current values + fresh o_* originals)."""
    row = await request.app.state.repo.career_one("SELECT * FROM contacts WHERE id=?", [cid])
    if not row:
        _404("contact")
    resp = request.app.state.templates.TemplateResponse(
        request, "partials/contact_edit.html", {"c": row, "stages": q.STAGES, "warmths": q.WARMTH})
    resp.headers["Cache-Control"] = "no-store"
    return resp


# ----------------------------------------------------------------------------- jobs

@router.get("/jobs")
async def jobs(request: Request):
    from .. import filters as flt
    repo = request.app.state.repo
    opts = await q.jobs_filter_options(repo)
    spec = q.jobs_spec(opts)
    f = q.job_filters(request.query_params, spec)
    data = await q.jobs_list(repo, f)
    st = f["state"]
    base = ("1=1", [])
    facet_keys = ["status", "remote", "season", "source", "company"] if f["view"] == "table" else ["remote", "season", "source", "company"]
    counts = await flt.facets(repo, spec, st, facet_keys, base)
    return await render(request, "jobs.html", "jobs", f=f, data=data, opts=opts, statuses=q.JOB_STATUSES, remotes=q.REMOTE,
                        state=st, spec=spec, counts=counts, chips=flt.chips(st, spec, "/jobs", request.query_params),
                        described=flt.describe(st), page_query=flt.canonical_query(st, spec, request.query_params),
                        add_fields=[(x.key, x.label) for x in spec.fields if not (f["view"] == "board" and x.key == "status")])


@router.get("/jobs/new")
async def job_add_form(request: Request):
    """Add-job drawer body (the operator pastes a job he found on LinkedIn)."""
    from ..actions import JD_MAX
    resp = request.app.state.templates.TemplateResponse(
        request, "partials/job_add.html",
        {"v": {}, "errs": {}, "jd_max": JD_MAX, "companies": await q.company_names(request.app.state.repo)})
    resp.headers["Cache-Control"] = "no-store"
    return resp


@router.get("/jobs/{jid}")
async def job(request: Request, jid: int):
    from ..actions import UI_JOB_STATUSES
    d = await q.job_detail(request.app.state.repo, jid)
    if not d:
        _404("job")
    return await render(request, "job.html", "jobs", d=d, ui_statuses=UI_JOB_STATUSES,
                        approvals_url=_discord_approvals())


@router.get("/jobs/{jid}/edit")
async def job_edit_form(request: Request, jid: int):
    """Fragment for the global edit drawer (fetched fresh on every open)."""
    from ..actions import UI_JOB_STATUSES
    j = (await q.job_detail(request.app.state.repo, jid) or {}).get("j")
    if not j:
        _404("job")
    return request.app.state.templates.TemplateResponse(
        request, "partials/job_edit.html", {"j": j, "ui_statuses": UI_JOB_STATUSES, "csrf": request.state.csrf_token})


# ----------------------------------------------------------------------------- ops

def _dur(secs: float | None) -> str:
    if secs is None or secs < 0:
        return "—"
    m = int(secs // 60)
    if m < 1:
        return "<1m"
    if m < 60:
        return f"{m}m"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h}h {m:02d}m"
    return f"{h // 24}d {h % 24}h"


def _lane_view(ld: dict, li: dict) -> dict:
    """One Ops lane: data + intel + a verdict that decides whether the card opens (problems first, idle collapsed)."""
    now = q.utcnow()
    for t in ld["groups"]["running"]:
        st = q.parse_ts((t.get("run") or {}).get("started")) or q.parse_ts(t.get("started"))
        t["running_for"] = _dur((now - st).total_seconds()) if st else None
    for t in ld["groups"]["done"]:
        t["done_at"] = q.iso(t.get("completed_at"))
    stuck = {x["id"]: x for x in li.get("stuck", []) if x["kind"] == "blocked"}
    for t in ld["groups"]["blocked"]:
        x = stuck.get(t["id"])
        t["blocked_for"] = _dur(x["age_hours"] * 3600) if x and x.get("age_hours") is not None else None
    th = li["throughput"]
    failing = [j for j in ld["cron"] if j["failing"]]
    problems = ld["counts"]["blocked"] + (th.get("failed_runs_7d") or {}).get("current", 0) + len(failing)
    active = ld["counts"]["running"] + ld["counts"]["todo"] + ld["counts"]["done"]
    state = "problem" if problems else "active" if active else "idle"
    return {**ld, "intel": li, "th": th, "failing_cron": failing, "watch": [x for x in li.get("stuck", []) if x["kind"] != "blocked"], "state": state,
            "problems": problems}


@router.get("/ops")
async def ops_page(request: Request):
    repo = request.app.state.repo
    lanes = ops.lanes_config()
    datas, lane_intels, overview_i = await asyncio.gather(
        asyncio.gather(*[ops.lane_data(repo, lane) for lane in lanes]),
        asyncio.gather(*[intel.lane_intel(repo, lane["profile"]) for lane in lanes]),
        repo.cached("ops-throughput", lambda: intel.agent_throughput(repo)))
    views = [_lane_view(d, li) for d, li in zip(datas, lane_intels, strict=True)]
    await q.name_events(repo, [e for v in views for e in v["events"]])
    order = {"problem": 0, "active": 1, "idle": 2}
    views = sorted(views, key=lambda v: (order[v["state"]], -v["problems"]))  # stable: config order within a state
    failing = [{**j, "lane": v["lane"]["label"], "lane_key": v["lane"]["key"]} for v in views for j in v["failing_cron"]]
    task = None
    tid = request.query_params.get("task")
    if tid:
        task = await ops.task_detail(repo, tid[:80])
    gov = ops.governor(repo.s)
    return await render(request, "ops.html", "ops", lanes=views, task=task, governor=gov, kanban_ok=repo.kanban_ok(),
                        thr=overview_i, failing_crons=failing)


@router.get("/health")
async def health_page(request: Request):
    """Ops cockpit: one row per health signal from the snapshot file (read-only; no ~/.hermes access)."""
    return await render(request, "health.html", "ops", health=ops.health(request.app.state.settings))


@router.get("/ops/task/{tid}")
async def task_drawer(request: Request, tid: str):
    t = await ops.task_detail(request.app.state.repo, tid[:80])
    if not t:
        _404("task")
    return request.app.state.templates.TemplateResponse(request, "partials/task_drawer.html", {"task": t})


# ----------------------------------------------------------------------------- activity / search  (companies: routes/companies.py)

@router.get("/activity")
async def activity(request: Request):
    from .. import filters as flt
    repo = request.app.state.repo
    spec = flt.ACTIVITY_SPEC
    st = flt.parse(request.query_params, spec)
    data, opts = await asyncio.gather(q.activity(repo, state=st), q.activity_filter_options(repo))
    spec = spec.bind(actor=opts["actors"], entity=opts["entities"], action=opts["actions"])
    st = flt.parse(request.query_params, spec)
    counts = await flt.facets(repo, spec, st, ["source", "actor", "entity", "action"])
    return await render(request, "activity.html", "activity", data=data, opts=opts, state=st, spec=spec, counts=counts,
                        chips=flt.chips(st, spec, "/activity", request.query_params), described=flt.describe(st),
                        page_query=flt.canonical_query(st, spec, request.query_params),
                        add_fields=[(x.key, x.label) for x in spec.fields])


@router.get("/search")
async def search(request: Request):
    qtext = request.query_params.get("q", "").strip()[:100]
    res = await q.search(request.app.state.repo, qtext) if qtext else {"contacts": [], "companies": [], "jobs": []}
    return await render(request, "search.html", "", qtext=qtext, res=res)
