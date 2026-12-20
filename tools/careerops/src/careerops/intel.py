"""Dashboard intelligence: read-only analytics over career.db (+ kanban.db) for the Overview and Ops pages.

Everything here is a pure READ: SQL is parameterized and goes through the same read-only Repo connections
as queries.py / ops.py (career.db pool, fresh kanban connection per call). No writes, no schema changes.
All time math is UTC; "week" = trailing 7 days (week 0) versus the 7 days before it (week 1).
`now` is injectable everywhere (tz-aware datetime) so tests are deterministic.

Public API (see design/intel-spec.md): funnel, velocity, outreach, going_cold, deadline_risks,
agent_throughput, signals, next_best_actions, weekly_series, overview_intel, lane_intel.
Every function returns plain dicts/lists and degrades to an empty shape when career.db or kanban.db is
missing/unreadable.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import statistics
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

import aiosqlite

from .db import CareerDBMissing, Repo
from .queries import iso, jload, parse_ts

# ----------------------------------------------------------------------------- constants

FUNNEL_STAGES = ["new", "shortlisted", "apply", "package_ready", "ready_to_submit", "awaiting_approval", "applied",
                 "interviewing", "offer"]
EXIT_STATUSES = ["rejected", "closed", "skipped", "needs_manual"]
VELOCITY_STAGES = FUNNEL_STAGES[:-1] + ["needs_manual"]
DONE_JOB = {"applied", "interviewing", "offer", "rejected", "closed", "skipped"}
COLD_STAGES = ["contacted", "replied", "call_booked", "call_done", "referral_asked"]
COLD_DAYS = 10
DEADLINE_DAYS = 7
OVERDUE_GRACE_DAYS = 7
STUCK_FLOOR_DAYS = 2.0
STUCK_DEFAULT_DAYS = 7.0
MIN_SAMPLES = 3  # completed stage visits needed before a median is trusted
HUMAN_ACTORS = {"operator-dashboard"}  # the operator's own clicks are never "news"
NON_AGENT_ACTORS = {"operator-dashboard", "demo-seed"}
WARMTH_RANK = {"hot": 0, "warm": 1, "cold": 2}
FAILED_RUN = {"failed", "error", "crashed", "timed_out", "timeout", "spawn_failed", "gave_up"}
WEEK = dt.timedelta(days=7)
WEEKS = 8

# Signal scores: transparent, higher = more important. Ordering requested by the spec:
# offer/interview > reply > new high-fit job >= 85 > blocked card > (failed run) > deadline risk > other.
SCORE_OFFER, SCORE_INTERVIEW, SCORE_REPLY, SCORE_HIGHFIT = 100, 95, 85, 75
SCORE_BLOCKED, SCORE_FAILED_RUN, SCORE_DEADLINE, SCORE_REJECTED = 65, 60, 55, 58
SCORE_CALL, SCORE_APPROVAL, SCORE_APPLIED = 50, 45, 42


def _now(now: dt.datetime | None) -> dt.datetime:
    n = now or dt.datetime.now(dt.UTC)
    return n if n.tzinfo else n.replace(tzinfo=dt.UTC)


def _ts(d: dt.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(d: dt.datetime) -> int:
    return int(d.timestamp())


def _from_epoch(v: Any) -> dt.datetime | None:
    return parse_ts(v)


def _week_index(now: dt.datetime, t: dt.datetime | None) -> int | None:
    """0 = trailing 7 days, 1 = the 7 before, ...; None for future/unparseable."""
    if t is None or t > now:
        return None
    return int((now - t).total_seconds() // WEEK.total_seconds())


def delta(cur: float | None, prev: float | None, *, unit: str = "") -> dict:
    """Standard comparison chip: current, previous, absolute delta, percent delta, direction."""
    if cur is None or prev is None:
        return {"current": cur, "previous": prev, "delta": None, "pct": None, "direction": "flat", "unit": unit}
    d = cur - prev
    pct = round(100 * d / prev) if prev else None
    direction = "up" if d > 0 else "down" if d < 0 else "flat"
    return {"current": cur, "previous": prev, "delta": round(d, 1) if isinstance(d, float) else d, "pct": pct,
            "direction": direction, "unit": unit}


def _pct(n: int, d: int) -> int | None:
    return round(100 * n / d) if d else None


def _round1(x: float) -> float:
    return round(x, 1)


# ----------------------------------------------------------------------------- loading (shared, memoised)

class _Data:
    """Lazily loads raw rows once per aggregation; concurrent metrics share the same in-flight query."""

    def __init__(self, repo: Repo, now: dt.datetime):
        self.repo, self.now = repo, now
        self._m: dict[str, asyncio.Future] = {}

    def _once(self, key: str, factory: Callable[[], Awaitable[Any]]) -> asyncio.Future:
        if key not in self._m:
            self._m[key] = asyncio.ensure_future(factory())
        return self._m[key]

    def jobs(self):
        return self._once("jobs", lambda: self.repo.career(
            "SELECT j.id, j.title, j.status, j.fit_score, j.deadline, j.package_path, j.created_at, j.updated_at, "
            "j.applied_at, co.name company FROM jobs j LEFT JOIN companies co ON co.id=j.company_id ORDER BY j.id"))

    def job_events(self):
        return self._once("job_events", lambda: self.repo.career(
            "SELECT id, at, actor, entity_id, action, detail FROM events WHERE entity='job' "
            "AND action IN ('create','update') ORDER BY at, id"))

    def contacts(self):
        return self._once("contacts", lambda: self.repo.career(
            "SELECT c.id, c.name, c.type, c.stage, c.warmth, c.last_touch_at, c.next_action, c.next_action_date, "
            "c.created_at, co.name company FROM contacts c LEFT JOIN companies co ON co.id=c.company_id ORDER BY c.id"))

    def interactions(self):
        return self._once("interactions", lambda: self.repo.career(
            "SELECT i.id, i.contact_id, i.at, i.channel, i.direction, c.type ctype FROM interactions i "
            "LEFT JOIN contacts c ON c.id=i.contact_id ORDER BY i.at, i.id"))

    def events(self):
        since = _ts(self.now - WEEK * WEEKS)
        return self._once("events", lambda: self.repo.career(
            "SELECT id, at, actor, entity, entity_id, action, detail FROM events WHERE at>=? ORDER BY at, id", [since]))

    def drafts(self):
        return self._once("drafts", lambda: self.repo.career(
            "SELECT d.id, d.kind, d.subject, d.contact_id, d.job_id, d.created_at, c.name contact FROM drafts d "
            "LEFT JOIN contacts c ON c.id=d.contact_id WHERE d.status='draft' ORDER BY d.id"))

    def tasks(self):
        return self._once("tasks", lambda: _kanban_tasks(self.repo, self.now))

    def runs(self):
        return self._once("runs", lambda: _kanban_runs(self.repo, self.now))

    def blocked_at(self):
        return self._once("blocked_at", lambda: _kanban_blocked_at(self.repo))


async def _kanban_tasks(repo: Repo, now: dt.datetime) -> list[dict]:
    cols = await repo.kanban_select("tasks", ["id", "title", "assignee", "status", "created_at", "started_at",
                                              "completed_at", "block_kind", "last_failure_error"])
    if not cols:
        return []
    return await repo.kanban(
        f"SELECT {cols} FROM tasks WHERE LOWER(status) NOT IN ('archived','cancelled','canceled') AND "
        f"(LOWER(status) NOT IN ('done','completed') OR completed_at>=?)", [_epoch(now - WEEK * 2)])


async def _kanban_runs(repo: Repo, now: dt.datetime) -> list[dict]:
    cols = await repo.kanban_select("task_runs", ["id", "task_id", "profile", "status", "outcome", "started_at",
                                                  "ended_at", "error"], alias="r")
    if not cols:
        return []
    return await repo.kanban(
        f"SELECT {cols}, t.assignee AS assignee, t.title AS title FROM task_runs r LEFT JOIN tasks t ON t.id=r.task_id "
        f"WHERE COALESCE(r.ended_at, r.started_at)>=?", [_epoch(now - WEEK * 2)])


async def _kanban_blocked_at(repo: Repo) -> dict[str, dt.datetime]:
    if not await repo.kanban_cols("task_events"):
        return {}
    rows = await repo.kanban("SELECT task_id, MAX(created_at) at FROM task_events WHERE kind='blocked' GROUP BY task_id")
    return {r["task_id"]: d for r in rows if (d := _from_epoch(r["at"]))}


def _safe(default_factory: Callable[[], Any]):
    """Decorator: a missing career.db / missing tables / locked db yields the metric's empty shape."""
    def deco(fn):
        async def wrapper(*a, **kw):
            try:
                return await fn(*a, **kw)
            except (CareerDBMissing, aiosqlite.Error):
                return default_factory()
        wrapper.__name__, wrapper.__doc__ = fn.__name__, fn.__doc__
        return wrapper
    return deco


def _ld(repo: Repo, now: dt.datetime | None, ld: _Data | None) -> tuple[dt.datetime, _Data]:
    n = _now(now)
    return n, (ld or _Data(repo, n))


def _is_status(d: dict) -> tuple[str | None, str | None]:
    """(old, new) from an events.detail JSON of an 'update'; (None, None) when status didn't change."""
    v = d.get("status")
    return (v[0], v[1]) if isinstance(v, list) and len(v) == 2 else (None, None)


# ----------------------------------------------------------------------------- job timelines (shared by 1, 2)

def job_timelines(jobs: list[dict], events: list[dict]) -> dict[int, list[tuple[dt.datetime, str]]]:
    """Per job: ordered [(entered_at, status)] built from the events log; consecutive duplicates merged.
    Jobs with no events fall back to a single (created_at|updated_at, current status) entry; a trailing
    mismatch between the log and jobs.status is repaired with (updated_at, status)."""
    raw: dict[int, list[tuple[dt.datetime, str]]] = defaultdict(list)
    for e in events:
        t = parse_ts(e["at"])
        if not t or e["entity_id"] is None:
            continue
        d = jload(e["detail"])
        if e["action"] == "create" and d.get("status"):
            raw[e["entity_id"]].append((t, d["status"]))
        elif e["action"] == "update":
            _, new = _is_status(d)
            if new:
                raw[e["entity_id"]].append((t, new))
    out = {}
    for j in jobs:
        tl = sorted(raw.get(j["id"], []), key=lambda x: x[0])
        fallback = parse_ts(j["updated_at"]) or parse_ts(j["created_at"])
        if not tl:
            if fallback:
                tl = [(parse_ts(j["created_at"]) or fallback, j["status"])]
        elif tl[-1][1] != j["status"] and fallback:
            tl.append((max(fallback, tl[-1][0]), j["status"]))
        merged: list[tuple[dt.datetime, str]] = []
        for t, s in tl:
            if not merged or merged[-1][1] != s:
                merged.append((t, s))
        out[j["id"]] = merged
    return out


# ----------------------------------------------------------------------------- 1. funnel

def _empty_funnel() -> dict:
    return {"total": 0, "stages": [], "exits": [], "bottleneck": None, "overall_conversion_pct": None,
            "why": "No jobs yet."}


@_safe(_empty_funnel)
async def funnel(repo: Repo, now: dt.datetime | None = None, *, _ld_: _Data | None = None) -> dict:
    now, ld = _ld(repo, now, _ld_)
    jobs, evs = await asyncio.gather(ld.jobs(), ld.job_events())
    if not jobs:
        return _empty_funnel()
    tls = job_timelines(jobs, evs)
    idx = {s: i for i, s in enumerate(FUNNEL_STAGES)}
    reached = [0] * len(FUNNEL_STAGES)
    arrivals = [[0] * WEEKS for _ in FUNNEL_STAGES]
    current = defaultdict(int)
    for j in jobs:
        current[j["status"]] += 1
        tl = tls.get(j["id"], [])
        top = max((idx[s] for _, s in tl if s in idx), default=-1)
        if j["status"] in idx:
            top = max(top, idx[j["status"]])
        for i in range(top + 1):
            reached[i] += 1
            # arrival = first time the job was at stage i or beyond (stages skipped inherit the later time)
            t = next((t for t, s in tl if idx.get(s, -1) >= i), None)
            w = _week_index(now, t)
            if w is not None and w < WEEKS:
                arrivals[i][w] += 1
    stages = []
    for i, s in enumerate(FUNNEL_STAGES):
        conv = _pct(reached[i], reached[i - 1]) if i else None
        stages.append({"stage": s, "current": current.get(s, 0), "reached": reached[i], "conversion_pct": conv,
                       "arrivals": delta(arrivals[i][0], arrivals[i][1]), "arrivals_series": arrivals[i][::-1]})
    cand = [(s["conversion_pct"], i) for i, s in enumerate(stages) if i and reached[i - 1] >= 3 and s["conversion_pct"] is not None]
    bottleneck = None
    if cand:
        pct, i = min(cand)
        bottleneck = {"from": FUNNEL_STAGES[i - 1], "to": FUNNEL_STAGES[i], "conversion_pct": pct,
                      "lost": reached[i - 1] - reached[i]}
    exits = [{"status": s, "current": current.get(s, 0)} for s in EXIT_STATUSES]
    overall = _pct(reached[-1], reached[0])
    why = ("Weakest hand-off: {} -> {} converts {}% ({} jobs did not advance).".format(
        bottleneck["from"], bottleneck["to"], bottleneck["conversion_pct"], bottleneck["lost"])
        if bottleneck else "Not enough volume yet to find a bottleneck (needs 3+ jobs at a stage).")
    return {"total": len(jobs), "stages": stages, "exits": exits, "bottleneck": bottleneck,
            "overall_conversion_pct": overall, "why": why}


# ----------------------------------------------------------------------------- 2. velocity

def _empty_velocity() -> dict:
    return {"stages": [], "stuck": [], "stuck_count": 0, "why": "No jobs yet."}


@_safe(_empty_velocity)
async def velocity(repo: Repo, now: dt.datetime | None = None, *, _ld_: _Data | None = None) -> dict:
    now, ld = _ld(repo, now, _ld_)
    jobs, evs = await asyncio.gather(ld.jobs(), ld.job_events())
    if not jobs:
        return _empty_velocity()
    tls = job_timelines(jobs, evs)
    durs: dict[str, list[float]] = defaultdict(list)
    for tl in tls.values():
        for (t0, s), (t1, _) in zip(tl, tl[1:], strict=False):
            durs[s].append(max((t1 - t0).total_seconds(), 0) / 86400)
    info = {j["id"]: j for j in jobs}
    medians = {s: (statistics.median(durs[s]) if len(durs[s]) >= MIN_SAMPLES else None) for s in VELOCITY_STAGES}
    stages, stuck = [], []
    in_stage: dict[str, int] = defaultdict(int)
    for jid, tl in tls.items():
        if not tl:
            continue
        t0, s = tl[-1]
        if s not in VELOCITY_STAGES:
            continue
        in_stage[s] += 1
        age = (now - t0).total_seconds() / 86400
        med = medians[s]
        limit = max(2 * med, STUCK_FLOOR_DAYS) if med is not None else STUCK_DEFAULT_DAYS
        if age > limit:
            j = info[jid]
            ratio = f"{age / med:.1f}x the {med:.1f}d median" if med else f"over the {STUCK_DEFAULT_DAYS:.0f}d default"
            stuck.append({"job_id": jid, "title": j["title"], "company": j["company"], "stage": s,
                          "days_in_stage": _round1(age), "median_days": None if med is None else _round1(med),
                          "limit_days": _round1(limit), "since": iso(t0),
                          "why": f"{age:.0f}d in {s.replace('_', ' ')} - {ratio}."})
    for s in VELOCITY_STAGES:
        ds = sorted(durs[s])
        stages.append({"stage": s, "samples": len(ds), "median_days": None if medians[s] is None else _round1(medians[s]),
                       "p90_days": _round1(ds[min(len(ds) - 1, int(0.9 * len(ds)))]) if ds else None,
                       "current": in_stage.get(s, 0)})
    stuck.sort(key=lambda x: (-x["days_in_stage"], x["job_id"]))
    slow = max((s for s in stages if s["median_days"] is not None), key=lambda s: s["median_days"], default=None)
    why = (f"{len(stuck)} job(s) stuck. Slowest stage: {slow['stage'].replace('_', ' ')} (median {slow['median_days']}d)."
           if slow else f"{len(stuck)} job(s) stuck. Not enough stage history for medians yet.")
    return {"stages": stages, "stuck": stuck, "stuck_count": len(stuck), "why": why}


# ----------------------------------------------------------------------------- 3. outreach

def _empty_outreach() -> dict:
    zero = delta(0, 0)
    return {"outbound": zero, "inbound": zero, "reply_rate": {"overall_pct": None, "contacted": 0, "replied": 0,
            "by_type": [], "by_channel": []}, "weekly_reply_pct": delta(None, None), "calls_booked": zero,
            "calls_done": zero, "calls_current": {"booked": 0, "done": 0},
            "why": "No outreach recorded yet."}


def _reply_stats(ints: list[dict], key: Callable[[dict], str | None]) -> list[dict]:
    """Per bucket: contacts with an outbound, and those that have an inbound AFTER their first outbound in the bucket."""
    first_out: dict[tuple[str, int], dt.datetime] = {}
    inbound: dict[int, list[dt.datetime]] = defaultdict(list)
    for i in ints:
        t = parse_ts(i["at"])
        if not t:
            continue
        if i["direction"] == "out":
            k = key(i)
            if k is not None:
                cur = first_out.get((k, i["contact_id"]))
                if cur is None or t < cur:
                    first_out[(k, i["contact_id"])] = t
        else:
            inbound[i["contact_id"]].append(t)
    agg: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for (k, cid), t0 in first_out.items():
        agg[k][0] += 1
        if any(t > t0 for t in inbound.get(cid, [])):
            agg[k][1] += 1
    return [{"key": k, "contacted": c, "replied": r, "pct": _pct(r, c)}
            for k, (c, r) in sorted(agg.items(), key=lambda kv: (-kv[1][0], kv[0]))]


def _stage_arrivals(events: list[dict], now: dt.datetime, stage: str) -> list[int]:
    out = [0] * WEEKS
    for e in events:
        if e["entity"] != "contact":
            continue
        d = jload(e["detail"])
        hit = (e["action"] == "update" and isinstance(d.get("stage"), list) and len(d["stage"]) == 2
               and d["stage"][1] == stage) or (e["action"] == "create" and d.get("stage") == stage)
        if hit:
            w = _week_index(now, parse_ts(e["at"]))
            if w is not None and w < WEEKS:
                out[w] += 1
    return out


@_safe(_empty_outreach)
async def outreach(repo: Repo, now: dt.datetime | None = None, *, _ld_: _Data | None = None) -> dict:
    now, ld = _ld(repo, now, _ld_)
    ints, evs, contacts = await asyncio.gather(ld.interactions(), ld.events(), ld.contacts())
    out_w, in_w = [0] * WEEKS, [0] * WEEKS
    for i in ints:
        w = _week_index(now, parse_ts(i["at"]))
        if w is not None and w < WEEKS:
            (out_w if i["direction"] == "out" else in_w)[w] += 1
    overall = _reply_stats(ints, lambda i: "all")
    o = overall[0] if overall else {"contacted": 0, "replied": 0, "pct": None}
    by_type = _reply_stats(ints, lambda i: i["ctype"] or "other")
    by_channel = _reply_stats(ints, lambda i: i["channel"])
    booked, done = _stage_arrivals(evs, now, "call_booked"), _stage_arrivals(evs, now, "call_done")
    wk = [_pct(in_w[k], out_w[k]) for k in (0, 1)]
    cur_booked = sum(1 for c in contacts if c["stage"] == "call_booked")
    cur_done = sum(1 for c in contacts if c["stage"] == "call_done")
    ob = delta(out_w[0], out_w[1])
    if out_w[0] == out_w[1] == 0:
        why = "No outbound touches in the last two weeks - the pipeline of conversations is not being fed."
    elif ob["direction"] == "down":
        why = f"Outbound is down {abs(ob['pct'] or 0)}% vs last week; fewer touches now means fewer replies in 1-2 weeks."
    elif ob["direction"] == "up":
        why = f"Outbound is up {ob['pct']}% vs last week" + (f"; reply rate {o['pct']}% overall." if o["pct"] is not None else ".")
    else:
        why = "Outbound steady vs last week."
    return {"outbound": ob, "inbound": delta(in_w[0], in_w[1]),
            "reply_rate": {"overall_pct": o["pct"], "contacted": o["contacted"], "replied": o["replied"],
                           "by_type": by_type, "by_channel": by_channel},
            "weekly_reply_pct": delta(wk[0], wk[1], unit="%"),
            "calls_booked": delta(booked[0], booked[1]), "calls_done": delta(done[0], done[1]),
            "calls_current": {"booked": cur_booked, "done": cur_done}, "why": why}


# ----------------------------------------------------------------------------- 4. going cold

def _empty_cold() -> dict:
    return {"threshold_days": COLD_DAYS, "count": 0, "items": [], "why": "No contacts are going cold."}


@_safe(_empty_cold)
async def going_cold(repo: Repo, now: dt.datetime | None = None, limit: int = 15, *, _ld_: _Data | None = None) -> dict:
    now, ld = _ld(repo, now, _ld_)
    contacts = await ld.contacts()
    items = []
    for c in contacts:
        if c["stage"] not in COLD_STAGES:
            continue
        t = parse_ts(c["last_touch_at"])
        days = (now - t).total_seconds() / 86400 if t else None
        if days is not None and days <= COLD_DAYS:
            continue
        items.append({"contact_id": c["id"], "name": c["name"], "company": c["company"], "type": c["type"],
                      "stage": c["stage"], "warmth": c["warmth"], "last_touch_at": iso(c["last_touch_at"]),
                      "days_since": None if days is None else int(days),
                      "next_action": c["next_action"],
                      "why": (f"{c['warmth']} contact in '{c['stage']}', " +
                              ("never touched" if days is None else f"silent for {int(days)} days") + ".")})
    items.sort(key=lambda x: (WARMTH_RANK.get(x["warmth"], 3), -(10**6 if x["days_since"] is None else x["days_since"]),
                              x["contact_id"]))
    hot = sum(1 for x in items if x["warmth"] == "hot")
    why = (f"{len(items)} contact(s) have gone quiet for >{COLD_DAYS}d ({hot} hot)." if items
           else "No contacts are going cold.")
    return {"threshold_days": COLD_DAYS, "count": len(items), "items": items[:limit], "why": why}


# ----------------------------------------------------------------------------- 5. at-risk deadlines

def _empty_deadlines() -> dict:
    return {"window_days": DEADLINE_DAYS, "count": 0, "no_package_count": 0, "items": [],
            "why": "No deadlines in the next 7 days."}


@_safe(_empty_deadlines)
async def deadline_risks(repo: Repo, now: dt.datetime | None = None, *, _ld_: _Data | None = None) -> dict:
    now, ld = _ld(repo, now, _ld_)
    jobs = await ld.jobs()
    today = now.date()
    items = []
    for j in jobs:
        if not j["deadline"] or j["status"] in DONE_JOB:
            continue
        try:
            dl = dt.date.fromisoformat(str(j["deadline"])[:10])
        except ValueError:
            continue
        left = (dl - today).days
        if left > DEADLINE_DAYS or left < -OVERDUE_GRACE_DAYS:
            continue
        no_pkg = not (j["package_path"] or "").strip()
        sev = "critical" if left <= 2 or (no_pkg and left <= 4) else "high" if no_pkg else "watch"
        bits = [f"overdue by {-left}d" if left < 0 else "due today" if left == 0 else f"due in {left}d",
                "no package yet" if no_pkg else "package ready", f"status {j['status']}"]
        items.append({"job_id": j["id"], "title": j["title"], "company": j["company"], "deadline": str(j["deadline"])[:10],
                      "days_left": left, "status": j["status"], "fit_score": j["fit_score"], "no_package": no_pkg,
                      "overdue": left < 0, "severity": sev, "why": ", ".join(bits) + "."})
    items.sort(key=lambda x: (x["days_left"], not x["no_package"], x["job_id"]))
    npk = sum(1 for x in items if x["no_package"])
    why = (f"{len(items)} deadline(s) within {DEADLINE_DAYS}d, {npk} without an application package."
           if items else "No deadlines in the next 7 days.")
    return {"window_days": DEADLINE_DAYS, "count": len(items), "no_package_count": npk, "items": items, "why": why}


# ----------------------------------------------------------------------------- 6. agent throughput

def _is_failed_run(r: dict) -> bool:
    return (str(r.get("status") or "").lower() in FAILED_RUN) or (str(r.get("outcome") or "").lower() in FAILED_RUN)


def _lane_rows(tasks: list[dict], runs: list[dict], events: list[dict], now: dt.datetime,
               profiles: list[str], labels: dict[str, str]) -> list[dict]:
    w0, w1 = now - WEEK, now - WEEK * 2
    seen = list(dict.fromkeys(profiles + [t["assignee"] for t in tasks if t["assignee"]]))
    rows = []
    for p in seen:
        done0 = done1 = running = blocked = todo = 0
        for t in tasks:
            if t["assignee"] != p:
                continue
            st = str(t["status"] or "").lower()
            if st in ("done", "completed"):
                c = _from_epoch(t["completed_at"])
                if c and w0 < c <= now:
                    done0 += 1
                elif c and w1 < c <= w0:
                    done1 += 1
            elif st == "running":
                running += 1
            elif st == "blocked":
                blocked += 1
            else:
                todo += 1
        f0 = f1 = 0
        for r in runs:
            if (r.get("assignee") or r.get("profile")) != p or not _is_failed_run(r):
                continue
            e = _from_epoch(r["ended_at"]) or _from_epoch(r["started_at"])
            if e and w0 < e <= now:
                f0 += 1
            elif e and w1 < e <= w0:
                f1 += 1
        ev0 = sum(1 for e in events if e["actor"] == p and w0 < (parse_ts(e["at"]) or w1) <= now)
        ev1 = sum(1 for e in events if e["actor"] == p and w1 < (parse_ts(e["at"]) or w1) <= w0)
        why = (f"{blocked} blocked card(s) waiting on a human." if blocked else
               f"{f0} failed run(s) this week." if f0 else "Healthy." if (done0 or running) else "Idle this week.")
        rows.append({"profile": p, "label": labels.get(p, p), "done_7d": delta(done0, done1), "running": running,
                     "blocked": blocked, "queued": todo, "failed_runs_7d": delta(f0, f1), "db_events": delta(ev0, ev1),
                     "why": why})
    return rows


def _empty_throughput() -> dict:
    return {"lanes": [], "actors": [], "totals": {"done_7d": delta(0, 0), "failed_runs_7d": delta(0, 0), "blocked": 0,
                                                    "running": 0}, "why": "No agent activity recorded."}


def _lanes_meta() -> tuple[list[str], dict[str, str]]:
    from .settings import load_lanes
    ls = load_lanes()["lanes"]
    return [lane["profile"] for lane in ls], {lane["profile"]: lane["label"] for lane in ls}


@_safe(_empty_throughput)
async def agent_throughput(repo: Repo, now: dt.datetime | None = None, *, _ld_: _Data | None = None) -> dict:
    now, ld = _ld(repo, now, _ld_)
    tasks, runs = await asyncio.gather(ld.tasks(), ld.runs())
    try:
        evs = await ld.events()
    except (CareerDBMissing, aiosqlite.Error):
        evs = []
    profiles, labels = _lanes_meta()
    lanes = _lane_rows(tasks, runs, evs, now, profiles, labels)
    w0, w1 = now - WEEK, now - WEEK * 2
    actors: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for e in evs:
        if e["actor"] in NON_AGENT_ACTORS:
            continue
        t = parse_ts(e["at"])
        if t and w0 < t <= now:
            actors[e["actor"]][0] += 1
        elif t and w1 < t <= w0:
            actors[e["actor"]][1] += 1
    arows = [{"actor": a, **delta(v[0], v[1])} for a, v in sorted(actors.items(), key=lambda kv: (-kv[1][0], kv[0]))]
    d0 = sum(r["done_7d"]["current"] for r in lanes)
    d1 = sum(r["done_7d"]["previous"] for r in lanes)
    f0 = sum(r["failed_runs_7d"]["current"] for r in lanes)
    f1 = sum(r["failed_runs_7d"]["previous"] for r in lanes)
    blocked = sum(r["blocked"] for r in lanes)
    totals = {"done_7d": delta(d0, d1), "failed_runs_7d": delta(f0, f1), "blocked": blocked,
              "running": sum(r["running"] for r in lanes)}
    why = (f"Agents closed {d0} card(s) this week ({'+' if d0 >= d1 else ''}{d0 - d1} vs last); "
           f"{blocked} blocked, {f0} failed run(s).")
    return {"lanes": lanes, "actors": arows, "totals": totals, "why": why}


# ----------------------------------------------------------------------------- lane (Ops page)

def _empty_lane(profile: str) -> dict:
    return {"profile": profile, "label": profile, "throughput": None, "stuck": [], "stuck_count": 0,
            "why": "No data for this lane."}


async def lane_intel(repo: Repo, profile: str, now: dt.datetime | None = None, *, _ld_: _Data | None = None) -> dict:
    """Throughput + stuck items for one Ops lane (blocked cards, long-running cards, aged queue, failed runs)."""
    now, ld = _ld(repo, now, _ld_)
    try:
        tasks, runs, blocked_at = await asyncio.gather(ld.tasks(), ld.runs(), ld.blocked_at())
        try:
            evs = await ld.events()
        except (CareerDBMissing, aiosqlite.Error):
            evs = []
    except Exception:
        return _empty_lane(profile)
    profiles, labels = _lanes_meta()
    rows = _lane_rows(tasks, runs, evs, now, [profile], labels)
    row = rows[0] if rows else None
    stuck = []
    for t in tasks:
        if t["assignee"] != profile:
            continue
        st = str(t["status"] or "").lower()
        if st == "blocked":
            since = blocked_at.get(t["id"]) or _from_epoch(t["started_at"]) or _from_epoch(t["created_at"])
            age = (now - since).total_seconds() / 3600 if since else None
            stuck.append({"kind": "blocked", "id": t["id"], "title": t["title"], "age_hours": None if age is None else _round1(age),
                          "reason": t.get("last_failure_error") or t.get("block_kind") or "blocked", "url": f"/ops/task/{t['id']}"})
        elif st == "running":
            since = _from_epoch(t["started_at"])
            age = (now - since).total_seconds() / 3600 if since else None
            if age is not None and age > 6:
                stuck.append({"kind": "running_long", "id": t["id"], "title": t["title"], "age_hours": _round1(age),
                              "reason": f"running {age:.0f}h without finishing", "url": f"/ops/task/{t['id']}"})
        elif st not in ("done", "completed"):
            since = _from_epoch(t["created_at"])
            age = (now - since).total_seconds() / 3600 if since else None
            if age is not None and age > 72:
                stuck.append({"kind": "queued_long", "id": t["id"], "title": t["title"], "age_hours": _round1(age),
                              "reason": f"queued {age / 24:.0f}d, never started", "url": f"/ops/task/{t['id']}"})
    for r in runs:
        if (r.get("assignee") or r.get("profile")) == profile and _is_failed_run(r):
            e = _from_epoch(r["ended_at"]) or _from_epoch(r["started_at"])
            if e and now - WEEK < e <= now:
                stuck.append({"kind": "failed_run", "id": r["task_id"], "title": r.get("title") or r["task_id"],
                              "age_hours": _round1((now - e).total_seconds() / 3600),
                              "reason": (r.get("error") or r.get("outcome") or "run failed")[:160],
                              "url": f"/ops/task/{r['task_id']}"})
    order = {"blocked": 0, "failed_run": 1, "running_long": 2, "queued_long": 3}
    stuck.sort(key=lambda x: (order[x["kind"]], -(x["age_hours"] or 0), str(x["id"])))
    why = (f"{len(stuck)} item(s) need attention in this lane." if stuck else "Nothing stuck in this lane.")
    return {"profile": profile, "label": labels.get(profile, profile), "throughput": row, "stuck": stuck,
            "stuck_count": len(stuck), "why": why}


# ----------------------------------------------------------------------------- 9. weekly series

def _empty_series() -> dict:
    z = delta(0, 0)
    return {k: {"series": [0] * WEEKS, **z} for k in ("outreach", "replies", "applications", "new_jobs", "new_high_fit")} | {"weeks": WEEKS}


@_safe(_empty_series)
async def weekly_series(repo: Repo, now: dt.datetime | None = None, *, _ld_: _Data | None = None) -> dict:
    """8 weekly buckets, oldest first (last element = trailing 7 days)."""
    now, ld = _ld(repo, now, _ld_)
    ints, jobs, jevs = await asyncio.gather(ld.interactions(), ld.jobs(), ld.job_events())
    s = {k: [0] * WEEKS for k in ("outreach", "replies", "applications", "new_jobs", "new_high_fit")}

    def add(key: str, t: dt.datetime | None) -> None:
        w = _week_index(now, t)
        if w is not None and w < WEEKS:
            s[key][w] += 1

    for i in ints:
        add("outreach" if i["direction"] == "out" else "replies", parse_ts(i["at"]))
    for j in jobs:
        add("new_jobs", parse_ts(j["created_at"]))
        if (j["fit_score"] or 0) >= 70:
            add("new_high_fit", parse_ts(j["created_at"]))
    tls = job_timelines(jobs, jevs)
    for j in jobs:
        first = next((t for t, st in tls.get(j["id"], []) if st == "applied"), None) or parse_ts(j["applied_at"])
        if first:
            add("applications", first)
    out: dict[str, Any] = {}
    for k, v in s.items():
        out[k] = {"series": v[::-1], **delta(v[0], v[1])}
    out["weeks"] = WEEKS
    return out


# ----------------------------------------------------------------------------- 7. signals

def _entity(kind: str, eid: Any, label: str | None = None) -> dict:
    urls = {"job": "/jobs/", "contact": "/contacts/", "task": "/ops/task/", "company": "/companies/"}
    return {"type": kind, "id": eid, "label": label, "url": urls[kind] + str(eid) if kind in urls else None}


def _job_label(jobs: dict[int, dict], jid: Any) -> str | None:
    j = jobs.get(jid)
    return f"{j['company']} - {j['title']}" if j else None


def _score_event(e: dict, d: dict, jobs: dict[int, dict], contacts: dict[int, dict], ints: dict[int, dict]):
    """-> (score, reason, summary, entity) or None to skip."""
    ent, act, eid = e["entity"], e["action"], e["entity_id"]
    if ent == "job":
        label = _job_label(jobs, eid)
        if act == "update":
            _, new = _is_status(d)
            if new == "offer":
                return SCORE_OFFER, "Offer received", f"Offer: {label}", _entity("job", eid, label)
            if new == "interviewing":
                return SCORE_INTERVIEW, "Interview stage reached", f"Interviewing: {label}", _entity("job", eid, label)
            if new == "rejected":
                return SCORE_REJECTED, "Rejection - close the loop and learn", f"Rejected: {label}", _entity("job", eid, label)
            if new == "applied":
                return SCORE_APPLIED, "Application submitted", f"Applied: {label}", _entity("job", eid, label)
            if new == "ready_to_submit":
                return SCORE_APPROVAL, "Ready for you to submit", f"Ready to submit: {label}", _entity("job", eid, label)
            if new == "awaiting_approval":
                return SCORE_APPROVAL, "Waiting on your approval", f"Needs approval: {label}", _entity("job", eid, label)
            if new:
                return 30, f"Status change to {new}", f"{label}: {new}", _entity("job", eid, label)
            return 15, "Job field changed", f"Updated {label}", _entity("job", eid, label)
        if act == "create":
            fit = (jobs.get(eid) or {}).get("fit_score")
            if fit is not None and fit >= 85:
                return SCORE_HIGHFIT, f"New high-fit job (fit {fit})", f"New: {label}", _entity("job", eid, label)
            return 20, "New job found", f"New: {label}", _entity("job", eid, label)
        return 10, "Note added", f"Note on {label}", _entity("job", eid, label)
    if ent == "interaction" and act == "create":
        cid = d.get("contact_id")
        c = contacts.get(cid)
        name = c["name"] if c else f"contact {cid}"
        if d.get("direction") == "in":
            return SCORE_REPLY, "Reply received", f"{name} replied ({d.get('channel', '')})".replace(" ()", ""), _entity("contact", cid, name)
        return 12, "Outbound touch logged", f"Contacted {name}", _entity("contact", cid, name)
    if ent == "contact":
        c = contacts.get(eid)
        name = c["name"] if c else f"contact {eid}"
        if act == "update":
            v = d.get("stage")
            if isinstance(v, list) and len(v) == 2:
                if v[1] in ("call_booked", "call_done"):
                    return SCORE_CALL, f"Call {v[1].split('_')[1]}", f"{name}: {v[1].replace('_', ' ')}", _entity("contact", eid, name)
                if v[1] == "replied":
                    return 40, "Contact replied", f"{name} replied", _entity("contact", eid, name)
                return 25, f"Stage {v[0]} -> {v[1]}", f"{name}: {v[1]}", _entity("contact", eid, name)
            return 8, "Contact updated", f"Updated {name}", _entity("contact", eid, name)
        if act == "create":
            return 14, "New contact", f"Added {name}", _entity("contact", eid, name)
    if ent == "draft" and act == "create":
        cid = d.get("contact_id")
        name = (contacts.get(cid) or {}).get("name", f"contact {cid}")
        return 35, "Draft ready for review", f"Draft for {name}", _entity("contact", cid, name)
    return None


@_safe(lambda: [])
async def signals(repo: Repo, now: dt.datetime | None = None, since: dt.datetime | None = None, n: int = 6,
                  *, _ld_: _Data | None = None, _deadlines: dict | None = None) -> list[dict]:
    """Top-n most important changes since `since` (default now-24h), ranked by a transparent score."""
    now, ld = _ld(repo, now, _ld_)
    since = since or now - dt.timedelta(hours=24)
    jobs, contacts, evs, tasks, runs, blocked_at = await asyncio.gather(
        ld.jobs(), ld.contacts(), ld.events(), ld.tasks(), ld.runs(), ld.blocked_at())
    jmap, cmap = {j["id"]: j for j in jobs}, {c["id"]: c for c in contacts}
    cands: list[dict] = []
    for e in evs:
        t = parse_ts(e["at"])
        if not t or t <= since or t > now or e["actor"] in HUMAN_ACTORS:
            continue
        r = _score_event(e, jload(e["detail"]), jmap, cmap, {})
        if r:
            score, reason, summary, entity = r
            cands.append({"score": score, "reason": reason, "kind": f"{e['entity']}.{e['action']}", "at": iso(e["at"]),
                          "_t": t, "actor": e["actor"], "summary": summary, "entity": entity})
    for t in tasks:
        if str(t["status"]).lower() == "blocked":
            b = blocked_at.get(t["id"]) or _from_epoch(t["started_at"])
            if b and since < b <= now:
                cands.append({"score": SCORE_BLOCKED, "reason": "Agent card blocked - needs a human", "kind": "task.blocked",
                              "at": iso(b), "_t": b, "actor": t["assignee"], "summary": f"Blocked: {t['title']}",
                              "entity": _entity("task", t["id"], t["title"])})
    for r in runs:
        e = _from_epoch(r["ended_at"])
        if e and since < e <= now and _is_failed_run(r):
            cands.append({"score": SCORE_FAILED_RUN, "reason": "Agent run failed", "kind": "task.failed_run", "at": iso(e),
                          "_t": e, "actor": r.get("assignee") or r.get("profile"),
                          "summary": f"Run failed: {r.get('title') or r['task_id']}",
                          "entity": _entity("task", r["task_id"], r.get("title"))})
    dl = _deadlines or await deadline_risks(repo, now, _ld_=ld)
    for x in dl["items"]:
        if x["severity"] == "critical":
            cands.append({"score": SCORE_DEADLINE, "reason": "Deadline at risk", "kind": "job.deadline", "at": _ts(now),
                          "_t": now, "actor": None, "summary": f"{x['company']} - {x['title']}: {x['why']}",
                          "entity": _entity("job", x["job_id"], f"{x['company']} - {x['title']}")})
    # one signal per entity: keep the highest score (then newest)
    cands.sort(key=lambda c: (-c["score"], -c["_t"].timestamp(), c["entity"]["type"], str(c["entity"]["id"])))
    seen, out = set(), []
    for c in cands:
        key = (c["entity"]["type"], c["entity"]["id"])
        if key in seen:
            continue
        seen.add(key)
        c.pop("_t")
        out.append(c)
        if len(out) >= n:
            break
    return out


# ----------------------------------------------------------------------------- 8. next best actions

ACTION_RANK = {"submit_application": 0, "approve_application": 0, "reply": 1, "approve_draft": 2, "unblock": 3, "finish_package": 4,
               "follow_up": 5, "reconnect": 6}


def _empty_actions() -> list:
    return []


@_safe(_empty_actions)
async def next_best_actions(repo: Repo, now: dt.datetime | None = None, limit: int = 7, *, _ld_: _Data | None = None,
                            _deadlines: dict | None = None, _cold: dict | None = None) -> list[dict]:
    """Ranked, deduplicated (one action per target entity), deterministic list of concrete actions for the operator."""
    now, ld = _ld(repo, now, _ld_)
    jobs, contacts, drafts, ints, tasks, blocked_at = await asyncio.gather(
        ld.jobs(), ld.contacts(), ld.drafts(), ld.interactions(), ld.tasks(), ld.blocked_at())
    dl = _deadlines or await deadline_risks(repo, now, _ld_=ld)
    cold = _cold or await going_cold(repo, now, limit=50, _ld_=ld)
    cmap = {c["id"]: c for c in contacts}
    today = now.date().isoformat()
    cands: list[dict] = []

    def add(kind, score, title, reason, etype, eid):
        cands.append({"kind": kind, "score": score, "title": title, "reason": reason,
                      "target": _entity(etype, eid, title), "_k": (etype, str(eid))})

    for j in jobs:
        if j["status"] == "ready_to_submit":
            fit = j["fit_score"]
            add("submit_application", 92 + (fit or 0) // 20, f"Submit application: {j['company']} - {j['title']}",
                "Package and fill plan are ready; open the form, fill and submit it yourself"
                + (f"; fit {fit}." if fit is not None else "."), "job", j["id"])
        if j["status"] == "awaiting_approval":
            fit = j["fit_score"]
            add("approve_application", 90 + (fit or 0) // 20, f"Approve application: {j['company']} - {j['title']}",
                "Package is finished and the agent is waiting for your go-ahead" + (f"; fit {fit}." if fit is not None else "."),
                "job", j["id"])
    last: dict[int, dict] = {}
    for i in ints:
        last[i["contact_id"]] = i  # ordered by at, id
    for cid, i in last.items():
        c, t = cmap.get(cid), parse_ts(i["at"])
        if c and i["direction"] == "in" and t and 0 <= (now - t).days <= 14 and c["stage"] != "dormant":
            days = (now - t).days
            add("reply", 85 + (5 if c["warmth"] == "hot" else 0), f"Reply to {c['name']}",
                f"{c['warmth']} contact wrote back {'today' if days == 0 else f'{days}d ago'} ({i['channel']}) and you have not answered.", "contact", cid)
    for d in drafts:
        if d["contact_id"]:
            add("approve_draft", 80, f"Review draft for {d['contact'] or 'contact'}",
                f"{d['kind']} draft '{d['subject'] or 'untitled'}' is waiting for approval.", "contact", d["contact_id"])
    for t in tasks:
        if str(t["status"]).lower() == "blocked":
            b = blocked_at.get(t["id"]) or _from_epoch(t["started_at"]) or _from_epoch(t["created_at"])
            age = int((now - b).total_seconds() // 86400) if b else 0
            add("unblock", 72 + min(age, 8), f"Unblock: {t['title']}",
                f"{t['assignee']} is stuck for {age}d: {t.get('last_failure_error') or t.get('block_kind') or 'needs input'}.",
                "task", t["id"])
    for x in dl["items"]:
        base = 88 if x["severity"] == "critical" else 76 if x["severity"] == "high" else 66
        what = "Finish application package" if x["no_package"] else "Submit application"
        add("finish_package", base, f"{what}: {x['company']} - {x['title']}", x["why"].capitalize(), "job", x["job_id"])
    for c in contacts:
        nad = c["next_action_date"]
        if nad and nad <= today and c["warmth"] in ("hot", "warm") and c["stage"] != "dormant":
            over = (now.date() - dt.date.fromisoformat(nad[:10])).days
            add("follow_up", (70 if c["warmth"] == "hot" else 60) + min(max(over, 0), 10),
                f"Follow up with {c['name']}",
                f"{c['warmth']} contact, next action '{c['next_action'] or 'follow up'}' " +
                ("due today." if over <= 0 else f"overdue by {over}d."), "contact", c["id"])
    for x in cold["items"]:
        if x["warmth"] in ("hot", "warm"):
            add("reconnect", 50 if x["warmth"] == "hot" else 40, f"Re-engage {x['name']}", x["why"], "contact", x["contact_id"])
    cands.sort(key=lambda c: (-c["score"], ACTION_RANK[c["kind"]], c["_k"]))
    merged: dict[tuple, dict] = {}
    for c in cands:
        k = c["_k"]
        if k in merged:
            merged[k]["also"].append(c["title"])
        else:
            c["also"] = []
            merged[k] = c
    out = []
    for rank, c in enumerate(list(merged.values())[:limit], start=1):
        c.pop("_k")
        c["rank"] = rank
        out.append(c)
    return out


# ----------------------------------------------------------------------------- aggregator

async def overview_intel(repo: Repo, now: dt.datetime | None = None, *, signal_hours: int = 24, signal_n: int = 6) -> dict:
    """All metrics, gathered concurrently (they share one loader so each table is read once)."""
    n = _now(now)
    ld = _Data(repo, n)
    f, v, o, c, d, t, s = await asyncio.gather(
        funnel(repo, n, _ld_=ld), velocity(repo, n, _ld_=ld), outreach(repo, n, _ld_=ld), going_cold(repo, n, _ld_=ld),
        deadline_risks(repo, n, _ld_=ld), agent_throughput(repo, n, _ld_=ld), weekly_series(repo, n, _ld_=ld))
    sig, nba = await asyncio.gather(
        signals(repo, n, n - dt.timedelta(hours=signal_hours), signal_n, _ld_=ld, _deadlines=d),
        next_best_actions(repo, n, _ld_=ld, _deadlines=d, _cold=c))
    return {"generated_at": _ts(n), "funnel": f, "velocity": v, "outreach": o, "cold": c, "deadlines": d,
            "throughput": t, "series": s, "signals": sig, "actions": nba,
            "empty": not repo.career_ok() or f["total"] == 0}
