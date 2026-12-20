"""Company queries (wave 8, W4): filter spec, list / board, batched coverage + best warm path, detail view model.

Performance contract: a list or board page runs a BOUNDED number of queries regardless of row count:
  1 page query (rows + count/touch/deadline columns as correlated subqueries, indexed)  [+ 1 COUNT for the table]
  1 people query (everyone at the page's companies, via CONTACT_AT_COMPANY_SQL)
  1 jobs query (every job of the page's companies)
  2 strength queries (relationship.strengths) + 1 links query + 2 strength queries for intermediaries
Best warm path per company is computed in Python from those batches with the same scoring rules as
`paths.warm_paths_to_company` (direct = strength, two-hop = min(strength(via), edge weight)); nothing is called per row.
"""
from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Mapping

from . import filters as flt
from . import queries as q
from .db import Repo
from .paths import EDGE_WEIGHT, _links_of, _side, is_warm, warm_paths_to_company
from .queries import CONTACT_AT_COMPANY_SQL as AT
from .relationship import cadence_status, strengths

PAGE_SIZE = 25
BOARD_CAP = 300
CLOSED = ("closed", "skipped", "rejected")
_CLOSED_SQL = "('closed','skipped','rejected')"
PRIORITIES = (("1", "High"), ("2", "Medium"), ("3", "Low"))
PRIORITY_NAME = {1: "High", 2: "Medium", 3: "Low", "1": "High", "2": "Medium", "3": "Low"}
STATUS_ORDER = ["researching", "targeting", "applying", "interviewing", "paused", "not_a_fit"]
BOARD_COLS = [None, *STATUS_ORDER]
STATUS_LABEL = {None: "Untriaged", **{s: s.replace("_", " ").capitalize() for s in STATUS_ORDER}}
# People coverage groups for the detail page (stage -> group)
STAGE_GROUPS = [("Outreach", ("identified", "contacted")), ("Engaged", ("replied", "call_booked", "call_done")),
                ("Referral", ("referral_asked", "referred")), ("Dormant", ("dormant",))]
STATUS_RANK = {"offer": 0, "interviewing": 1, "applied": 2, "ready_to_submit": 3, "awaiting_approval": 3, "package_ready": 4,
               "shortlisted": 5}
TIER_COVERAGE_TARGET = 3  # our own design (research.md section 6): 3 people at a tier-1 company

OPEN_JOBS_SQL = f"(SELECT COUNT(*) FROM jobs j WHERE j.company_id=co.id AND j.status NOT IN {_CLOSED_SQL})"
PEOPLE_COLS = "c.id, c.name, c.title, c.warmth, c.stage, c.last_touch_at"
CONTACTS_SQL = q.at_company_count()  # index-friendly forms of "contacts at co" (see queries.at_company_parts)
WARM_SQL = "(" + q.at_company_count(" AND c.warmth IN ('warm','hot')") + " > 0)"
TOUCH_SQL = q.at_company_max("c.last_touch_at")
DEADLINE_SQL = ("(SELECT MIN(j.deadline) FROM jobs j WHERE j.company_id=co.id AND j.deadline IS NOT NULL AND j.deadline!='' "
                f"AND j.status NOT IN {_CLOSED_SQL})")
STATUS_RANK_SQL = ("CASE co.target_status WHEN 'interviewing' THEN 0 WHEN 'applying' THEN 1 WHEN 'targeting' THEN 2 "
                   "WHEN 'researching' THEN 3 WHEN 'paused' THEN 4 WHEN 'not_a_fit' THEN 5 ELSE 6 END")

SORTS = {"name": "co.name COLLATE NOCASE", "priority": "co.priority", "status": STATUS_RANK_SQL, "open_jobs": "open_jobs",
         "contacts": "ncontacts", "deadline": "deadline", "last_touch": "last_touch"}
AGG_SORTS = ("open_jobs", "contacts", "deadline", "last_touch")   # ORDER BY an aggregate column: must be computed for all rows
FIRST_DESC = ("open_jobs", "contacts", "last_touch")

COLS = ("co.id, co.name, co.domain, co.tier, co.priority, co.target_status, co.industry, co.location, co.tags, "
        "co.why_interested, co.careers_url, co.ats_type, "
        f"{OPEN_JOBS_SQL} AS open_jobs, {CONTACTS_SQL} AS ncontacts, {TOUCH_SQL} AS last_touch, {DEADLINE_SQL} AS deadline")

VIEWS = {
    "all": ("All", "1=1"),
    "targets": ("Targets", "co.target_status IS NOT NULL AND co.target_status NOT IN ('paused','not_a_fit')"),
    "nowarm": ("No warm contact", f"co.target_status IN ('targeting','applying') AND NOT {WARM_SQL}"),
    "zero": ("Open jobs, zero contacts", f"{OPEN_JOBS_SQL} > 0 AND {CONTACTS_SQL} = 0"),
    "untriaged": ("Untriaged", "co.target_status IS NULL"),
}


def _view_where(params: Mapping) -> tuple[str, list]:
    """Built-in view clause (`?view=`). The key picks one of the constants above; nothing from the URL becomes SQL."""
    view = (flt._params(params).get("view") or ["all"])[0]
    return VIEWS.get(view, VIEWS["all"])[1], []


def _build_spec() -> flt.Spec:
    f = flt.Field
    fields = (
        f("target_status", "Target status", "co.target_status", "enum", flt.norm_options(flt.TARGET_STATUSES), strict=True,
          aliases=("status",)),
        f("priority", "Priority", "co.priority", "enum", flt.norm_options(PRIORITIES), strict=True, coerce="int"),
        f("tier", "Tier", "co.tier", "enum"),
        f("industry", "Industry", "co.industry", "enum"),
        f("location", "Location", "co.location", "text"),
        f("tags", "Tags", "co.tags", "tags", aliases=("tag",)),
        f("ats_type", "ATS", "co.ats_type", "enum"),
        f("open_jobs", "Open jobs", OPEN_JOBS_SQL, "number", aliases=("jobs",)),
        f("contacts", "Contacts", CONTACTS_SQL, "number", aliases=("people",)),
        f("warm", "Has warm contact", WARM_SQL, "bool"),
        f("last_touch", "Last touch", TOUCH_SQL, "date", aliases=("touched",)),
        f("deadline", "Nearest deadline", DEADLINE_SQL, "date", date_only=True, future=True, incl=True, aliases=("due",)),
        f("name", "Name", "co.name", "text"),
        f("domain", "Domain", "co.domain", "text"),
        f("why", "Why interested", "co.why_interested", "text"),
    )
    return flt.Spec("companies", "/companies", fields, text=("co.name", "co.domain", "co.industry"), from_sql="companies co",
                    id_sql="co.id", persist=("view", "sort", "dir", "layout"), base_where=_view_where)


COMPANY_SPEC = flt.register_page(_build_spec())  # replaces filters.py's draft in the registry (saved views + bulk all-matching)


async def company_options(repo: Repo) -> dict:
    async def run():
        tiers, inds, ats = await asyncio.gather(
            repo.career("SELECT DISTINCT tier v FROM companies WHERE tier IS NOT NULL AND tier!='' ORDER BY tier"),
            repo.career("SELECT DISTINCT industry v FROM companies WHERE industry IS NOT NULL AND industry!='' ORDER BY industry"),
            repo.career("SELECT DISTINCT ats_type v FROM companies WHERE ats_type IS NOT NULL AND ats_type!='' ORDER BY ats_type"))
        return {"tiers": [r["v"] for r in tiers], "industries": [r["v"] for r in inds], "ats": [r["v"] for r in ats]}
    return await repo.cached("company-options", run)


def bound_spec(opts: dict) -> flt.Spec:
    return COMPANY_SPEC.bind(tier=opts["tiers"], industry=opts["industries"], ats_type=opts["ats"])


def company_filters(p, spec: flt.Spec) -> dict:
    f = {k: (p.get(k) or "").strip() for k in ("sort", "dir", "view", "layout")}
    f["page"] = max(1, q._int(p.get("page")) or 1)
    f["layout"] = "board" if f["layout"] == "board" else "table"
    if f["view"] not in VIEWS:
        f["view"] = "all"
    if f["sort"] not in SORTS:
        f["sort"] = "priority"
    f["dir"] = "desc" if f["dir"] == "desc" else "asc"
    f["state"], f["spec"] = flt.parse(p, spec), spec
    return f


# ----------------------------------------------------------------------------- batched enrichment

def _mk_paths(people: list[dict], links: list[dict], st: dict[int, int]) -> list[dict]:
    """All warm-or-direct paths into ONE company, best first (same scoring as paths.warm_paths_to_company)."""
    target_ids = {p["id"] for p in people}
    by_id = {p["id"]: p for p in people}
    out = []
    for p in people:
        out.append({"type": "direct", "target": p, "via": None, "score": st.get(p["id"], 10),
                    "warm": is_warm(p["warmth"], st.get(p["id"], 10))})
    best: dict[tuple[int, int], dict] = {}
    for r in links:
        for t in (r["a_id"], r["b_id"]):
            if t not in target_ids:
                continue
            row, phrase = _side(r, t)
            iid = row["id"]
            if iid in target_ids or not is_warm(row["warmth"], st.get(iid, 10)):
                continue
            score = min(st.get(iid, 10), EDGE_WEIGHT[r["kind"]])
            if (iid, t) not in best or score > best[(iid, t)]["score"]:
                best[(iid, t)] = {"type": "two_hop", "target": by_id[t], "score": score, "warm": True, "phrase": phrase,
                                  "via": {"id": iid, "name": row["name"], "company": row["company"], "warmth": row["warmth"]}}
    out += best.values()
    out.sort(key=lambda p: (-p["score"], p["type"] != "direct", p["target"]["name"].lower()))
    return out


def _path_label(p: dict | None) -> dict | None:
    if not p or not p["warm"]:
        return None
    t = p["target"]
    return {"type": p["type"], "name": t["name"], "target_id": t["id"], "score": p["score"],
            "via": p["via"]["name"] if p["via"] else None, "via_id": p["via"]["id"] if p["via"] else None}


async def enrich(repo: Repo, rows: list[dict]) -> list[dict]:
    """Attach coverage (hot/warm/cold), best warm path, best application status, nearest deadline: bounded queries."""
    ids = [r["id"] for r in rows]
    for r in rows:
        r.update(hot=0, warm_n=0, cold=0, path=None, best_status=None, dl=None)
    if not ids:
        return rows
    m = q.qs(len(ids))
    people, jobs = await asyncio.gather(
        repo.career(f"SELECT co.id AS co_id, {PEOPLE_COLS} FROM companies co JOIN contacts c ON c.company_id = co.id "
                    f"WHERE co.id IN ({m}) UNION ALL "
                    f"SELECT co.id AS co_id, {PEOPLE_COLS} FROM companies co JOIN contacts c ON c.company_id IS NOT co.id "
                    f"AND {q.CONTACT_DOMAIN_MATCH_SQL} WHERE co.id IN ({m}) AND {q.CO_HAS_DOMAIN}", [*ids, *ids]),
        repo.career(f"SELECT company_id, status, deadline FROM jobs WHERE company_id IN ({m})", ids))
    pids = sorted({p["id"] for p in people})
    links = await _links_of(repo, pids) if pids else []
    inter = {(r["a_id"] if r["b_id"] in pids else r["b_id"]) for r in links}
    st = await strengths(repo, [*pids, *inter]) if pids else {}
    by_co: dict[int, list[dict]] = {}
    for p in people:
        by_co.setdefault(p["co_id"], []).append(p)
    jobs_by: dict[int, list[dict]] = {}
    for j in jobs:
        jobs_by.setdefault(j["company_id"], []).append(j)
    today_ = q.utcnow().date()
    for r in rows:
        ps = by_co.get(r["id"], [])
        for p in ps:
            k = {"hot": "hot", "warm": "warm_n"}.get(p["warmth"], "cold")
            r[k] += 1
        if ps:
            pset = {p["id"] for p in ps}
            own = [x for x in links if x["a_id"] in pset or x["b_id"] in pset]
            r["path"] = _path_label((_mk_paths(ps, own, st) or [None])[0])
        open_jobs = [j for j in jobs_by.get(r["id"], []) if j["status"] not in CLOSED]
        if open_jobs:
            r["best_status"] = min(open_jobs, key=lambda j: STATUS_RANK.get(j["status"], 6))["status"]
        if r.get("deadline"):
            try:
                days = (dt.date.fromisoformat(r["deadline"][:10]) - today_).days
            except ValueError:
                days = None
            r["dl"] = q.deadline_view(r["deadline"], days)
    return rows


# ----------------------------------------------------------------------------- list + board

def _where(f: dict, exclude: tuple[str, ...] = ()) -> tuple[str, list]:
    bw, bp = _view_where({"view": f["view"]})
    w, p = flt.to_sql(f["state"], f["spec"], exclude=exclude)
    return f"{bw} AND {w}", [*bp, *p]


def _page_sql(where: str, order_by: str, limit: str, cheap_order: bool) -> str:
    """Page query. With a cheap ORDER BY (plain columns) SQLite would still compute the aggregate columns (contacts, touch, deadline)
    for EVERY company before sorting; pick the page's ids first, then compute the columns for those rows only."""
    if not cheap_order:
        return f"SELECT {COLS} FROM companies co WHERE {where} ORDER BY {order_by} {limit}"
    return (f"SELECT {COLS} FROM companies co WHERE co.id IN (SELECT co.id FROM companies co WHERE {where} ORDER BY {order_by} {limit}) "
            f"ORDER BY {order_by}")


async def companies_table(repo: Repo, f: dict) -> dict:
    where, params = _where(f)
    order = SORTS[f["sort"]]
    direction = "DESC" if f["dir"] == "desc" else "ASC"
    secondary = "" if f["sort"] == "name" else ", co.name COLLATE NOCASE"
    total, rows = await asyncio.gather(
        repo.career_scalar(f"SELECT COUNT(*) FROM companies co WHERE {where}", params),
        repo.career(_page_sql(where, f"{order} IS NULL, {order} {direction}{secondary}", f"LIMIT {PAGE_SIZE} OFFSET {(f['page'] - 1) * PAGE_SIZE}",
                              f["sort"] not in AGG_SORTS), params))
    return {"rows": await enrich(repo, rows), "total": total, "pages": max(1, -(-total // PAGE_SIZE))}


async def companies_board(repo: Repo, f: dict) -> dict:
    """{cols: {status|None: [rows]}, total}. The target-status filter is not applied (the columns ARE the statuses)."""
    where, params = _where(f, exclude=("target_status",))
    rows = await repo.career(_page_sql(where, "co.priority IS NULL, co.priority, co.name COLLATE NOCASE", f"LIMIT {BOARD_CAP}", True), params)
    await enrich(repo, rows)
    cols: dict = {s: [] for s in BOARD_COLS}
    for r in rows:
        cols.setdefault(r["target_status"], []).append(r)
    return {"cols": cols, "total": len(rows), "capped": len(rows) >= BOARD_CAP}


# ----------------------------------------------------------------------------- detail

def _ask_next(paths: list[dict], people: list[dict], co_name: str) -> dict:
    """The one line that answers 'who do I ask': best warm path, else warm up the strongest contact, else find people."""
    for p in paths:
        if not p["warm"]:
            continue
        t = p["target"]
        if p["type"] == "direct":
            return {"kind": "direct", "text": f"Ask {t['name']}", "sub": f"{t['title'] or 'works there'} · strength {p['score']}",
                    "contact_id": t["id"]}
        return {"kind": "two_hop", "text": f"Ask {p['via']['name']} for an intro to {t['name']}",
                "sub": f"{t['name']} {p['phrase']} {p['via']['name']} · score {p['score']}", "contact_id": p["via"]["id"]}
    if people:
        best = max(people, key=lambda x: x["strength"])
        return {"kind": "warm_up", "text": f"Warm up {best['name']}", "sub": f"no warm path yet · strength {best['strength']}",
                "contact_id": best["id"]}
    return {"kind": "none", "text": f"No contacts at {co_name} yet", "sub": "Ask the network lane to find alumni or recruiters", "contact_id": None}


def _activity(inter: list[dict], evs: list[dict], jobs: dict[int, str]) -> list[dict]:
    items = []
    for i in inter:
        items.append({"at": q.iso(i["at"]) or i["at"], "kind": "interaction", "direction": i["direction"], "channel": i["channel"],
                      "title": i["contact_name"], "url": f"/contacts/{i['contact_id']}", "body": i["summary"], "actor": None})
    for e in evs:
        what = "Company" if e["entity"] == "company" else jobs.get(e["entity_id"], "job #" + str(e["entity_id"]))
        items.append({"at": q.iso(e["at"]) or e["at"], "kind": "event", "direction": None, "channel": "",
                      "title": f"{what}: {q.summarize_event(e)}", "body": "", "actor": e["actor"],
                      "url": f"/jobs/{e['entity_id']}" if e["entity"] == "job" else None})
    items.sort(key=lambda x: x["at"] or "", reverse=True)
    return items[:30]


async def company_page(repo: Repo, cid: int) -> dict | None:
    co = await repo.career_one(f"SELECT co.*, {OPEN_JOBS_SQL} AS open_jobs FROM companies co WHERE co.id=?", [cid])
    if not co:
        return None
    jobs, people, drafts, inter, lc = await asyncio.gather(
        repo.career("SELECT id, title, status, fit_score, deadline, updated_at FROM jobs WHERE company_id=? "
                    "ORDER BY fit_score IS NULL, fit_score DESC, id", [cid]),
        repo.career("SELECT c.id, c.name, c.title, c.type, c.warmth, c.stage, c.last_touch_at, c.next_action, c.next_action_date, "
                    "c.keep_in_touch_days FROM companies co JOIN contacts c ON " + AT +
                    " WHERE co.id=? ORDER BY c.name COLLATE NOCASE", [cid]),
        repo.career("SELECT d.id, d.kind, d.status, d.subject, d.contact_id, c.name contact_name FROM drafts d "
                    "JOIN contacts c ON c.id=d.contact_id JOIN companies co ON co.id=? WHERE " + AT +
                    " ORDER BY d.id DESC LIMIT 20", [cid]),
        repo.career("SELECT i.at, i.channel, i.direction, i.summary, c.id contact_id, c.name contact_name FROM interactions i "
                    "JOIN contacts c ON c.id=i.contact_id JOIN companies co ON co.id=? WHERE " + AT +
                    " ORDER BY i.at DESC, i.id DESC LIMIT 30", [cid]),
        q.last_changed(repo, "company", [cid]))
    jids = [j["id"] for j in jobs]
    evs = await repo.career(
        "SELECT at, actor, action, detail, entity, entity_id FROM events WHERE action!='create' AND ((entity='company' AND entity_id=?)"
        + (f" OR (entity='job' AND entity_id IN ({q.qs(len(jids))}))" if jids else "") + ") ORDER BY id DESC LIMIT 30", [cid, *jids])
    paths = await warm_paths_to_company(repo, cid, limit=6)
    st = await strengths(repo, [p["id"] for p in people])
    for p in people:
        p["strength"] = st.get(p["id"], 10)
        p["cad"] = cadence_status(p)
    people.sort(key=lambda p: ({"hot": 0, "warm": 1}.get(p["warmth"], 2), -p["strength"], p["name"].lower()))
    today_ = q.utcnow().date()
    for j in jobs:
        j["sp"] = q.job_stepper(j["status"])
        days = None
        if j["deadline"]:
            try:
                days = (dt.date.fromisoformat(j["deadline"][:10]) - today_).days
            except ValueError:
                pass
        j["dl"] = q.deadline_view(j["deadline"], days)
        j["open"] = j["status"] not in CLOSED
    open_jobs = [j for j in jobs if j["open"]]
    open_jobs.sort(key=lambda j: (j["deadline"] is None, j["deadline"] or "", -(j["fit_score"] or 0)))
    groups = [{"label": lbl, "n": sum(1 for p in people if p["stage"] in stages),
               "people": [p for p in people if p["stage"] in stages]} for lbl, stages in STAGE_GROUPS]
    warmth = {w: sum(1 for p in people if p["warmth"] == w) for w in ("hot", "warm", "cold")}
    warm_n = warmth["hot"] + warmth["warm"]
    target = TIER_COVERAGE_TARGET if str(co["tier"] or "") == "1" else None
    due = [p for p in people if p["next_action_date"] and p["next_action_date"][:10] <= q.today() and p["stage"] != "dormant"]
    nxt = None
    if open_jobs and open_jobs[0]["deadline"]:
        nxt = {"kind": "deadline", "job": open_jobs[0]}
    return {"co": co, "jobs": jobs, "open_jobs": open_jobs, "people": people, "drafts": drafts, "paths": paths,
            "ask": _ask_next(paths, people, co["name"]), "groups": groups, "warmth": warmth, "warm_n": warm_n,
            "coverage_target": target, "due": due, "next": nxt, "changed": lc.get(cid),
            "best_status": min(open_jobs, key=lambda j: STATUS_RANK.get(j["status"], 6))["status"] if open_jobs else None,
            "activity": _activity(inter, evs, {j["id"]: j["title"] for j in jobs}),
            "tags": [t for t in (co["tags"] or "").split(",") if t]}


def edit_options() -> dict:
    return {"statuses": [("", "Untriaged")] + [(s, STATUS_LABEL[s]) for s in STATUS_ORDER],
            "priorities": [("", "No priority"), *PRIORITIES],
            "ats": [("", "Unknown"), "greenhouse", "lever", "ashby", "workday", "other"]}
