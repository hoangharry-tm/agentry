"""Relationship strength, buckets, cadence, batch helpers."""
from __future__ import annotations

import datetime as dt

import pytest

from careerops import relationship as rel
from careerops.db import Repo

NOW = dt.datetime(2026, 11, 25, 12, 0, tzinfo=dt.UTC)


def ago(days: float) -> str:
    return (NOW - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_strength_floor_and_empty():
    assert rel.strength([], now=NOW) == 10
    assert rel.strength([], links_to_operator=True, now=NOW) == 20
    assert rel.strength([{"at": ago(400), "channel": "call", "direction": "out"}], now=NOW) == 10  # outside 180 days


def test_strength_weights_and_decay():
    call_now = rel.strength([{"at": ago(0), "channel": "call", "direction": "out"}], now=NOW)
    call_old = rel.strength([{"at": ago(45), "channel": "call", "direction": "out"}], now=NOW)
    assert call_now == round(10 + 90 * (1 - 2.718281828 ** (-10 / 12)))  # 61
    assert call_old < call_now and call_old == round(10 + 90 * (1 - 2.718281828 ** (-5 / 12)))  # half life 45 days
    inbound = rel.strength([{"at": ago(0), "channel": "email", "direction": "in"}], now=NOW)
    outbound_recent = rel.strength([{"at": ago(1), "channel": "email", "direction": "out"}], now=NOW)
    assert call_now > inbound > outbound_recent > 10


def test_unanswered_outbound_weighs_one():
    silent = [{"at": ago(30), "channel": "email", "direction": "out"}]
    answered = [*silent, {"at": ago(25), "channel": "email", "direction": "in"}]
    only_out = rel.strength(silent, now=NOW)
    base1 = round(10 + 90 * (1 - 2.718281828 ** (-(1 * 0.5 ** (30 / 45)) / 12)))
    assert only_out == base1
    assert rel.strength(answered, now=NOW) > only_out
    # a message sent 3 days ago is still waiting for a reply, so it keeps its base weight of 3
    fresh = rel.strength([{"at": ago(3), "channel": "email", "direction": "out"}], now=NOW)
    expected = round(10 + 90 * (1 - 2.718281828 ** (-(3 * 0.5 ** (3 / 45)) / 12)))
    assert fresh == expected


def test_strength_saturates_and_clamps():
    many = [{"at": ago(d), "channel": "call", "direction": "out"} for d in range(0, 40, 2)]
    assert rel.strength(many, links_to_operator=True, now=NOW) == 100
    assert rel.strength(many, now=NOW) <= 100


def test_strength_ignores_unparseable_timestamps_and_accepts_dates():
    assert rel.strength([{"at": "nonsense", "channel": "call", "direction": "out"}], now=NOW) == 10
    assert rel.strength([{"at": "2026-11-24", "channel": "call", "direction": "out"}], now=NOW) > 50


def test_bucket_edges():
    assert [rel.bucket(s) for s in (10, 34, 35, 64, 65, 100)] == ["weak", "weak", "average", "average", "strong", "strong"]


def test_cadence_days_defaults_and_overrides():
    assert rel.cadence_days({"warmth": "hot"}) == 14
    assert rel.cadence_days({"warmth": "warm"}) == 30
    assert rel.cadence_days({"warmth": "cold"}) == 60
    assert rel.cadence_days({"warmth": None}) == 60
    assert rel.cadence_days({"warmth": "hot", "keep_in_touch_days": 90}) == 90
    assert rel.cadence_days({"warmth": "hot", "keep_in_touch_days": 0}) == 0


TODAY = dt.date(2026, 11, 25)


def contact(**kw):
    return {"warmth": "warm", "stage": "contacted", "keep_in_touch_days": None, "last_touch_at": ago(10), **kw}


def test_cadence_status_tones_and_text():
    s = rel.cadence_status(contact(last_touch_at=ago(10)), TODAY)  # due in 20
    assert s["due"] == dt.date(2026, 12, 15) and s["days"] == 20 and s["tone"] == "positive" and s["text"] == "due in 20d"
    s = rel.cadence_status(contact(last_touch_at=ago(28)), TODAY)  # due in 2
    assert s["tone"] == "warning" and s["text"] == "due in 2d"
    s = rel.cadence_status(contact(last_touch_at=ago(30)), TODAY)
    assert s["days"] == 0 and s["tone"] == "warning" and s["text"] == "due today"
    s = rel.cadence_status(contact(last_touch_at=ago(35)), TODAY)
    assert s["tone"] == "negative" and s["text"] == "overdue 5d" and s["days"] == -5 and s["ratio"] == pytest.approx(1.17, abs=0.01)


def test_cadence_status_never_and_no_reminder():
    never = rel.cadence_status(contact(last_touch_at=None), TODAY)
    assert never == {"due": None, "days": 0, "ratio": 0.0, "tone": "neutral", "text": "never contacted"}
    assert rel.cadence_status(contact(stage="identified"), TODAY)["text"] == "never contacted"
    off = rel.cadence_status(contact(keep_in_touch_days=0), TODAY)
    assert off["due"] is None and off["text"] == "no reminder" and off["tone"] == "neutral"
    assert rel.cadence_status(contact(last_touch_at=ago(1)), dt.datetime(2026, 11, 25, 9, 0))["days"] == 29  # datetime ok


@pytest.fixture
async def repo(settings):
    r = Repo(settings)
    yield r
    await r.close()


async def test_strengths_batch_matches_pure_function(repo):
    ids = [1, 3, 15, 28]
    got = await rel.strengths(repo, ids)
    assert set(got) == set(ids) and all(10 <= v <= 100 for v in got.values())
    assert got[3] == 10  # never contacted, no introducer link
    rows = await repo.career("SELECT at, channel, direction FROM interactions WHERE contact_id=1")
    linked = await repo.career_scalar("SELECT COUNT(*) FROM contact_links WHERE a_id=1 AND kind IN ('introduced_by','referred_by')")
    assert got[1] == rel.strength(rows, bool(linked))
    assert got[1] >= 90  # the seeded relationship with Ada is deliberately strong
    assert await rel.strengths(repo, []) == {}


async def test_monthly_touches_shape_and_counts(repo):
    m = await rel.monthly_touches(repo, 1)
    assert len(m) == 12 and m[-1] > 0 and sum(m) >= 6
    assert len(await rel.monthly_touches(repo, 1, months=3)) == 3
    assert await rel.monthly_touches(repo, 3) == [0] * 12


async def test_seed_has_overdue_and_no_reminder_contacts(repo):
    rows = await repo.career("SELECT warmth, stage, last_touch_at, keep_in_touch_days FROM contacts")
    texts = [rel.cadence_status(r)["text"] for r in rows]
    assert any(t.startswith("overdue") for t in texts) and "no reminder" in texts and "never contacted" in texts
