"""Dashboard intelligence: deterministic fixtures with a fixed `now` (no CLI, no wall clock)."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from pathlib import Path

import pytest

from careerops import intel
from careerops.db import Repo
from careerops.dev import make_hermes_home, make_kanban, seed_career

from .conftest import make_settings

NOW = dt.datetime(2026, 11, 20, 12, 0, tzinfo=dt.UTC)
SCHEMA = (Path(__file__).resolve().parents[2] / "careerdb" / "schema.sql").read_text()


def ago(days: float = 0, hours: float = 0) -> dt.datetime:
    return NOW - dt.timedelta(days=days, hours=hours)


def f(d: dt.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def make_career(path: Path, populate: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(SCHEMA)
    if populate:
        _populate(c)
    c.commit()
    c.close()


def ev(c, at, actor, entity, eid, action, detail):
    c.execute("INSERT INTO events(at, actor, entity, entity_id, action, detail) VALUES (?,?,?,?,?,?)",
              (f(at), actor, entity, eid, action, json.dumps(detail)))


def _job(c, jid, path, *, fit=70, deadline=None, package=None):
    """path = [(status, days_ago_entered), ...]; writes the row plus create/update events."""
    first_status, first_days = path[0]
    created = ago(first_days)
    last_status, last_days = path[-1]
    c.execute("INSERT INTO jobs(id, company_id, title, url, dedupe_key, status, fit_score, deadline, package_path, "
              "created_at, updated_at) VALUES (?,1,?,?,?,?,?,?,?,?,?)",
              (jid, f"Intern {jid}", f"https://x/{jid}", f"k{jid}", last_status, fit, deadline, package, f(created), f(ago(last_days))))
    ev(c, created, "career-scout", "job", jid, "create", {"title": f"Intern {jid}", "status": first_status})
    for (prev, _), (st, days) in zip(path, path[1:], strict=False):
        ev(c, ago(days), "career-apps", "job", jid, "update", {"status": [prev, st]})


def _populate(c):
    c.execute("INSERT INTO companies(id, name, created_at, updated_at) VALUES (1,'Acme','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')")
    d = lambda n: (NOW.date() + dt.timedelta(days=n)).isoformat()  # noqa: E731
    _job(c, 1, [("new", 3)], fit=60, deadline=d(20))
    _job(c, 2, [("new", 20), ("shortlisted", 12)], fit=91, deadline=d(3))
    _job(c, 3, [("new", 30), ("shortlisted", 28), ("apply", 26), ("package_ready", 24), ("awaiting_approval", 20),
                ("applied", 18), ("interviewing", 0.25)], fit=85, package="/p/3")
    _job(c, 4, [("new", 25), ("shortlisted", 23), ("apply", 21), ("package_ready", 19), ("awaiting_approval", 17),
                ("applied", 15)], fit=75, package="/p/4")
    _job(c, 5, [("new", 22), ("shortlisted", 20), ("apply", 18), ("package_ready", 16), ("awaiting_approval", 15)],
         fit=80, deadline=d(5), package="/p/5")
    _job(c, 6, [("new", 14), ("shortlisted", 12), ("rejected", 5)], fit=65)
    _job(c, 7, [("new", 9), ("shortlisted", 7), ("apply", 5), ("applied", 0.5)], fit=72, package="/p/7")
    _job(c, 8, [("new", 4), ("skipped", 2)], fit=30)
    _job(c, 9, [("new", 0.125)], fit=90)
    _job(c, 10, [("new", 2)], fit=66, deadline=d(1))
    _job(c, 11, [("new", 4)], fit=61, deadline=d(-1))
    # contacts: id, name, type, stage, warmth, last_touch, next_action_date
    contacts = [(1, "Ada", "alumni", "replied", "warm", ago(1), d(-5)), (2, "Bob", "recruiter", "call_booked", "hot", ago(3), d(0)),
                (3, "Cy", "engineer", "contacted", "cold", ago(12), None), (4, "Di", "hiring_manager", "replied", "hot", ago(hours=5), None),
                (5, "Ed", "alumni", "call_done", "warm", ago(20), None), (6, "Flo", "professor", "dormant", "cold", ago(30), None),
                (7, "Gus", "recruiter", "referral_asked", "warm", None, None), (8, "Hal", "other", "identified", "cold", None, None)]
    for cid, name, typ, stage, warm, lt, nad in contacts:
        c.execute("INSERT INTO contacts(id, name, company_id, type, stage, warmth, last_touch_at, next_action_date, "
                  "next_action, created_at, updated_at) VALUES (?,?,1,?,?,?,?,?,?,?,?)",
                  (cid, name, typ, stage, warm, f(lt) if lt else None, nad, "follow up" if nad else None, f(ago(40)), f(ago(1))))
    # interactions: contact, at, channel, direction
    for cid, at, ch, di in [(1, ago(10), "email", "out"), (1, ago(9), "email", "out"), (1, ago(8), "email", "in"), (1, ago(1), "email", "out"),
                            (2, ago(12), "linkedin", "out"), (2, ago(10), "linkedin", "in"), (2, ago(3), "email", "out"),
                            (3, ago(12), "email", "out"), (4, ago(6), "linkedin", "out"), (4, ago(hours=5), "linkedin", "in"),
                            (5, ago(25), "email", "out"), (5, ago(24), "email", "in"), (5, ago(20), "call", "out"),
                            (6, ago(30), "email", "out")]:
        c.execute("INSERT INTO interactions(contact_id, at, channel, direction, summary) VALUES (?,?,?,?,'s')", (cid, f(at), ch, di))
        ev(c, at, "career-network", "interaction", 1, "create", {"contact_id": cid, "channel": ch, "direction": di})
    ev(c, ago(hours=5), "career-network", "interaction", 99, "create", {"contact_id": 4, "channel": "linkedin", "direction": "in"})
    ev(c, ago(3), "career-network", "contact", 2, "update", {"stage": ["replied", "call_booked"]})
    ev(c, ago(22), "career-network", "contact", 5, "update", {"stage": ["replied", "call_booked"]})
    ev(c, ago(20), "career-network", "contact", 5, "update", {"stage": ["call_booked", "call_done"]})
    ev(c, ago(9), "career-network", "contact", 1, "update", {"stage": ["contacted", "call_done"]})
    # operator's own click must never be news / counted as an agent
    ev(c, ago(hours=2), "operator-dashboard", "interaction", 98, "create", {"contact_id": 1, "channel": "email", "direction": "in"})
    c.execute("INSERT INTO drafts(id, contact_id, kind, subject, body, status, created_at) VALUES (1,4,'email','Re: hi','b','draft',?)", (f(ago(1)),))
    c.execute("INSERT INTO drafts(id, contact_id, kind, subject, body, status, created_at) VALUES (2,2,'email','Call times','b','draft',?)", (f(ago(1)),))
    c.execute("INSERT INTO drafts(id, contact_id, kind, subject, body, status, created_at) VALUES (3,2,'email','old','b','sent',?)", (f(ago(9)),))


def make_kanban_fixture(path: Path) -> None:
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT, assignee TEXT, status TEXT NOT NULL,
      priority INTEGER DEFAULT 0, created_by TEXT, created_at INTEGER NOT NULL, started_at INTEGER, completed_at INTEGER,
      result TEXT, current_run_id INTEGER, block_kind TEXT, last_failure_error TEXT, consecutive_failures INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, status TEXT NOT NULL,
      started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT, error TEXT);
    CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER, kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
    """)
    e = lambda d: int(d.timestamp())  # noqa: E731

    def task(tid, who, status, created, started=None, done=None, block=None):
        c.execute("INSERT INTO tasks(id,title,assignee,status,created_at,started_at,completed_at,block_kind) VALUES (?,?,?,?,?,?,?,?)",
                  (tid, f"Task {tid}", who, status, e(created), e(started) if started else None, e(done) if done else None, block))

    task("s1", "career-scout", "done", ago(3), ago(2.1), ago(2))
    task("s2", "career-scout", "done", ago(4), ago(3.1), ago(3))
    task("s3", "career-scout", "done", ago(11), ago(10.1), ago(10))
    task("s4", "career-scout", "running", ago(0.2), ago(0.1))
    task("a1", "career-apps", "done", ago(2), ago(1.2), ago(1))
    task("a2", "career-apps", "blocked", ago(1), ago(0.5), None, "human")
    task("n1", "career-network", "todo", ago(5))
    task("n2", "career-network", "done", ago(9), ago(8.2), ago(8))
    c.execute("INSERT INTO task_runs(task_id,profile,status,started_at,ended_at,error) VALUES ('s1','career-scout','failed',?,?,'429 rate limited')", (e(ago(1.1)), e(ago(1))))
    c.execute("INSERT INTO task_runs(task_id,profile,status,started_at,ended_at,error) VALUES ('s2','career-scout','failed',?,?,'old failure')", (e(ago(9)), e(ago(8.9))))
    c.execute("INSERT INTO task_runs(task_id,profile,status,started_at,ended_at) VALUES ('s1','career-scout','done',?,?)", (e(ago(2.1)), e(ago(2))))
    c.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('a2','blocked',?)", (e(ago(hours=5)),))
    c.commit()
    c.close()


@pytest.fixture
def repo(tmp_path):
    make_career(tmp_path / "db" / "career.db")
    make_kanban_fixture(tmp_path / "kanban.db")
    return Repo(make_settings(tmp_path))


# ----------------------------------------------------------------------------- helpers / delta math

def test_delta_math():
    assert intel.delta(3, 4) == {"current": 3, "previous": 4, "delta": -1, "pct": -25, "direction": "down", "unit": ""}
    assert intel.delta(5, 0)["pct"] is None and intel.delta(5, 0)["direction"] == "up"
    assert intel.delta(2, 2)["direction"] == "flat"
    n = intel.delta(None, 3)
    assert n["delta"] is None and n["current"] is None


# ----------------------------------------------------------------------------- 1 funnel

async def test_funnel_counts_conversion_and_exits(repo):
    r = await intel.funnel(repo, NOW)
    assert r["total"] == 11
    st = {s["stage"]: s for s in r["stages"]}
    assert [s["stage"] for s in r["stages"]] == intel.FUNNEL_STAGES
    assert st["new"]["current"] == 4 and st["new"]["reached"] == 11  # jobs 1, 9, 10, 11 still new
    # shortlisted: 2,3,4,5,6,7 (job 8 skipped straight from new)
    assert st["shortlisted"]["reached"] == 6 and st["shortlisted"]["conversion_pct"] == 55
    # job 7 jumped apply -> applied: package_ready/awaiting_approval are implied for it
    assert st["package_ready"]["reached"] == 4 and st["awaiting_approval"]["reached"] == 4
    assert st["applied"]["reached"] == 3 and st["applied"]["conversion_pct"] == 75
    assert st["interviewing"]["reached"] == 1 and st["interviewing"]["conversion_pct"] == 33
    assert st["offer"]["reached"] == 0 and st["offer"]["conversion_pct"] == 0
    assert {e["status"]: e["current"] for e in r["exits"]} == {"rejected": 1, "closed": 0, "skipped": 1, "needs_manual": 0}
    # weekly arrivals: applied this week = job 7 only; last week none; two applied 15-18d ago
    assert st["applied"]["arrivals"]["current"] == 1 and st["applied"]["arrivals"]["previous"] == 0
    assert st["applied"]["arrivals_series"][-1] == 1 and st["applied"]["arrivals_series"][-3] == 2
    assert st["interviewing"]["arrivals"]["current"] == 1
    assert r["bottleneck"]["to"] == "offer" or r["bottleneck"]["conversion_pct"] <= 55
    assert r["overall_conversion_pct"] == 0 and r["why"]


# ----------------------------------------------------------------------------- 2 velocity

async def test_velocity_medians_and_stuck(repo):
    r = await intel.velocity(repo, NOW)
    st = {s["stage"]: s for s in r["stages"]}
    assert st["shortlisted"]["median_days"] == 2.0 and st["shortlisted"]["samples"] == 5
    assert st["applied"]["median_days"] is None  # one sample: below MIN_SAMPLES, falls back to 7d rule
    stuck = {s["job_id"]: s for s in r["stuck"]}
    assert set(stuck) == {2, 4, 5}  # 2: 12d > max(2x2d, 2d); 4: 15d applied > 7d default; 5: 15d awaiting_approval > 7d
    assert stuck[2]["stage"] == "shortlisted" and stuck[2]["limit_days"] == 4.0 and "6.0x" in stuck[2]["why"]
    assert stuck[4]["median_days"] is None and stuck[4]["limit_days"] == 7.0
    assert [s["job_id"] for s in r["stuck"]] == [4, 5, 2]  # longest-stuck first (15, 15, 12; ties by id)
    assert r["stuck_count"] == 3


# ----------------------------------------------------------------------------- 3 outreach

async def test_outreach_weekly_deltas_and_reply_rate(repo):
    r = await intel.outreach(repo, NOW)
    assert (r["outbound"]["current"], r["outbound"]["previous"], r["outbound"]["pct"]) == (3, 4, -25)
    assert (r["inbound"]["current"], r["inbound"]["previous"]) == (1, 2)
    assert r["reply_rate"]["contacted"] == 6 and r["reply_rate"]["replied"] == 4 and r["reply_rate"]["overall_pct"] == 67
    bt = {x["key"]: (x["contacted"], x["replied"], x["pct"]) for x in r["reply_rate"]["by_type"]}
    assert bt["alumni"] == (2, 2, 100) and bt["engineer"] == (1, 0, 0) and bt["professor"] == (1, 0, 0)
    bc = {x["key"]: (x["contacted"], x["replied"]) for x in r["reply_rate"]["by_channel"]}
    assert bc == {"email": (5, 2), "linkedin": (2, 2), "call": (1, 0)}
    assert (r["weekly_reply_pct"]["current"], r["weekly_reply_pct"]["previous"]) == (33, 50)
    assert (r["calls_booked"]["current"], r["calls_booked"]["previous"]) == (1, 0)
    assert (r["calls_done"]["current"], r["calls_done"]["previous"]) == (0, 1) and r["calls_done"]["pct"] == -100
    assert r["calls_current"] == {"booked": 1, "done": 1}
    assert "down 25%" in r["why"]


# ----------------------------------------------------------------------------- 4 going cold

async def test_going_cold_order_and_never(repo):
    r = await intel.going_cold(repo, NOW)
    assert [(x["contact_id"], x["days_since"]) for x in r["items"]] == [(7, None), (5, 20), (3, 12)]  # warm(never), warm, cold
    assert r["count"] == 3
    assert "never touched" in r["items"][0]["why"] and "20 days" in r["items"][1]["why"]
    ids = {x["contact_id"] for x in r["items"]}
    assert not ids & {1, 2, 4, 6, 8}  # recent / dormant / identified are excluded


async def test_going_cold_limit(repo):
    r = await intel.going_cold(repo, NOW, limit=1)
    assert r["count"] == 3 and len(r["items"]) == 1


# ----------------------------------------------------------------------------- 5 deadlines

async def test_deadline_risks(repo):
    r = await intel.deadline_risks(repo, NOW)
    assert [(x["job_id"], x["days_left"]) for x in r["items"]] == [(11, -1), (10, 1), (2, 3), (5, 5)]
    by = {x["job_id"]: x for x in r["items"]}
    assert by[11]["overdue"] and by[11]["severity"] == "critical" and by[11]["no_package"]
    assert by[2]["severity"] == "critical" and "no package yet" in by[2]["why"]
    assert by[5]["no_package"] is False and by[5]["severity"] == "watch"
    assert 1 not in by and r["no_package_count"] == 3 and r["count"] == 4  # job 1 is 20d out; 3/4/6/7 are applied/done


# ----------------------------------------------------------------------------- 6 throughput / lane

async def test_agent_throughput(repo):
    r = await intel.agent_throughput(repo, NOW)
    lanes = {x["profile"]: x for x in r["lanes"]}
    assert set(lanes) >= {"career-exec", "career-apps", "career-portfolio", "career-scout", "career-network", "career-interview"}
    sc = lanes["career-scout"]
    assert (sc["done_7d"]["current"], sc["done_7d"]["previous"]) == (2, 1)
    assert sc["running"] == 1 and (sc["failed_runs_7d"]["current"], sc["failed_runs_7d"]["previous"]) == (1, 1)
    assert lanes["career-apps"]["blocked"] == 1 and lanes["career-network"]["queued"] == 1
    assert lanes["career-interview"]["done_7d"]["current"] == 0
    actors = {a["actor"]: a for a in r["actors"]}
    assert "operator-dashboard" not in actors and "demo-seed" not in actors
    assert actors["career-network"]["current"] >= 1 and r["totals"]["blocked"] == 1


async def test_lane_intel_stuck_items(repo):
    r = await intel.lane_intel(repo, "career-apps", NOW)
    assert r["throughput"]["blocked"] == 1
    blocked = [s for s in r["stuck"] if s["kind"] == "blocked"][0]
    assert blocked["id"] == "a2" and blocked["age_hours"] == 5.0 and blocked["url"] == "/ops/task/a2"
    r = await intel.lane_intel(repo, "career-scout", NOW)
    assert [s["kind"] for s in r["stuck"]] == ["failed_run"] and r["stuck"][0]["reason"] == "429 rate limited"
    r = await intel.lane_intel(repo, "career-network", NOW)
    assert [s["kind"] for s in r["stuck"]] == ["queued_long"]


# ----------------------------------------------------------------------------- 7 signals

async def test_signals_rank_and_filter(repo):
    sig = await intel.signals(repo, NOW)
    assert len(sig) == 6
    scores = [s["score"] for s in sig]
    assert scores == sorted(scores, reverse=True)
    assert [(s["entity"]["type"], s["entity"]["id"]) for s in sig[:4]] == [("job", 3), ("contact", 4), ("job", 9), ("task", "a2")]
    assert sig[0]["reason"] == "Interview stage reached" and sig[1]["reason"] == "Reply received"
    assert sig[2]["reason"].startswith("New high-fit job") and sig[3]["score"] == intel.SCORE_BLOCKED
    assert {s["score"] for s in sig[4:]} == {intel.SCORE_DEADLINE}
    assert all(s["entity"]["url"] for s in sig) and sig[0]["entity"]["url"] == "/jobs/3"
    assert not [s for s in sig if s["entity"] == {"type": "contact", "id": 1, "label": "Ada", "url": "/contacts/1"}]  # operator's click


async def test_signals_n_and_since(repo):
    assert len(await intel.signals(repo, NOW, n=2)) == 2
    old = await intel.signals(repo, NOW, since=ago(hours=1), n=20)  # nothing but synthesized deadline signals
    assert {s["kind"] for s in old} == {"job.deadline"}


# ----------------------------------------------------------------------------- 8 next best actions

async def test_next_best_actions_order_and_dedupe(repo):
    acts = await intel.next_best_actions(repo, NOW)
    assert len(acts) == 7
    keys = [(a["target"]["type"], a["target"]["id"]) for a in acts]
    assert keys == [("job", 5), ("contact", 4), ("job", 10), ("job", 11), ("job", 2), ("contact", 2), ("task", "a2")]
    assert len(set(keys)) == len(keys)  # one action per target
    assert [a["rank"] for a in acts] == list(range(1, 8))
    assert [a["kind"] for a in acts] == ["approve_application", "reply", "finish_package", "finish_package", "finish_package",
                                         "approve_draft", "unblock"]
    assert any("Submit application" in x for x in acts[0]["also"])  # deadline action merged into the approval
    assert any("Review draft" in x for x in acts[1]["also"])  # draft merged into the reply
    assert any("Follow up" in x for x in acts[5]["also"])  # follow-up merged into the draft review
    assert acts[0]["target"]["url"] == "/jobs/5" and acts[6]["target"]["url"] == "/ops/task/a2"
    assert await intel.next_best_actions(repo, NOW) == acts  # deterministic
    assert len(await intel.next_best_actions(repo, NOW, limit=3)) == 3


# ----------------------------------------------------------------------------- 9 series

async def test_weekly_series(repo):
    r = await intel.weekly_series(repo, NOW)
    assert r["weeks"] == 8 and all(len(r[k]["series"]) == 8 for k in ("outreach", "replies", "applications", "new_jobs"))
    assert r["outreach"]["series"][-1] == 3 and r["outreach"]["series"][-2] == 4 and r["outreach"]["pct"] == -25
    assert r["replies"]["series"][-1] == 1 and r["replies"]["series"][-2] == 2
    assert r["applications"]["series"][-1] == 1 and r["applications"]["series"][-3] == 2
    assert r["new_jobs"]["series"][-1] == 5  # created within 7d: jobs 1, 8, 9, 10, 11
    assert sum(r["new_jobs"]["series"]) == 11


# ----------------------------------------------------------------------------- aggregator / graceful degradation

async def test_overview_intel_gathers_everything(repo):
    o = await intel.overview_intel(repo, NOW)
    assert set(o) >= {"funnel", "velocity", "outreach", "cold", "deadlines", "throughput", "series", "signals", "actions"}
    assert o["generated_at"] == "2026-11-20T12:00:00Z" and o["empty"] is False
    assert o["funnel"]["total"] == 11 and len(o["signals"]) == 6 and len(o["actions"]) == 7
    json.dumps(o)  # plain, serialisable data


async def test_empty_db_graceful(tmp_path):
    make_career(tmp_path / "db" / "career.db", populate=False)
    repo = Repo(make_settings(tmp_path, kanban_db=tmp_path / "nope.db"))
    o = await intel.overview_intel(repo, NOW)
    assert o["funnel"]["total"] == 0 and o["velocity"]["stuck"] == [] and o["cold"]["items"] == []
    assert o["deadlines"]["items"] == [] and o["signals"] == [] and o["actions"] == []
    assert o["outreach"]["reply_rate"]["overall_pct"] is None and o["series"]["outreach"]["series"] == [0] * 8
    assert o["empty"] is True
    assert all(lane["blocked"] == 0 for lane in o["throughput"]["lanes"])
    await repo.close()


async def test_missing_databases_graceful(tmp_path):
    repo = Repo(make_settings(tmp_path, careerdb_dir=tmp_path / "none", kanban_db=tmp_path / "nope.db"))
    o = await intel.overview_intel(repo, NOW)
    assert o["empty"] is True and o["funnel"]["stages"] == [] and o["signals"] == [] and o["actions"] == []
    lane = await intel.lane_intel(repo, "career-apps", NOW)
    assert lane["stuck"] == [] and lane["profile"] == "career-apps"


async def test_missing_kanban_keeps_career_metrics(tmp_path):
    make_career(tmp_path / "db" / "career.db")
    repo = Repo(make_settings(tmp_path, kanban_db=tmp_path / "nope.db"))
    o = await intel.overview_intel(repo, NOW)
    assert o["funnel"]["total"] == 11 and o["throughput"]["totals"]["blocked"] == 0
    assert not [a for a in o["actions"] if a["kind"] == "unblock"]
    await repo.close()


# ----------------------------------------------------------------------------- read-only guarantee + demo seed

async def test_intel_is_read_only(repo, tmp_path):
    p = tmp_path / "db" / "career.db"
    before = (p.stat().st_mtime_ns, p.read_bytes())
    await intel.overview_intel(repo, NOW)
    assert (p.stat().st_mtime_ns, p.read_bytes()) == before
    await repo.close()


async def test_demo_seed_gives_meaningful_metrics(tmp_path):
    seed_career(tmp_path / "db")
    make_kanban(tmp_path / "kanban.db", history=True)
    make_hermes_home(tmp_path / "home")
    repo = Repo(make_settings(tmp_path))
    o = await intel.overview_intel(repo)
    assert o["funnel"]["total"] == 25 and o["velocity"]["stuck_count"] >= 3 and o["cold"]["count"] >= 3
    assert o["deadlines"]["count"] >= 4 and o["deadlines"]["no_package_count"] >= 2
    assert sum(1 for v in o["series"]["outreach"]["series"] if v) >= 5  # history spread over several weeks
    assert len(o["signals"]) == 6 and 3 <= len(o["actions"]) <= 7
    lanes = {x["profile"]: x for x in o["throughput"]["lanes"]}
    assert len(lanes) == 6 and all(x["done_7d"]["current"] + x["done_7d"]["previous"] > 0 for x in lanes.values())
    assert sum(x["failed_runs_7d"]["current"] for x in lanes.values()) >= 1
    assert sum(x["blocked"] for x in lanes.values()) >= 2
    await repo.close()
