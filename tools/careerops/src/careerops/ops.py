"""Ops view: Kanban lanes (from a snapshot kanban.db), cron status, quota governor."""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from .db import Repo
from .queries import iso, parse_ts, qs, summarize_event
from .settings import Settings, load_lanes

_json_cache: dict[str, tuple[int, object]] = {}
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
CRON_FIELDS = ("name", "schedule_display", "enabled", "paused_at", "last_run_at", "last_status", "last_error",
               "next_run_at", "failure_streak")


def _read_json_cached(path: Path) -> object | None:
    """Parse a JSON file; cached by mtime_ns (the snapshot service replaces files atomically)."""
    try:
        m = path.stat().st_mtime_ns
    except OSError:
        _json_cache.pop(str(path), None)
        return None
    hit = _json_cache.get(str(path))
    if hit and hit[0] == m:
        return hit[1]
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    _json_cache[str(path)] = (m, value)
    return value


def cron_jobs(s: Settings, profile: str) -> list[dict]:
    if not PROFILE_RE.match(profile):
        return []
    data = _read_json_cached(s.hermes_home / "profiles" / profile / "cron" / "jobs.json")
    jobs = data.get("jobs") if isinstance(data, dict) else None
    out = []
    for j in jobs or []:
        if isinstance(j, dict):
            item = {k: j.get(k) for k in CRON_FIELDS}
            item["last_run_at"], item["next_run_at"] = iso(item["last_run_at"]), iso(item["next_run_at"])
            item["failing"] = bool(item["failure_streak"]) or (item["last_status"] not in (None, "ok", "success", "completed"))
            out.append(item)
    return out


def governor(s: Settings) -> dict:
    data = _read_json_cached(s.hermes_home / "company" / "state" / "quota-governor.json")
    if not isinstance(data, dict) or "level" not in data:
        return {"known": False, "level": None, "pinned": None}
    return {"known": True, "level": data.get("level"), "pinned": data.get("pinned")}


HEALTH_STALE_SECS = 30 * 60   # the producer runs every 10 min; older than this the panel says so
_HEALTH_TONE = {"ok": "positive", "warn": "warning", "crit": "negative", "unknown": "neutral"}
_HEALTH_ORDER = {"crit": 0, "warn": 1, "unknown": 2, "ok": 3}


def health(s: Settings, now: float | None = None) -> dict:
    """Ops health document from the snapshot (written by tools/ops-health/health.py, copied by the snapshotter).
    Never reads outside the snapshot dir. {known, overall, age_secs, stale, counts, signals: [{id,status,reason,tone}]}."""
    data = _read_json_cached(s.hermes_home / "company" / "state" / "ops-health.json")
    if not isinstance(data, dict) or not isinstance(data.get("signals"), list):
        return {"known": False, "overall": "unknown", "tone": "neutral", "age_secs": None, "stale": True, "counts": {}, "signals": []}
    sigs = []
    for x in data["signals"]:
        if isinstance(x, dict) and x.get("id"):
            st = x.get("status") if x.get("status") in _HEALTH_TONE else "unknown"
            sigs.append({"id": str(x["id"])[:80], "status": st, "tone": _HEALTH_TONE[st], "reason": str(x.get("reason") or "")[:240]})
    sigs.sort(key=lambda x: (_HEALTH_ORDER[x["status"]], x["id"]))
    try:
        age = max(0, int((time.time() if now is None else now) - float(data.get("generated_at"))))
    except (TypeError, ValueError):
        age = None
    overall = data.get("overall") if data.get("overall") in _HEALTH_TONE else "unknown"
    counts = {k: sum(1 for x in sigs if x["status"] == k) for k in ("crit", "warn", "unknown", "ok")}
    return {"known": True, "overall": overall, "tone": _HEALTH_TONE[overall], "age_secs": age,
            "stale": age is None or age > HEALTH_STALE_SECS, "counts": counts, "signals": sigs}


def lanes_config() -> list[dict]:
    cfg = load_lanes()
    guild = cfg["guild_id"]
    lanes = []
    for lane in cfg["lanes"]:
        chans = [{**c, "url": f"https://discord.com/channels/{guild}/{c['id']}"} for c in lane["channels"]]
        lanes.append({**lane, "channels": chans})
    return lanes


def lane_by_profile(profile: str) -> dict | None:
    return next((lane for lane in lanes_config() if lane["profile"] == profile), None)


def _group(status: str | None) -> str | None:
    st = (status or "").lower()
    if st in ("archived", "cancelled", "canceled"):
        return None
    if st == "running":
        return "running"
    if st == "blocked":
        return "blocked"
    if st in ("done", "completed"):
        return "done"
    return "todo"


TASK_COLS = ["id", "title", "assignee", "status", "priority", "created_at", "started_at", "completed_at",
             "current_run_id", "block_kind", "last_failure_error", "consecutive_failures"]


async def _tasks_for(repo: Repo, profile: str) -> list[dict]:
    cols = await repo.kanban_select("tasks", TASK_COLS)
    if not cols:
        return []
    return await repo.kanban(f"SELECT {cols} FROM tasks WHERE assignee=? ORDER BY created_at DESC LIMIT 200", [profile])


async def lane_data(repo: Repo, lane: dict) -> dict:
    profile = lane["profile"]
    tasks = await _tasks_for(repo, profile)
    now = time.time()
    groups: dict[str, list[dict]] = {"blocked": [], "running": [], "todo": [], "done": []}
    for t in tasks:
        g = _group(t["status"])
        if g is None:
            continue
        if g == "done" and (not t["completed_at"] or now - float(t["completed_at"]) > 86400):
            continue
        t["age"] = iso(t["created_at"])
        t["started"] = iso(t["started_at"])
        groups[g].append(t)
    ids = [t["id"] for g in groups.values() for t in g]
    comments: dict[str, dict] = {}
    runs: dict[int, dict] = {}
    if ids and await repo.kanban_cols("task_comments"):
        rows = await repo.kanban(
            f"SELECT task_id, author, body, created_at FROM task_comments WHERE id IN (SELECT MAX(id) FROM "
            f"task_comments WHERE task_id IN ({qs(len(ids))}) GROUP BY task_id)", ids)
        comments = {r["task_id"]: r for r in rows}
    run_ids = [t["current_run_id"] for g in groups.values() for t in g if t.get("current_run_id")]
    if run_ids and await repo.kanban_cols("task_runs"):
        rcols = await repo.kanban_select("task_runs", ["id", "status", "started_at", "ended_at", "error"])
        runs = {r["id"]: r for r in await repo.kanban(
            f"SELECT {rcols} FROM task_runs WHERE id IN ({qs(len(run_ids))})", run_ids)}
    for g in groups.values():
        for t in g:
            c = comments.get(t["id"])
            t["last_comment"] = ({"author": c["author"], "body": c["body"][:220], "at": iso(c["created_at"])} if c else None)
            r = runs.get(t.get("current_run_id"))
            t["run"] = ({"status": r["status"], "started": iso(r["started_at"])} if r else None)
            t["block_reason"] = t.get("last_failure_error") or t.get("block_kind") or (
                t["last_comment"]["body"] if t["last_comment"] and t["status"] == "blocked" else None)
    events = await repo.career("SELECT id, at, actor, entity, entity_id, action, detail FROM events WHERE actor=? "
                               "ORDER BY id DESC LIMIT 8", [profile])
    for e in events:
        e["summary"] = summarize_event(e)
    return {"lane": lane, "groups": groups, "events": events, "cron": cron_jobs(repo.s, profile),
            "counts": {k: len(v) for k, v in groups.items()}}


async def lane_summary(repo: Repo) -> dict:
    """Strip data for the Overview: blocked count, cron health, governor."""
    lanes = lanes_config()
    datas = await asyncio.gather(*[_tasks_for(repo, lane["profile"]) for lane in lanes])
    blocked = sum(1 for ts in datas for t in ts if _group(t["status"]) == "blocked")
    cron = []
    for lane in lanes:
        for j in cron_jobs(repo.s, lane["profile"]):
            cron.append({**j, "lane": lane["label"]})
    return {"blocked": blocked, "cron": cron, "governor": governor(repo.s)}


async def task_detail(repo: Repo, tid: str) -> dict | None:
    cols = await repo.kanban_select("tasks", ["id", "title", "body", "assignee", "status", "priority", "created_by",
                                              "created_at", "started_at", "completed_at", "result",
                                              "last_failure_error", "block_kind", "consecutive_failures"])
    if not cols:
        return None
    rows = await repo.kanban(f"SELECT {cols} FROM tasks WHERE id=?", [tid])
    if not rows:
        return None
    t = rows[0]
    ccols = await repo.kanban_select("task_comments", ["id", "author", "body", "created_at"])
    rcols = await repo.kanban_select("task_runs", ["id", "profile", "status", "outcome", "started_at", "ended_at",
                                                   "summary", "error"])
    acols = await repo.kanban_select("task_attachments", ["filename", "content_type", "size", "uploaded_by", "created_at"])
    comments, runs, atts, parents, children = await asyncio.gather(
        repo.kanban(f"SELECT {ccols} FROM task_comments WHERE task_id=? ORDER BY id", [tid]) if ccols else _none(),
        repo.kanban(f"SELECT {rcols} FROM task_runs WHERE task_id=? ORDER BY id DESC LIMIT 20", [tid]) if rcols else _none(),
        repo.kanban(f"SELECT {acols} FROM task_attachments WHERE task_id=? ORDER BY id", [tid]) if acols else _none(),
        repo.kanban("SELECT t.id, t.title FROM task_links l JOIN tasks t ON t.id=l.parent_id WHERE l.child_id=?", [tid]),
        repo.kanban("SELECT t.id, t.title FROM task_links l JOIN tasks t ON t.id=l.child_id WHERE l.parent_id=?", [tid]))
    for r in runs:
        a, b = parse_ts(r["started_at"]), parse_ts(r["ended_at"])
        r["duration"] = int((b - a).total_seconds()) if a and b else None
    return {"t": t, "comments": comments, "runs": runs, "attachments": atts, "parents": parents, "children": children}


async def _none() -> list:
    return []
