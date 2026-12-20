"""All page queries. SQL is parameterized; only whitelisted identifiers are interpolated."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from typing import Any

from .db import Repo

JOB_STATUSES = ["new", "shortlisted", "apply", "package_ready", "ready_to_submit", "awaiting_approval", "applied", "needs_manual",
                "interviewing", "offer", "rejected", "closed", "skipped"]
FUNNEL = ["new", "shortlisted", "package_ready", "ready_to_submit", "awaiting_approval", "applied", "interviewing", "offer"]
STAGES = ["identified", "contacted", "replied", "call_booked", "call_done", "referral_asked", "referred", "dormant"]
BOARD_STAGES = STAGES[:-1]
WARMTH = ["cold", "warm", "hot"]
CONTACT_TYPES = ["alumni", "recruiter", "hr", "hiring_manager", "engineer", "professor", "other"]
CHANNELS = ["email", "call", "linkedin", "coffee_chat", "event", "other"]
REMOTE = ["remote", "hybrid", "onsite", "unknown"]
PAGE_SIZE = 25


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def today() -> str:
    return utcnow().date().isoformat()


def qs(n: int) -> str:
    return ",".join("?" * n)


def parse_ts(v: Any) -> dt.datetime | None:
    if v is None or v == "":
        return None
    try:
        if isinstance(v, int | float):
            return dt.datetime.fromtimestamp(v, dt.UTC)
        d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=dt.UTC)
    except ValueError:
        return None


def iso(v: Any) -> str | None:
    d = parse_ts(v)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def jload(raw: Any) -> dict:
    try:
        v = json.loads(raw) if raw else {}
        return v if isinstance(v, dict) else {"value": v}
    except (TypeError, ValueError):
        return {}


_FIELD_LABELS = {"target_status": "status", "keep_in_touch_days": "keep in touch (days)", "next_action_date": "next action date",
                 "why_interested": "why interested", "ats_type": "ATS", "fit_score": "fit"}


def _field_label(k: str) -> str:
    return _FIELD_LABELS.get(k, k.replace("_", " "))


def _val(v: Any) -> str:
    return "—" if v in (None, "") else _short(str(v).replace("_", " ") if isinstance(v, str) and " " not in v else v)


def summarize_event(e: dict) -> str:
    d = jload(e.get("detail"))
    ent, act = e["entity"], e["action"]
    if act == "update":
        parts = []
        for k, v in d.items():
            if k == "bulk":
                continue
            if isinstance(v, list) and len(v) == 2:
                a, b = (x in (None, "") for x in v)
                parts.append(f"set {_field_label(k)} to {_val(v[1])}" if a else f"cleared {_field_label(k)}" if b
                             else f"{_field_label(k)} {_val(v[0])} → {_val(v[1])}")
            else:
                parts.append(_field_label(k))
        return ", ".join(parts) or "updated"
    if act == "create":
        label = d.get("name") or d.get("title") or d.get("channel") or d.get("kind") or ""
        return f"created {ent} {label}".strip()
    if act == "note":
        return f"note: {d.get('note', '')}"
    if act == "link":
        return "linked contact " + str(d.get("contact_id", ""))
    return act


def _short(v: Any, n: int = 40) -> str:
    s = "—" if v in (None, "") else str(v)
    return s if len(s) <= n else s[: n - 1] + "…"


# ----------------------------------------------------------------------------- events / last changed

async def last_changed(repo: Repo, entity: str, ids: list[int]) -> dict[int, dict]:
    if not ids:
        return {}
    rows = await repo.career(
        f"SELECT entity_id, actor, at FROM events WHERE id IN (SELECT MAX(id) FROM events WHERE entity=? "
        f"AND entity_id IN ({qs(len(ids))}) GROUP BY entity_id)", [entity, *ids])
    return {r["entity_id"]: r for r in rows}


async def counters(repo: Repo) -> dict:
    async def run():
        t = today()
        due, drafts, appr, ready = await asyncio.gather(
            repo.career_scalar("SELECT COUNT(*) FROM contacts WHERE next_action_date IS NOT NULL AND "
                               "next_action_date<=? AND stage!='dormant'", [t]),
            repo.career_scalar("SELECT COUNT(*) FROM drafts WHERE status='draft'"),
            repo.career_scalar("SELECT COUNT(*) FROM jobs WHERE status='awaiting_approval'"),
            repo.career_scalar("SELECT COUNT(*) FROM jobs WHERE status='ready_to_submit'"))
        return {"due": due, "drafts": drafts, "approvals": appr, "ready": ready}
    try:
        return await repo.cached("counters", run)
    except Exception:
        return {"due": 0, "drafts": 0, "approvals": 0, "ready": 0}


# ----------------------------------------------------------------------------- overview

async def overview(repo: Repo) -> dict:
    async def run() -> dict:
        t = today()
        yday = (utcnow() - dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        week_end = (utcnow() + dt.timedelta(days=7)).date().isoformat()
        (funnel, due, drafts, approvals, deadlines, high_fit, kpis) = await asyncio.gather(
            repo.career("SELECT status, COUNT(*) n FROM jobs GROUP BY status"),
            repo.career("SELECT c.id, c.name, c.title, c.warmth, c.stage, c.next_action, c.next_action_date, "
                        "co.name company FROM contacts c LEFT JOIN companies co ON co.id=c.company_id "
                        "WHERE c.next_action_date IS NOT NULL AND c.next_action_date<=? AND c.stage!='dormant' "
                        "ORDER BY c.next_action_date, c.id LIMIT 15", [t]),
            repo.career("SELECT d.id, d.kind, d.subject, d.contact_id, c.name contact FROM drafts d "
                        "LEFT JOIN contacts c ON c.id=d.contact_id WHERE d.status='draft' ORDER BY d.id DESC LIMIT 10"),
            repo.career("SELECT j.id, j.title, co.name company FROM jobs j JOIN companies co ON co.id=j.company_id "
                        "WHERE j.status IN ('awaiting_approval','ready_to_submit') ORDER BY j.id LIMIT 10"),
            repo.career("SELECT j.id, j.title, j.deadline, j.status, co.name company FROM jobs j "
                        "JOIN companies co ON co.id=j.company_id WHERE j.deadline IS NOT NULL AND j.deadline>=? "
                        "AND j.deadline<=? AND j.status NOT IN ('applied','interviewing','offer','rejected','closed','skipped') "
                        "ORDER BY j.deadline LIMIT 10", [t, week_end]),
            repo.career("SELECT j.id, j.title, j.fit_score, j.fit_reason, co.name company FROM jobs j "
                        "JOIN companies co ON co.id=j.company_id WHERE j.created_at>=? AND j.fit_score>=70 "
                        "ORDER BY j.fit_score DESC LIMIT 10", [yday]),
            kpi_series(repo),
        )
        counts = {r["status"]: r["n"] for r in funnel}
        return {"funnel": [(s, counts.get(s, 0)) for s in FUNNEL],
                "other_status": [(s, counts[s]) for s in JOB_STATUSES if s not in FUNNEL and counts.get(s)],
                "due": due, "drafts": drafts, "approvals": approvals, "deadlines": deadlines,
                "high_fit": high_fit, "kpis": kpis, "today": t}
    return await repo.cached("overview", run)


async def kpi_series(repo: Repo, weeks: int = 8) -> dict:
    since = (utcnow() - dt.timedelta(days=7 * weeks)).strftime("%Y-%m-%dT%H:%M:%SZ")
    inter, evs = await asyncio.gather(
        repo.career("SELECT at, direction FROM interactions WHERE at>=?", [since]),
        repo.career("SELECT at, entity, detail FROM events WHERE at>=? AND action='update' AND entity IN ('contact','job')",
                    [since]))
    now = utcnow()
    series = {k: [0] * weeks for k in ("outreach", "replies", "calls", "applications")}

    def bucket(ts: Any) -> int | None:
        d = parse_ts(ts)
        if not d:
            return None
        i = int((now - d).total_seconds() // (7 * 86400))
        return i if 0 <= i < weeks else None

    for r in inter:
        i = bucket(r["at"])
        if i is not None:
            series["outreach" if r["direction"] == "out" else "replies"][i] += 1
    for e in evs:
        i = bucket(e["at"])
        d = jload(e["detail"])
        if i is None:
            continue
        if e["entity"] == "contact" and (d.get("stage") or [None, None])[1] == "call_booked":
            series["calls"][i] += 1
        if e["entity"] == "job" and (d.get("status") or [None, None])[1] == "applied":
            series["applications"][i] += 1
    out = {}
    for k, v in series.items():
        out[k] = {"this": v[0], "last": v[1], "series": list(reversed(v))}
    o, r = series["outreach"], series["replies"]
    out["reply_rate"] = {"this": round(100 * r[0] / o[0]) if o[0] else None,
                         "last": round(100 * r[1] / o[1]) if o[1] else None,
                         "series": list(reversed([round(100 * r[i] / o[i]) if o[i] else 0 for i in range(weeks)]))}
    return out


# ----------------------------------------------------------------------------- contacts

CONTACT_TARGETING = ("targeting", "applying", "interviewing")

# --- SQL fragments (trusted constants). Cadence and strength mirror relationship.py; tests/test_contacts_w8.py checks parity.
_CAD = "COALESCE(c.keep_in_touch_days, CASE c.warmth WHEN 'hot' THEN 14 WHEN 'warm' THEN 30 ELSE 60 END)"
_LAST = "substr(c.last_touch_at,1,10)"
CADENCE_SQL = (f"CASE WHEN {_CAD}=0 THEN 'no_reminder' WHEN c.last_touch_at IS NULL OR c.stage='identified' THEN 'never_contacted' "
               f"WHEN date({_LAST}, '+'||{_CAD}||' days') < date('now') THEN 'overdue' "
               f"WHEN date({_LAST}, '+'||{_CAD}||' days') <= date('now','+3 days') THEN 'due_soon' ELSE 'on_track' END")
CADENCE_RATIO_SQL = (f"CASE WHEN {_CAD}>0 AND c.last_touch_at IS NOT NULL AND c.stage!='identified' "
                     f"THEN MAX(julianday(date('now'))-julianday({_LAST}),0)*1.0/{_CAD} END")
_AGE = "(julianday('now')-julianday(i.at))"
STRENGTH_SQL = (
    "MIN(100, MAX(10, CAST(ROUND(10 + 90*(1-exp(-COALESCE((SELECT SUM("
    "(CASE WHEN i.channel IN ('call','coffee_chat','event') THEN 10.0 WHEN i.direction='in' THEN 6.0 "
    "WHEN julianday('now') < julianday(i.at)+14 OR EXISTS (SELECT 1 FROM interactions r WHERE r.contact_id=i.contact_id "
    "AND r.direction='in' AND r.at>i.at AND julianday(r.at)<=julianday(i.at)+14) THEN 3.0 ELSE 1.0 END)"
    f"*pow(0.5, MAX({_AGE},0)/45.0)) FROM interactions i WHERE i.contact_id=c.id AND {_AGE}<=180),0)/12.0))"
    " + (CASE WHEN EXISTS (SELECT 1 FROM contact_links l WHERE l.a_id=c.id AND l.kind IN ('introduced_by','referred_by')) "
    "THEN 10 ELSE 0 END)) AS INTEGER)))")
LINKS_SQL = "(SELECT COUNT(*) FROM contact_links l WHERE l.a_id=c.id OR l.b_id=c.id)"
CADENCE_OPTIONS = [("overdue", "Overdue"), ("due_soon", "Due within 3 days"), ("on_track", "On track"),
                   ("never_contacted", "Never contacted"), ("no_reminder", "No reminder")]

CONTACT_VIEWS = {
    "all": ("All", "1=1"),
    "due": ("Due today", "c.next_action_date IS NOT NULL AND c.next_action_date<=:today AND c.stage!='dormant'"),
    "keep": ("Keep in touch", f"c.stage!='dormant' AND ({CADENCE_SQL}) IN ('overdue','due_soon')"),
    "targets": ("Warm paths to targets",
                "c.warmth IN ('warm','hot') AND c.stage!='dormant' AND co.target_status IN ('targeting','applying','interviewing')"),
    "never": ("Never contacted", "(c.last_touch_at IS NULL OR c.stage='identified') AND c.stage!='dormant'"),
    "hot": ("Hot", "c.warmth='hot' AND c.stage!='dormant'"),
    "alumni": ("Alumni", "c.type='alumni'"),
    "waiting": ("Waiting on reply", "c.stage IN ('contacted','referral_asked')"),
    "dormant": ("Dormant", "c.stage='dormant'"),
}
CONTACT_VIEW_SORT = {"due": ("next_action", "asc"), "keep": ("cadence", "desc"), "never": ("updated", "desc"),
                     "targets": ("strength", "desc")}
CONTACT_SORTS = {"name": "c.name COLLATE NOCASE", "company": "co.name COLLATE NOCASE", "stage": "c.stage",
                 "warmth": "CASE c.warmth WHEN 'hot' THEN 0 WHEN 'warm' THEN 1 ELSE 2 END",
                 "last_touch": "c.last_touch_at", "next_action": "c.next_action_date", "updated": "c.updated_at",
                 "strength": STRENGTH_SQL, "cadence": CADENCE_RATIO_SQL, "links": LINKS_SQL}
# Strength and cadence ratio are SQL expressions (not a Python post-sort): the same expression filters (spec), sorts and pages in
# SQLite, so LIMIT/OFFSET, "N matching" and bulk "all matching" stay exact without a bounded fetch. Cost is one correlated
# subquery per candidate row, only when strength is used to sort or filter; the displayed numbers come from relationship.strengths
# (batch, 2 queries) so the list and the detail page never disagree.


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _contact_base(params) -> tuple[str, list]:
    """Built-in view clause (?view=...) of the contacts page (also the bulk 'all matching' base)."""
    from . import filters as flt
    view = (flt._params(params).get("view") or ["all"])[0]
    clause = CONTACT_VIEWS.get(view, CONTACT_VIEWS["all"])[1]
    return (clause.replace(":today", "?"), [today()]) if ":today" in clause else (clause, [])


_CONTACT_SPEC = None


def contact_spec(opts: dict | None = None):
    """The contacts filter Spec (registered as filters.PAGES['contacts']); `opts` binds company / tier options."""
    global _CONTACT_SPEC
    from . import filters as flt
    if _CONTACT_SPEC is None:
        n = flt.norm_options
        fields = (
            flt.Field("stage", "Stage", "c.stage", "enum", n(STAGES), strict=True),
            flt.Field("warmth", "Warmth", "c.warmth", "enum", n(WARMTH), strict=True),
            flt.Field("type", "Type", "c.type", "enum", n(CONTACT_TYPES), strict=True),
            flt.Field("company", "Company", "c.company_id", "enum", coerce="int"),
            flt.Field("company.target_status", "Company status", "co.target_status", "relation", inner="enum",
                      options=n(flt.TARGET_STATUSES), strict=True),
            flt.Field("company.tier", "Company tier", "co.tier", "relation", inner="enum"),
            flt.Field("cadence", "Keep in touch", CADENCE_SQL, "enum", n(CADENCE_OPTIONS), strict=True),
            flt.Field("school", "School", "c.school", "text"),
            flt.Field("title", "Title", "c.title", "text"),
            flt.Field("tags", "Tags", "c.tags", "tags", aliases=("tag",)),
            flt.Field("has_email", "Has email", "(c.email IS NOT NULL AND c.email!='')", "bool"),
            flt.Field("next_action", "Next action", "c.next_action_date", "date", date_only=True, future=True, aliases=("due", "next")),
            flt.Field("last_touch", "Last touch", "c.last_touch_at", "date", aliases=("touched",)),
            flt.Field("strength", "Strength", STRENGTH_SQL, "number"),
            flt.Field("keep_in_touch", "Cadence (days)", "c.keep_in_touch_days", "number"),
            flt.Field("links", "Connections", LINKS_SQL, "number"),
        )
        _CONTACT_SPEC = flt.Spec(
            "contacts", "/contacts", fields, text=("c.name", "c.title", "co.name"),
            from_sql="contacts c LEFT JOIN companies co ON co.id=c.company_id", id_sql="c.id", legacy=flt.CONTACT_SPEC.legacy,
            persist=("view", "sort", "dir", "layout"), base_where=_contact_base)
        flt.register_page(_CONTACT_SPEC)
    if not opts:
        return _CONTACT_SPEC
    return _CONTACT_SPEC.bind(company=opts["companies"], company__tier=opts["tiers"], tags=opts.get("tags", []))


def contact_filters(p, spec=None) -> dict:
    """Page params (view, layout, sort, page) + the parsed filter state."""
    from . import filters as flt
    spec = spec or contact_spec()
    f = {k: (p.get(k) or "").strip() for k in ("view", "sort", "dir")}
    f["page"] = max(1, _int(p.get("page")) or 1)
    f["layout"] = "board" if p.get("layout") == "board" else "table"
    if f["view"] not in CONTACT_VIEWS:
        f["view"] = "all"
    dsort, ddir = CONTACT_VIEW_SORT.get(f["view"], ("updated", "desc"))
    if f["sort"] not in CONTACT_SORTS:
        f["sort"], f["dir"] = dsort, ddir
    f["dir"] = "asc" if f["dir"] == "asc" else "desc"
    f["state"], f["spec"] = flt.parse(p, spec), spec
    return f


def _contact_where(f: dict, exclude: tuple[str, ...] = ()) -> tuple[str, list]:
    from . import filters as flt
    bw, bp = _contact_base({"view": f["view"]})
    w, p = flt.to_sql(f["state"], f["spec"], exclude=exclude)
    return f"({bw}) AND {w}", [*bp, *p]


CONTACT_COLS = ("c.id, c.name, c.title, c.type, c.school, c.email, c.warmth, c.stage, c.last_touch_at, c.keep_in_touch_days, "
                "c.next_action, c.next_action_date, c.tags, c.updated_at, c.company_id, co.name company, co.target_status")


async def _link_counts(repo: Repo, ids: list[int]) -> dict[int, int]:
    if not ids:
        return {}
    m = qs(len(ids))
    try:
        rows = await repo.career(
            f"SELECT x.id, COUNT(*) n FROM (SELECT a_id id FROM contact_links WHERE a_id IN ({m}) UNION ALL "
            f"SELECT b_id FROM contact_links WHERE b_id IN ({m})) x GROUP BY x.id", [*ids, *ids])
    except Exception:  # noqa: BLE001 - table absent on a pre-migration database
        return {}
    return {r["id"]: r["n"] for r in rows}


async def contacts_list(repo: Repo, f: dict, paged: bool = True) -> dict:
    from . import relationship as rel
    where, params = _contact_where(f)
    base = f"FROM contacts c LEFT JOIN companies co ON co.id=c.company_id WHERE {where}"
    order = f"{CONTACT_SORTS[f['sort']]} {'ASC' if f['dir'] == 'asc' else 'DESC'} NULLS LAST, c.id DESC"
    limit = f" LIMIT {PAGE_SIZE} OFFSET {(f['page'] - 1) * PAGE_SIZE}" if paged else " LIMIT 5000"
    total, rows = await asyncio.gather(
        repo.career_scalar(f"SELECT COUNT(*) {base}", params),
        repo.career(f"SELECT {CONTACT_COLS} {base} ORDER BY {order}{limit}", params))
    ids = [r["id"] for r in rows]
    lc, st, lk = await asyncio.gather(last_changed(repo, "contact", ids), rel.strengths(repo, ids), _link_counts(repo, ids))
    t = today()
    for r in rows:
        r["overdue"] = bool(r["next_action_date"] and r["next_action_date"] < t and r["stage"] != "dormant")
        r["changed"] = lc.get(r["id"])
        r["touch"] = touch_meta(r["last_touch_at"])
        r["next_label"] = clean_next_action(r["next_action"], r["name"])
        r["next_rel"] = relative_days(r["next_action_date"])
        r["strength"] = st.get(r["id"], 10)
        r["bucket"] = rel.bucket(r["strength"])
        r["cadence"] = rel.cadence_status(r, dt.date.fromisoformat(t))
        r["links"] = lk.get(r["id"], 0)
    return {"rows": rows, "total": total, "pages": max(1, -(-total // PAGE_SIZE))}


async def contacts_board(repo: Repo, f: dict) -> dict:
    where, params = _contact_where(f, exclude=("stage",))
    rows = await repo.career(
        f"SELECT {CONTACT_COLS} FROM contacts c LEFT JOIN companies co ON co.id=c.company_id WHERE {where} "
        f"AND c.stage!='dormant' ORDER BY c.updated_at DESC LIMIT 400", params)
    cols = {s: [] for s in BOARD_STAGES}
    for r in rows:
        cols.setdefault(r["stage"], []).append(r)
    return cols


async def contacts_filter_options(repo: Repo) -> dict:
    async def run():
        companies, tiers, tags = await asyncio.gather(
            repo.career("SELECT id, name FROM companies ORDER BY name COLLATE NOCASE"),
            repo.career("SELECT DISTINCT tier FROM companies WHERE tier IS NOT NULL AND tier!='' ORDER BY tier"),
            repo.career("SELECT tags FROM contacts WHERE tags IS NOT NULL AND tags!=''"))
        tagset = sorted({t.strip().lower() for r in tags for t in r["tags"].split(",") if t.strip()})
        return {"companies": companies, "tiers": [r["tier"] for r in tiers], "tags": tagset}
    return await repo.cached("contact-options", run)


def add_business_days(day: dt.date, n: int) -> dt.date:
    while n > 0:
        day += dt.timedelta(days=1)
        if day.weekday() < 5:
            n -= 1
    return day


LINK_KINDS = [("introduced_by", "was introduced by"), ("knows", "knows"), ("former_colleague", "is a former colleague of"),
              ("referred_by", "was referred by"), ("reports_to", "reports to"), ("classmate", "is a classmate of")]
_LINK_PHRASE = dict(LINK_KINDS)
_LINK_PHRASE_IN = {"introduced_by": "introduced", "referred_by": "referred", "reports_to": "manages"}
_STAGE_NOISE = {"last_touch_at", "stage", "next_action", "next_action_date", "warmth", "updated_at"}


def clean_title(title: str | None, company: str | None) -> str:
    """'Professor at Cloudflare' + company 'Cloudflare' -> 'Professor' (the company is shown as its own link)."""
    t = (title or "").strip()
    if t and company:
        t = re.sub(rf"\s*(?:\bat\b|@|,|-|\u2013|\u2014)\s*{re.escape(company)}\s*$", "", t, flags=re.I).strip() or t
    return t


def clean_next_action(text: str | None, name: str | None) -> str:
    """'Follow up with Ada Lovelace: send thanks' -> 'Send thanks'; a bare 'Follow up with Ada' -> 'Follow up'."""
    t = (text or "").strip()
    if not t:
        return ""
    first = re.escape((name or "").split(" ")[0]) if name else ""
    names = "|".join(x for x in (re.escape(name or ""), first) if x)
    if names:
        t2 = re.sub(rf"^(?:follow[- ]?up|reach out|check in|ping|email|message|contact)\s+(?:with|to)?\s*(?:{names})\b[\s:,\-\u2013\u2014]*", "", t, flags=re.I).strip()
        if t2:
            return t2[:1].upper() + t2[1:]
        if t.lower() != t2.lower() and re.match(r"follow", t, re.I):
            return "Follow up"
    return t


def day_label(d: dt.date, today_: dt.date) -> str:
    delta = (today_ - d).days
    if delta == 0:
        return "Today"
    if delta == 1:
        return "Yesterday"
    return d.strftime("%a %b %-d") + (f", {d.year}" if d.year != today_.year else "")


def relative_days(date_str: str | None, today_: dt.date | None = None) -> dict | None:
    """{'n': signed days until, 'text': 'in 3d' | 'today' | 'overdue 2d', 'tone': ...} for a YYYY-MM-DD date."""
    if not date_str:
        return None
    try:
        d = dt.date.fromisoformat(date_str[:10])
    except ValueError:
        return None
    n = (d - (today_ or utcnow().date())).days
    if n < 0:
        return {"n": n, "text": f"overdue {-n}d", "tone": "negative"}
    if n == 0:
        return {"n": 0, "text": "today", "tone": "warning"}
    return {"n": n, "text": f"in {n}d", "tone": "neutral"}


def touch_meta(last_touch_at: Any) -> dict:
    """Staleness of the last touch: <=7d fresh, <=21d aging (warning), older stale (negative)."""
    d = parse_ts(last_touch_at)
    if not d:
        return {"days": None, "text": "No contact yet", "tone": "neutral"}
    n = max(0, (utcnow().date() - d.date()).days)
    text = "today" if n == 0 else "1d ago" if n == 1 else f"{n}d ago"
    return {"days": n, "text": text, "tone": "neutral" if n <= 7 else "warning" if n <= 21 else "negative"}


def build_timeline(inter: list[dict], evs: list[dict], create_ev: dict[int, str]) -> list[dict]:
    """Interactions newest first, grouped by day. A contact update written in the same transaction as an interaction
    (same event second, only stage/touch/next-action keys) is merged onto it as `stage_change`/`next_change`
    instead of repeating as a separate system row. Remaining events become dimmed per-day `system` rows."""
    stamped: list[tuple[dt.datetime, dict]] = []
    for i in inter:
        t = parse_ts(create_ev.get(i["id"]))
        if t:
            stamped.append((t, i))
        i["stage_change"] = None
        i["next_change"] = None
    system: list[dict] = []
    for e in evs:
        d = jload(e.get("detail"))
        match = None
        et = parse_ts(e["at"])
        if e["action"] == "update" and d and set(d) <= _STAGE_NOISE and et:
            near = [(abs((t - et).total_seconds()), i) for t, i in stamped if abs((t - et).total_seconds()) <= 2]
            match = min(near, key=lambda x: x[0])[1] if near else None
        if match is not None:
            sc = d.get("stage")
            if isinstance(sc, list) and len(sc) == 2 and sc[0] != sc[1]:
                match["stage_change"] = {"from": sc[0], "to": sc[1]}
            na = d.get("next_action") or d.get("next_action_date")
            if isinstance(na, list) and len(na) == 2:
                match["next_change"] = d.get("next_action", [None, None])[1] or d.get("next_action_date", [None, None])[1]
            continue
        e["summary"] = summarize_event({**e, "entity": "contact"})
        system.append({"ts": iso(e["at"]), "data": e})
    today_ = utcnow().date()
    days: dict[str, dict] = {}

    def bucket(ts: str | None) -> dict:
        key = (ts or "")[:10] or "unknown"
        if key not in days:
            try:
                label = day_label(dt.date.fromisoformat(key), today_)
            except ValueError:
                label = "Earlier"
            days[key] = {"iso": key, "label": label, "items": [], "system": []}
        return days[key]

    for i in inter:
        bucket(iso(i["at"]))["items"].append(i)
    for x in system:
        bucket(x["ts"])["system"].append(x)
    return sorted(days.values(), key=lambda g: g["iso"], reverse=True)


async def contact_links(repo: Repo, cid: int) -> list[dict]:
    try:
        rows = await repo.career(
            "SELECT l.id, l.kind, l.note, l.a_id, l.b_id, ca.name a_name, cb.name b_name, coa.name a_company, cob.name b_company "
            "FROM contact_links l JOIN contacts ca ON ca.id=l.a_id JOIN contacts cb ON cb.id=l.b_id "
            "LEFT JOIN companies coa ON coa.id=ca.company_id LEFT JOIN companies cob ON cob.id=cb.company_id "
            "WHERE l.a_id=? OR l.b_id=? ORDER BY l.id", [cid, cid])
    except Exception:  # noqa: BLE001 - table absent on a pre-migration database: no connections
        return []
    out = []
    for r in rows:
        mine = r["a_id"] == cid
        phrase = _LINK_PHRASE[r["kind"]] if mine or r["kind"] not in _LINK_PHRASE_IN else _LINK_PHRASE_IN[r["kind"]]
        out.append({"id": r["id"], "kind": r["kind"], "phrase": phrase, "note": r["note"], "a": r["a_id"], "b": r["b_id"],
                    "other_id": r["b_id"] if mine else r["a_id"], "other_name": r["b_name"] if mine else r["a_name"],
                    "other_company": r["b_company"] if mine else r["a_company"]})
    return out


async def link_mutuals(repo: Repo, cid: int, links: list[dict]) -> dict[int, list[str]]:
    """{other_id: [names linked to both cid and other]} for every connection, from ONE query (no per-link lookups)."""
    nbrs = {x["other_id"] for x in links}
    if len(nbrs) < 2:
        return {}
    m = qs(len(nbrs))
    rows = await repo.career(f"SELECT a_id, b_id FROM contact_links WHERE a_id IN ({m}) OR b_id IN ({m})", [*nbrs, *nbrs])
    adj: dict[int, set[int]] = {n: set() for n in nbrs}
    for r in rows:
        for x, y in ((r["a_id"], r["b_id"]), (r["b_id"], r["a_id"])):
            if x in adj and y in nbrs and y != x:
                adj[x].add(y)
    names = {x["other_id"]: x["other_name"] for x in links}
    return {n: sorted(names[y] for y in adj[n]) for n in nbrs if adj[n]}


async def contact_link_options(repo: Repo, cid: int) -> list[dict]:
    return await repo.career("SELECT c.id, c.name, co.name company FROM contacts c LEFT JOIN companies co "
                             "ON co.id=c.company_id WHERE c.id!=? ORDER BY c.name COLLATE NOCASE LIMIT 500", [cid])


async def contact_job_options(repo: Repo, cid: int, company_id: int | None, linked: list[dict]) -> list[tuple]:
    """(value, text) for the composer's job picker: linked jobs first, then the contact's company jobs, then the rest."""
    rows = await repo.career("SELECT j.id, j.title, j.company_id, co.name company FROM jobs j JOIN companies co "
                             "ON co.id=j.company_id WHERE j.status NOT IN ('closed','skipped','rejected') "
                             "ORDER BY j.id DESC LIMIT 200")
    linked_ids = {j["id"] for j in linked}
    seen: set[int] = set()
    out: list[tuple] = [("", "No job")]
    for tier in ("linked", "company", "other"):
        for j in rows:
            if j["id"] in seen:
                continue
            if tier == "linked" and j["id"] not in linked_ids:
                continue
            if tier == "company" and (not company_id or j["company_id"] != company_id):
                continue
            seen.add(j["id"])
            out.append((j["id"], f"{j['title']} · {j['company']}" + (" (linked)" if tier == "linked" else "")))
    for j in linked:  # linked jobs that are closed/skipped are still valid targets
        if j["id"] not in seen:
            out.insert(1, (j["id"], f"{j['title']} · {j['company']} (linked)"))
    return out


async def composer_ctx(repo: Repo, cid: int) -> dict | None:
    """What the composer partial needs when it is re-rendered by a write response."""
    c = await repo.career_one("SELECT id, name, company_id FROM contacts WHERE id=?", [cid])
    if not c:
        return None
    jobs = await repo.career("SELECT j.id, j.title, co.name company FROM job_contacts jc JOIN jobs j ON j.id=jc.job_id "
                             "JOIN companies co ON co.id=j.company_id WHERE jc.contact_id=?", [cid])
    return {"c": c, "channels": CHANNELS, "job_options": await contact_job_options(repo, cid, c["company_id"], jobs),
            "stage_options": [("", "No change")] + [(x, x.replace("_", " ")) for x in STAGES],
            "default_next": default_next_date()}


def default_next_date() -> str:
    """+7 business days from today: the follow-up pre-filled when an outbound interaction is logged without a next date."""
    return add_business_days(dt.date.fromisoformat(today()), 7).isoformat()


async def contact_detail(repo: Repo, cid: int) -> dict | None:
    c = await repo.career_one(
        "SELECT c.*, co.name company FROM contacts c LEFT JOIN companies co ON co.id=c.company_id WHERE c.id=?", [cid])
    if not c:
        return None
    inter, evs, drafts, jobs, lc, links, company = await asyncio.gather(
        repo.career("SELECT i.*, j.title job_title FROM interactions i LEFT JOIN jobs j ON j.id=i.job_id "
                    "WHERE i.contact_id=? ORDER BY i.at DESC, i.id DESC", [cid]),
        repo.career("SELECT id, at, actor, action, detail FROM events WHERE entity='contact' AND entity_id=? "
                    "AND action!='create' ORDER BY id DESC LIMIT 100", [cid]),
        repo.career("SELECT * FROM drafts WHERE contact_id=? ORDER BY id DESC", [cid]),
        repo.career("SELECT j.id, j.title, j.status, co.name company, jc.relation FROM job_contacts jc "
                    "JOIN jobs j ON j.id=jc.job_id JOIN companies co ON co.id=j.company_id WHERE jc.contact_id=?", [cid]),
        last_changed(repo, "contact", [cid]),
        contact_links(repo, cid),
        repo.career_one("SELECT co.id, co.name, co.domain, co.tier, co.careers_url, "
                        "(SELECT COUNT(*) FROM jobs j WHERE j.company_id=co.id) njobs, "
                        "(SELECT COUNT(*) FROM contacts x WHERE x.company_id=co.id) ncontacts "
                        "FROM companies co WHERE co.id=?", [c["company_id"]]) if c["company_id"] else asyncio.sleep(0))
    ids = [i["id"] for i in inter]
    create_ev: dict[int, str] = {}
    if ids:
        for r in await repo.career(f"SELECT entity_id, at FROM events WHERE entity='interaction' AND action='create' "
                                   f"AND entity_id IN ({qs(len(ids))})", ids):
            create_ev[r["entity_id"]] = iso(r["at"]) or ""
    days = build_timeline(inter, evs, create_ev)
    nsys = sum(len(g["system"]) for g in days)
    nxt = relative_days(c["next_action_date"])
    extras = await contact_relationship(repo, c, inter, links)
    return {**extras, "c": c, "days": days, "n_inter": len(inter), "n_system": nsys, "drafts": drafts, "jobs": jobs,
            "changed": lc.get(cid), "tags": [t for t in (c["tags"] or "").split(",") if t], "links": links,
            "company": company or None, "title_clean": clean_title(c["title"], c["company"]),
            "touch": touch_meta(c["last_touch_at"]), "next": nxt,
            "next_label": clean_next_action(c["next_action"], c["name"]),
            "job_options": await contact_job_options(repo, cid, c["company_id"], jobs)}


def local_time(tz: str | None) -> dict | None:
    """{'time': '10:42', 'zone': 'EST', 'text': ...} for an IANA timezone name, else None (free text is shown as typed)."""
    if not tz:
        return None
    from zoneinfo import ZoneInfo
    try:
        now = dt.datetime.now(ZoneInfo(tz.strip()))
    except Exception:  # noqa: BLE001 - not an IANA name
        return None
    return {"time": now.strftime("%H:%M"), "zone": now.tzname() or tz, "day": now.strftime("%a")}


def intro_text(via: dict, target: dict, company: str | None) -> str:
    first = (via["name"] or "").split(" ")[0] or "there"
    who = target["name"] + (f" ({target['title']})" if target.get("title") else "") + (f" at {company}" if company else "")
    return (f"Hi {first}, hope you're doing well. I'm trying to connect with {who} and I noticed you know them. "
            f"Would you be open to a quick intro? I can send a two-line blurb you can forward. Thanks so much!")


async def contact_relationship(repo: Repo, c: dict, inter: list[dict], links: list[dict]) -> dict:
    """Relationship panel, prep card, connections extras: strength, cadence, sparkline, warm paths, suggestions, duplicates."""
    from . import paths
    from . import relationship as rel
    cid = c["id"]
    st, monthly, wp, sugg, dups, mut = await asyncio.gather(
        rel.strengths(repo, [cid]), rel.monthly_touches(repo, cid), paths.warm_paths_to_contact(repo, cid),
        paths.suggested_links(repo, cid), paths.duplicates(repo, cid), link_mutuals(repo, cid, links))
    s = st.get(cid, 10)
    t = dt.date.fromisoformat(today())
    cad = rel.cadence_status(c, t)
    own = c.get("keep_in_touch_days")
    for x in wp:
        x["intro"] = intro_text(x["via"], {"name": c["name"], "title": clean_title(c["title"], c["company"])}, c["company"])
    for x in links:
        x["mutuals"] = mut.get(x["other_id"], [])
    asks = []
    if c["next_action"] or c["next_action_date"]:
        asks.append({"text": clean_next_action(c["next_action"], c["name"]) or "Follow up", "when": c["next_action_date"]})
    last_out = next((i for i in inter if i["direction"] == "out"), None)
    if last_out and not any(i["direction"] == "in" and (i["at"] or "") > (last_out["at"] or "") for i in inter):
        asks.append({"text": f"Waiting on a reply to: {last_out['summary'][:90]}", "when": (last_out["at"] or "")[:10]})
    if c["stage"] == "referral_asked":
        asks.append({"text": "Referral asked, awaiting an answer", "when": None})
    ties = [x for x in (c["shared_ties"], c["school"] and f"School: {c['school']}") if x]
    return {"strength": s, "bucket": rel.bucket(s), "monthly": monthly, "cadence": cad, "cadence_days": rel.cadence_days(c),
            "cadence_own": own, "warm_paths": wp, "suggested": sugg, "duplicates": dups,
            "prep": {"recent": inter[:3], "asks": asks, "ties": ties, "local": local_time(c["timezone"]),
                     "mutual_total": sum(1 for x in links if x["mutuals"])}}


# ----------------------------------------------------------------------------- jobs

JOB_SORTS = {"fit": "j.fit_score", "deadline": "j.deadline", "company": "co.name COLLATE NOCASE",
             "title": "j.title COLLATE NOCASE", "status": "j.status", "updated": "j.updated_at", "created": "j.created_at", "contacts": "contacts"}


def job_filters(p, spec=None) -> dict:
    """Page-level params (layout, sort, page) + the parsed filter state (wave 8 engine, see filters.py).
    `spec` should be the options-bound JOB_SPEC so inline `company:goo*` can resolve names."""
    from . import filters as flt
    spec = spec or flt.JOB_SPEC
    f = {k: (p.get(k) or "").strip() for k in ("sort", "dir", "view")}
    f["page"] = max(1, _int(p.get("page")) or 1)
    f["view"] = "table" if f["view"] == "table" else "board"
    if f["sort"] not in JOB_SORTS:
        f["sort"] = "fit"
    f["dir"] = "asc" if f["dir"] == "asc" else "desc"
    f["state"], f["spec"] = flt.parse(p, spec), spec
    return f


def _job_where(f: dict, with_status: bool = True) -> tuple[str, list]:
    from . import filters as flt
    return flt.to_sql(f["state"], f["spec"], exclude=() if with_status else ("status",))


# Same rule as careerdb's CONTACT_AT_COMPANY_SQL: same company, or same company domain / email domain.
# `co` = the job's company, `c` = the candidate contact.
# "c's company shares co's domain" as a primary-key probe per contact. The equivalent `c.company_id IN (SELECT id FROM companies WHERE
# lower(TRIM(domain)) = ...)` is correlated on co, so SQLite re-scanned every company for every contact (18 s for one /companies page).
_SAME_DOMAIN_CO = ("EXISTS (SELECT 1 FROM companies c2 WHERE c2.id = c.company_id "
                   "AND lower(TRIM(c2.domain)) = lower(TRIM(co.domain)))")
CONTACT_AT_COMPANY_SQL = (
    "(c.company_id = co.id OR (NULLIF(TRIM(co.domain), '') IS NOT NULL AND ("
    f"{_SAME_DOMAIN_CO} "
    "OR (instr(c.email, '@') > 0 AND lower(substr(c.email, instr(c.email, '@') + 1)) = lower(TRIM(co.domain))))))")

# Index-friendly split of the same rule for per-company aggregates (an OR across company_id and domain forces a full
# contacts scan per company row). Direct part uses idx_contacts_company; the domain part only runs when co has a domain.
# The two parts are disjoint (company_id IS NOT co.id), so counts add up exactly to CONTACT_AT_COMPANY_SQL's.
CO_HAS_DOMAIN = "NULLIF(TRIM(co.domain), '') IS NOT NULL"
CONTACT_DOMAIN_MATCH_SQL = (
    f"({_SAME_DOMAIN_CO} "
    "OR (instr(c.email, '@') > 0 AND lower(substr(c.email, instr(c.email, '@') + 1)) = lower(TRIM(co.domain))))")


def at_company_parts(expr: str, extra: str = "") -> tuple[str, str]:
    """(direct, by_domain) scalar subqueries computing `expr` over the contacts at company `co` (by_domain may be NULL)."""
    direct = f"(SELECT {expr} FROM contacts c WHERE c.company_id = co.id{extra})"
    dom = (f"(CASE WHEN {CO_HAS_DOMAIN} THEN (SELECT {expr} FROM contacts c WHERE c.company_id IS NOT co.id "
           f"AND {CONTACT_DOMAIN_MATCH_SQL}{extra}) END)")
    return direct, dom


def at_company_count(extra: str = "") -> str:
    d, m = at_company_parts("COUNT(*)", extra)
    return f"({d} + COALESCE({m}, 0))"


def at_company_max(col: str) -> str:
    d, m = at_company_parts(f"MAX({col})")
    return f"COALESCE(max({d}, {m}), {d}, {m})"


JOB_COLS = ("j.id, j.title, j.team, j.location, j.remote, j.status, j.fit_score, j.deadline, j.season, j.source, "
            "j.updated_at, j.posted_at, j.company_id, co.name company, "
            f"{at_company_count()} AS contacts")


def _with_deadline(rows: list[dict]) -> list[dict]:
    """Attach `dl` (countdown text + tone, see deadline_view) to job rows."""
    today_ = utcnow().date()
    for r in rows:
        days = None
        if r.get("deadline"):
            try:
                days = (dt.date.fromisoformat(r["deadline"][:10]) - today_).days
            except ValueError:
                pass
        r["dl"] = deadline_view(r.get("deadline"), days)
    return rows


async def jobs_list(repo: Repo, f: dict) -> dict:
    if f["view"] == "board":
        where, params = _job_where(f, with_status=False)
        rows = await repo.career(
            f"SELECT {JOB_COLS} FROM jobs j JOIN companies co ON co.id=j.company_id WHERE {where} "
            f"ORDER BY j.fit_score IS NULL, j.fit_score DESC, j.id LIMIT 600", params)
        cols = {s: [] for s in JOB_STATUSES}
        _with_deadline(rows)
        for r in rows:
            if r["status"] in cols:
                cols[r["status"]].append(r)
        return {"cols": {s: v for s, v in cols.items() if v or s in FUNNEL}, "total": len(rows)}
    where, params = _job_where(f)
    base = f"FROM jobs j JOIN companies co ON co.id=j.company_id WHERE {where}"
    direction = "ASC" if f["dir"] == "asc" else "DESC"
    total, rows = await asyncio.gather(
        repo.career_scalar(f"SELECT COUNT(*) {base}", params),
        repo.career(f"SELECT {JOB_COLS} {base} ORDER BY {JOB_SORTS[f['sort']]} IS NULL, {JOB_SORTS[f['sort']]} "
                    f"{direction}, j.id DESC LIMIT {PAGE_SIZE} OFFSET {(f['page'] - 1) * PAGE_SIZE}", params))
    return {"rows": _with_deadline(rows), "total": total, "pages": max(1, -(-total // PAGE_SIZE))}


async def company_names(repo: Repo) -> list[str]:
    return [r["name"] for r in await repo.career("SELECT name FROM companies ORDER BY name COLLATE NOCASE LIMIT 500")]


async def jobs_filter_options(repo: Repo) -> dict:
    async def run():
        companies, seasons, sources = await asyncio.gather(
            repo.career("SELECT id, name FROM companies ORDER BY name COLLATE NOCASE"),
            repo.career("SELECT DISTINCT season FROM jobs ORDER BY season"),
            repo.career("SELECT DISTINCT source FROM jobs WHERE source IS NOT NULL ORDER BY source"))
        return {"companies": companies, "seasons": [r["season"] for r in seasons], "sources": [r["source"] for r in sources]}
    return await repo.cached("job-options", run)


def jobs_spec(opts: dict):
    """JOB_SPEC with the dynamic option lists (company ids/names, seasons, sources) attached."""
    from . import filters as flt
    return flt.JOB_SPEC.bind(company=opts["companies"], season=opts["seasons"], source=opts["sources"])


STEPPER = ["new", "shortlisted", "package_ready", "ready_to_submit", "awaiting_approval", "applied", "interviewing", "offer"]
JOB_EXITS = ["rejected", "closed", "skipped", "needs_manual"]


def job_stepper(status: str) -> dict:
    """Pipeline stepper view model: each canonical stage is done | current | todo. `apply` sits between shortlisted and
    package_ready; exit statuses (rejected/closed/skipped/needs_manual) leave every step untouched and set `exit`."""
    if status in STEPPER:
        idx = STEPPER.index(status)
    elif status == "apply":
        idx = STEPPER.index("shortlisted")
    else:
        idx = -1
    steps = []
    for i, s in enumerate(STEPPER):
        st = "current" if i == idx and status in STEPPER else "done" if i <= idx else "todo"
        steps.append({"stage": s, "state": st})
    return {"steps": steps, "exit": status if status in JOB_EXITS else None, "mid": status == "apply"}


def deadline_view(deadline: str | None, days: int | None) -> dict | None:
    """Countdown text + tone for a deadline (critical <=3d or overdue, warning <=7d, neutral otherwise)."""
    if not deadline:
        return None
    if days is None:
        return {"text": deadline, "tone": "neutral", "when": deadline}
    if days < 0:
        text, tone = f"{-days}d overdue", "critical"
    elif days == 0:
        text, tone = "today", "critical"
    else:
        text, tone = f"in {days}d", "critical" if days <= 3 else "warning" if days <= 7 else "neutral"
    return {"text": text, "tone": tone, "when": deadline}


async def job_ops_cards(repo: Repo, j: dict) -> list[dict]:
    """Best-effort: Ops (kanban) cards that mention this job (its title, or "job #<id>"). Empty when kanban is absent."""
    if not repo.kanban_ok():
        return []
    cols = await repo.kanban_select("tasks", ["id", "title", "status", "assignee"])
    bcols = await repo.kanban_cols("tasks")
    if not cols:
        return []
    clauses, params = ["title LIKE ? ESCAPE '\\'"], [f"%job #{j['id']}%"]
    title = (j.get("title") or "").strip()
    if len(title) >= 8:
        clauses.append("title LIKE ? ESCAPE '\\'")
        params.append(f"%{_esc(title)}%")
        if "body" in bcols:
            clauses.append("body LIKE ? ESCAPE '\\'")
            params.append(f"%{_esc(title)}%")
    if "body" in bcols:
        clauses.append("body LIKE ? ESCAPE '\\'")
        params.append(f"%job #{j['id']}%")
    return await repo.kanban(f"SELECT {cols} FROM tasks WHERE {' OR '.join(clauses)} ORDER BY created_at DESC LIMIT 5", params)


async def job_detail(repo: Repo, jid: int) -> dict | None:
    j = await repo.career_one(
        "SELECT j.*, co.name company FROM jobs j JOIN companies co ON co.id=j.company_id WHERE j.id=?", [jid])
    if not j:
        return None
    known, contacts, drafts, hist, lc, inter, cards = await asyncio.gather(
        repo.career("SELECT c.id, c.name, c.title, c.stage, c.warmth FROM contacts c JOIN companies co ON co.id=? "
                    f"WHERE {CONTACT_AT_COMPANY_SQL} ORDER BY CASE c.warmth WHEN 'hot' THEN 0 WHEN 'warm' THEN 1 ELSE 2 END, "
                    "c.name COLLATE NOCASE LIMIT 50", [j["company_id"]]),
        repo.career("SELECT c.id, c.name, c.title, c.stage, c.warmth, jc.relation FROM job_contacts jc "
                    "JOIN contacts c ON c.id=jc.contact_id WHERE jc.job_id=?", [jid]),
        repo.career("SELECT d.id, d.kind, d.status, d.subject, d.contact_id, c.name contact_name FROM drafts d "
                    "LEFT JOIN contacts c ON c.id=d.contact_id WHERE d.job_id=? ORDER BY d.id DESC", [jid]),
        repo.career("SELECT id, at, actor, action, detail FROM events WHERE entity='job' AND entity_id=? "
                    "ORDER BY id DESC LIMIT 100", [jid]),
        last_changed(repo, "job", [jid]),
        repo.career("SELECT i.at, i.channel, i.direction, i.summary, i.outcome, c.id contact_id, c.name FROM interactions i "
                    "JOIN contacts c ON c.id=i.contact_id WHERE i.job_id=? ORDER BY i.at DESC LIMIT 20", [jid]),
        job_ops_cards(repo, j))
    for e in hist:
        e["summary"] = summarize_event({**e, "entity": "job"})
    deadline_days = None
    if j["deadline"]:
        try:
            deadline_days = (dt.date.fromisoformat(j["deadline"]) - utcnow().date()).days
        except ValueError:
            pass
    timeline = sorted(
        [{"at": e["at"], "kind": "event", "title": e["summary"], "actor": e["actor"]} for e in hist]
        + [{"at": i["at"], "kind": "interaction", "direction": i["direction"], "channel": i["channel"],
            "title": i["name"], "url": f"/contacts/{i['contact_id']}",
            "body": i["summary"] + (f" ({i['outcome']})" if i.get("outcome") else "")} for i in inter],
        key=lambda x: str(iso(x["at"]) or ""), reverse=True)
    return {"j": j, "contacts": contacts, "known": known, "drafts": drafts, "history": hist, "changed": lc.get(jid),
            "deadline_days": deadline_days, "deadline": deadline_view(j["deadline"], deadline_days),
            "interactions": inter, "timeline": timeline, "stepper": job_stepper(j["status"]), "ops_cards": cards,
            "pending_drafts": [d for d in drafts if d["status"] == "draft"]}


# ----------------------------------------------------------------------------- companies

# companies: see companies_q.py (wave 8)


# ----------------------------------------------------------------------------- search

async def search(repo: Repo, q: str) -> dict:
    like = f"%{_esc(q)}%"
    contacts, companies, jobs = await asyncio.gather(
        repo.career("SELECT c.id, c.name, c.title, c.stage, c.warmth, c.email, co.name company FROM contacts c LEFT JOIN companies co "
                    "ON co.id=c.company_id WHERE c.name LIKE ? ESCAPE '\\' OR c.email LIKE ? ESCAPE '\\' "
                    "OR c.title LIKE ? ESCAPE '\\' OR co.name LIKE ? ESCAPE '\\' ORDER BY c.updated_at DESC LIMIT 20",
                    [like] * 4),
        repo.career("SELECT co.id, co.name, co.tier, "
                    "(SELECT COUNT(*) FROM jobs j WHERE j.company_id=co.id AND j.status NOT IN ('closed','skipped','rejected')) open_jobs, "
                    "(SELECT COUNT(*) FROM contacts c WHERE c.company_id=co.id) contacts "
                    "FROM companies co WHERE co.name LIKE ? ESCAPE '\\' ORDER BY co.name LIMIT 20", [like]),
        repo.career("SELECT j.id, j.title, j.status, j.location, j.remote, j.fit_score, j.deadline, co.name company FROM jobs j JOIN companies co "
                    "ON co.id=j.company_id WHERE j.title LIKE ? ESCAPE '\\' OR co.name LIKE ? ESCAPE '\\' "
                    "ORDER BY j.updated_at DESC LIMIT 20", [like] * 2))
    return {"contacts": contacts, "companies": companies, "jobs": jobs}


# ----------------------------------------------------------------------------- activity

# ----------------------------------------------------------------------------- activity phrasing

def _ids(rows: list[dict], entity: str, extra: list[tuple[str, str]] | None = None) -> list[int]:
    """Distinct ids of one entity referenced by event rows (as the entity itself or via a detail key)."""
    out: set[int] = set()
    for r in rows:
        if r["entity"] == entity and r["entity_id"]:
            out.add(r["entity_id"])
        d = r.get("_d") or {}
        for ent, key in extra or []:
            if r["entity"] == ent and isinstance(d.get(key), int):
                out.add(d[key])
    return sorted(out)


async def entity_names(repo: Repo, rows: list[dict]) -> dict:
    """Batched read-only lookup of the names behind a page of events. Missing entities are simply absent."""
    for r in rows:
        r["_d"] = jload(r.get("detail"))
    cids = set(_ids(rows, "contact", [("interaction", "contact_id"), ("draft", "contact_id"), ("job_contact", "contact_id")]))
    jids = set(_ids(rows, "job", [("job_contact", "job_id")]))
    coids = set(_ids(rows, "company"))
    dids = [r["entity_id"] for r in rows if r["entity"] == "draft" and r["entity_id"]]
    drafts: dict[int, dict] = {}
    if dids:
        drafts = {d["id"]: d for d in await repo.career(
            f"SELECT id, contact_id, kind FROM drafts WHERE id IN ({qs(len(dids))})", dids)}
        cids |= {d["contact_id"] for d in drafts.values() if d["contact_id"]}
    contacts: dict[int, dict] = {}
    jobs: dict[int, dict] = {}
    if cids:
        ids = sorted(cids)
        contacts = {c["id"]: c for c in await repo.career(
            f"SELECT id, name, company_id FROM contacts WHERE id IN ({qs(len(ids))})", ids)}
        coids |= {c["company_id"] for c in contacts.values() if c["company_id"]}
    if jids:
        ids = sorted(jids)
        jobs = {j["id"]: j for j in await repo.career(
            f"SELECT id, title, company_id, fit_score FROM jobs WHERE id IN ({qs(len(ids))})", ids)}
        coids |= {j["company_id"] for j in jobs.values() if j["company_id"]}
    companies: dict[int, str] = {}
    if coids:
        ids = sorted(coids)
        companies = {c["id"]: c["name"] for c in await repo.career(
            f"SELECT id, name FROM companies WHERE id IN ({qs(len(ids))})", ids)}
    return {"contacts": contacts, "jobs": jobs, "companies": companies, "drafts": drafts}


def _co(names: dict, row: dict | None) -> str:
    n = names["companies"].get(row.get("company_id")) if row else None
    return f" ({n})" if n else ""


def _contact_seg(names: dict, cid: Any) -> list[tuple[str, bool]]:
    c = names["contacts"].get(cid) if cid else None
    if c:
        return [(c["name"], True), (_co(names, c), False)]
    return [(f"contact #{cid}" if cid else "a contact", bool(cid))]


def _job_seg(names: dict, jid: Any) -> list[tuple[str, bool]]:
    j = names["jobs"].get(jid) if jid else None
    if j:
        return [(j["title"], True), (_co(names, j), False)]
    return [(f"job #{jid}" if jid else "a job", bool(jid))]


def _change(d: dict) -> str:
    parts = []
    for k, v in d.items():
        if isinstance(v, list) and len(v) == 2:
            parts.append(f"{_short(v[0])} → {_short(v[1])}" if k in ("status", "stage") else
                         f"{k.replace('_', ' ')}: {_short(v[0])} → {_short(v[1])}")
        else:
            parts.append(k.replace("_", " "))
    return ", ".join(parts)


def phrase_event(r: dict, names: dict) -> list[tuple[str, bool]]:
    """Human sentence (after the actor) as (text, strong) segments. Falls back to the id when the row is gone."""
    ent, act, eid = r["entity"], r["action"], r["entity_id"]
    d = r.get("_d") if "_d" in r else jload(r.get("detail"))
    sp = lambda t: (t, False)  # noqa: E731
    if ent == "job":
        j = names["jobs"].get(eid)
        if act == "create":
            seg = [sp("added "), (j["title"] if j else (d.get("title") or f"job #{eid}"), True)]
            co = names["companies"].get(j["company_id"]) if j else None
            if co:
                seg.append(sp(f" at {co}"))
            if j and j.get("fit_score") is not None:
                seg.append(sp(f" (fit {j['fit_score']})"))
            return seg
        if act == "note":
            return [sp("noted "), *_job_seg(names, eid), sp(f": {_short(d.get('note', ''), 80)}")]
        if act == "update":
            verb = "moved " if "status" in d else "updated "
            return [sp(verb), *_job_seg(names, eid), sp(" " + _change(d))]
    if ent == "contact":
        c = names["contacts"].get(eid)
        if act == "create":
            return [sp("added contact "), *(_contact_seg(names, eid) if c else [(d.get("name") or f"contact #{eid}", True)])]
        if act == "update":
            verb = "moved " if "stage" in d else "updated "
            return [sp(verb), *_contact_seg(names, eid), sp(" " + _change(d))]
    if ent == "company":
        c = names["companies"].get(eid)
        nm = (c, True) if c else (d.get("name") or f"company #{eid}", True)
        if act == "create":
            return [sp("added company "), nm]
        if act == "update":
            return [sp("updated "), nm, sp(" " + _change(d))]
    if ent == "interaction" and act == "create":
        kind = " ".join(x for x in ({"out": "outbound", "in": "inbound"}.get(d.get("direction"), ""),
                                      (d.get("channel") or "").replace("_", " "), "interaction") if x)
        return [sp(f"logged {'an' if kind[0] in 'aeiou' else 'a'} {kind} with "), *_contact_seg(names, d.get("contact_id"))]
    if ent == "draft":
        dr = names["drafts"].get(eid)
        cid = d.get("contact_id") or (dr or {}).get("contact_id")
        who = _contact_seg(names, cid)
        if act == "create":
            return [sp(f"drafted {(d.get('kind') or (dr or {}).get('kind') or 'message').replace('_', ' ')} for "), *who]
        st = d.get("status")
        if act == "update" and isinstance(st, list) and len(st) == 2:
            verb = {"approved": "approved", "discarded": "discarded", "sent": "marked as sent", "draft": "reopened"}.get(st[1], f"set {st[1]}")
            return [sp(f"{verb} draft to "), *who]
    if ent == "job_contact" and act == "link":
        return [sp("linked "), *_contact_seg(names, d.get("contact_id")), sp(" to "), *_job_seg(names, d.get("job_id") or eid)]
    # unknown combination: keep the old raw wording, with the id as the subject
    return [sp(f"{act} {ent} "), (f"#{eid}" if eid else "", True), sp(" " + summarize_event(r))]


async def name_events(repo: Repo, events: list[dict]) -> None:
    """Add `segments` (entity names, not ids) and `href` to careerdb event rows in place (Ops lanes)."""
    if not events:
        return
    names = await entity_names(repo, events)
    dmap = {k: v["contact_id"] for k, v in names["drafts"].items()}
    for e in events:
        e["segments"] = phrase_event(e, names)
        e["href"] = _event_href(e, e["_d"], dmap)


async def activity(repo: Repo, *, actor: str = "", entity: str = "", action: str = "", source: str = "",
                   since: str = "", limit: int = 100, state=None, spec=None) -> dict:
    """Merged event feed. Filters come from the engine (`state` parsed against ACTIVITY_SPEC); the legacy keyword filters
    still work (built into a state). The kanban half is queried with ACTIVITY_KANBAN_SPEC, the same conditions mapped to its columns."""
    from . import filters as flt
    spec = spec or flt.ACTIVITY_SPEC
    if state is None:
        state = flt.parse({k: v for k, v in (("actor", actor), ("entity", entity), ("action", action), ("source", source),
                                              ("since", since)) if v}, spec)
    items: list[dict] = []

    async def career_part():
        where, pr = flt.to_sql(state, spec)
        rows = await repo.career(f"SELECT id, at, actor, entity, entity_id, action, detail FROM events "
                                 f"WHERE {where} ORDER BY id DESC LIMIT ?", [*pr, limit])
        rows = [dict(r) for r in rows]
        names = await entity_names(repo, rows)
        dmap = {k: v["contact_id"] for k, v in names["drafts"].items()}
        out = []
        for r in rows:
            d = r["_d"]
            segs = phrase_event(r, names)
            out.append({"ts": iso(r["at"]), "source": "careerdb", "actor": r["actor"], "entity": r["entity"],
                        "entity_id": r["entity_id"], "action": r["action"], "summary": summarize_event(r),
                        "segments": segs, "text": phrase_text(r["actor"], segs),
                        "href": _event_href(r, d, dmap)})
        return out

    async def kanban_part():
        cols = await repo.kanban_select("task_events", ["id", "task_id", "kind", "created_at"], "e")
        tcols = await repo.kanban_select("tasks", ["title", "assignee"], "t")
        if not cols or not tcols:
            return []
        where, pr = flt.to_sql(state, flt.ACTIVITY_KANBAN_SPEC)
        rows = await repo.kanban(f"SELECT {cols}, {tcols} FROM task_events e LEFT JOIN tasks t ON t.id=e.task_id "
                                 f"WHERE {where} ORDER BY e.id DESC LIMIT ?", [*pr, limit])
        out = []
        for r in rows:
            segs = phrase_task_event(r["kind"], r["title"], r["task_id"])
            out.append({"ts": iso(r["created_at"]), "source": "kanban", "actor": r["assignee"] or "?", "entity": "task",
                        "entity_id": r["task_id"], "action": r["kind"], "summary": r["title"] or "",
                        "segments": segs, "text": phrase_text(r["assignee"] or "?", segs),
                        "href": f"/ops?task={r['task_id']}"})
        return out

    parts = await asyncio.gather(career_part(), kanban_part())
    for p in parts:
        items += p
    items.sort(key=lambda x: x["ts"] or "", reverse=True)
    return {"items": items[:limit]}


def phrase_task_event(kind: str, title: str | None, task_id: Any) -> list[tuple[str, bool]]:
    verb = {"created": "created", "claimed": "claimed", "completed": "completed", "blocked": "blocked",
            "unblocked": "unblocked", "assigned": "assigned", "reclaimed": "reclaimed"}.get(kind, str(kind))
    return [(f"{verb} task ", False), (title or f"task {task_id}", True)]


def phrase_text(actor: str, segs: list[tuple[str, bool]]) -> str:
    return f"{actor} " + "".join(t for t, _ in segs)


def _event_href(r: dict, d: dict, dmap: dict) -> str | None:
    ent, eid = r["entity"], r["entity_id"]
    if ent == "contact":
        return f"/contacts/{eid}"
    if ent == "job":
        return f"/jobs/{eid}"
    if ent == "company":
        return f"/companies/{eid}"
    if ent == "interaction" and d.get("contact_id"):
        return f"/contacts/{d['contact_id']}"
    if ent == "draft":
        cid = d.get("contact_id") or dmap.get(eid)
        return f"/contacts/{cid}" if cid else None
    if ent == "job_contact":
        return f"/jobs/{eid}"
    return None


async def activity_filter_options(repo: Repo) -> dict:
    async def run():
        a, e, ac = await asyncio.gather(
            repo.career("SELECT DISTINCT actor FROM events ORDER BY actor"),
            repo.career("SELECT DISTINCT entity FROM events ORDER BY entity"),
            repo.career("SELECT DISTINCT action FROM events ORDER BY action"))
        return {"actors": [r["actor"] for r in a], "entities": ["task"] + [r["entity"] for r in e],
                "actions": [r["action"] for r in ac]}
    return await repo.cached("activity-options", run)
