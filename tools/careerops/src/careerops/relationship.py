"""Relationship strength and keep-in-touch cadence. Pure functions plus two batch query helpers.

Strength (10-100): each interaction in the last 180 days weighs `base * 0.5 ** (age_days / 45)`;
base is 10 for call / coffee_chat / event, 6 for an inbound message, 3 for an outbound message, and 1 for an
outbound message that got no inbound reply within 14 days (only once those 14 days have passed).
`strength = 10 + 90 * (1 - exp(-sum / 12))`, +10 when the contact was introduced_by / referred_by someone
(an edge the operator can use), clamped to 10-100. Our own design, not a vendor formula (see design/wave8/research.md).
"""
from __future__ import annotations

import datetime as dt
import math
from typing import Any

from .db import Repo

HALF_LIFE_DAYS = 45.0
WINDOW_DAYS = 180
REPLY_WINDOW_DAYS = 14
MEETING_CHANNELS = ("call", "coffee_chat", "event")
CADENCE_BY_WARMTH = {"hot": 14, "warm": 30, "cold": 60}
DUE_SOON_DAYS = 3
BUCKETS = (("weak", 35), ("average", 65))


def _ts(v: Any) -> dt.datetime | None:
    if not v:
        return None
    try:
        d = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.UTC)


def _now(now: dt.datetime | None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.UTC)
    return now if now.tzinfo else now.replace(tzinfo=dt.UTC)


def strength(interactions: list[dict], links_to_operator: bool = False, now: dt.datetime | None = None) -> int:
    """Strength 10-100 from interaction dicts with `at`, `channel`, `direction`."""
    now = _now(now)
    items = [(t, i) for i in interactions if (t := _ts(i.get("at"))) is not None]
    replies = sorted(t for t, i in items if i.get("direction") == "in")
    total = 0.0
    for t, i in items:
        age = (now - t).total_seconds() / 86400
        if age > WINDOW_DAYS:
            continue
        age = max(age, 0.0)
        if i.get("channel") in MEETING_CHANNELS:
            base = 10.0
        elif i.get("direction") == "in":
            base = 6.0
        else:
            window_end = t + dt.timedelta(days=REPLY_WINDOW_DAYS)
            replied = any(t < r <= window_end for r in replies)
            base = 3.0 if replied or window_end > now else 1.0
        total += base * 0.5 ** (age / HALF_LIFE_DAYS)
    value = 10 + 90 * (1 - math.exp(-total / 12)) + (10 if links_to_operator else 0)
    return max(10, min(100, round(value)))


def bucket(s: int) -> str:
    for name, limit in BUCKETS:
        if s < limit:
            return name
    return "strong"


def cadence_days(c: dict) -> int:
    """Days between touches: the contact's own keep_in_touch_days, else by warmth (hot 14, warm 30, cold 60). 0 = never."""
    own = c.get("keep_in_touch_days")
    if own is not None:
        return int(own)
    return CADENCE_BY_WARMTH.get(c.get("warmth") or "cold", 60)


def _date(v: Any) -> dt.date | None:
    d = _ts(v)
    return d.date() if d else None


def cadence_status(c: dict, today: dt.date | dt.datetime | None = None) -> dict:
    """{"due": date|None, "days": int, "ratio": float, "tone", "text"}.
    `days` = days until due (negative = overdue); `ratio` = days since last touch / cadence (sort descending)."""
    if isinstance(today, dt.datetime):
        today = today.date()
    today = today or dt.datetime.now(dt.UTC).date()
    cad = cadence_days(c)
    if cad == 0:
        return {"due": None, "days": 0, "ratio": 0.0, "tone": "neutral", "text": "no reminder"}
    last = _date(c.get("last_touch_at"))
    if last is None or c.get("stage") == "identified":
        return {"due": None, "days": 0, "ratio": 0.0, "tone": "neutral", "text": "never contacted"}
    due = last + dt.timedelta(days=cad)
    left = (due - today).days
    ratio = round(max((today - last).days, 0) / cad, 2)
    if left < 0:
        tone, text = "negative", f"overdue {-left}d"
    elif left == 0:
        tone, text = "warning", "due today"
    elif left <= DUE_SOON_DAYS:
        tone, text = "warning", f"due in {left}d"
    else:
        tone, text = "positive", f"due in {left}d"
    return {"due": due, "days": left, "ratio": ratio, "tone": tone, "text": text}


def _qs(n: int) -> str:
    return ",".join("?" * n)


async def strengths(repo: Repo, ids: list[int] | set[int]) -> dict[int, int]:
    """{contact_id: strength} for every id (10 when there is no history). Two queries total, no per-contact loop."""
    ids = sorted({int(i) for i in ids})
    if not ids:
        return {}
    since = (dt.datetime.now(dt.UTC) - dt.timedelta(days=WINDOW_DAYS + REPLY_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    marks = _qs(len(ids))
    inter = await repo.career(f"SELECT contact_id, at, channel, direction FROM interactions "
                              f"WHERE contact_id IN ({marks}) AND at >= ?", [*ids, since])
    try:
        links = await repo.career(f"SELECT DISTINCT a_id FROM contact_links WHERE kind IN ('introduced_by','referred_by') "
                                  f"AND a_id IN ({marks})", ids)
    except Exception:  # noqa: BLE001 - table absent on a pre-migration database
        links = []
    by: dict[int, list[dict]] = {}
    for r in inter:
        by.setdefault(r["contact_id"], []).append(r)
    linked = {r["a_id"] for r in links}
    now = dt.datetime.now(dt.UTC)
    return {i: strength(by.get(i, []), i in linked, now) for i in ids}


async def monthly_touches(repo: Repo, cid: int, months: int = 12) -> list[int]:
    """Interaction counts per calendar month, oldest first, ending with the current month (length = months)."""
    today = dt.datetime.now(dt.UTC).date()
    keys = []
    y, m = today.year, today.month
    for _ in range(months):
        keys.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    keys.reverse()
    rows = await repo.career("SELECT substr(at, 1, 7) ym, COUNT(*) n FROM interactions WHERE contact_id=? AND substr(at, 1, 7) >= ? "
                             "GROUP BY ym", [cid, keys[0]])
    counts = {r["ym"]: r["n"] for r in rows}
    return [counts.get(k, 0) for k in keys]
