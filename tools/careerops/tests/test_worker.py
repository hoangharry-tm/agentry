"""Persistent careerdb worker (wave 9, phase 3): parity with the one-shot spawn, crash / garbage / timeout handling."""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import sqlite3
import stat
import time

import pytest

from careerops.actions import (
    CadenceForm,
    CareerDB,
    CompanyEditForm,
    ContactEditForm,
    ContactLinkForm,
    ContactUnlinkForm,
    DraftStatusForm,
    InteractionForm,
    JobAddForm,
    JobEditForm,
    JobNotesForm,
    JobStatusForm,
    LinkEditForm,
    NewLinkForm,
    WriteResult,
)
from careerops.dev import DEFAULT_BIN, make_hermes_home, make_kanban

from .conftest import make_settings


def make_env(tmp, seed):
    d = tmp / "db"
    d.mkdir(parents=True)
    shutil.copy(seed / "career.db", d / "career.db")
    make_kanban(tmp / "kanban.db")
    make_hermes_home(tmp / "home")
    return tmp


def events(settings):
    c = sqlite3.connect(f"file:{settings.career_db_path}?mode=ro", uri=True)
    try:
        return [(r[0], r[1], r[2], r[3]) for r in c.execute("SELECT actor, entity, entity_id, action FROM events ORDER BY id")]
    finally:
        c.close()


def worker_pid(db: CareerDB) -> int | None:
    return db._worker.pid if db._worker else None


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


OPS = [
    ("job_status", lambda d: d.job_status(1, JobStatusForm(status="shortlisted", note="n"))),
    ("job_notes", lambda d: d.job_notes(2, JobNotesForm(notes="- dash\nline é ✓"))),
    ("job_edit", lambda d: d.job_edit(3, JobEditForm(status="interviewing", notes="edited"))),
    ("job_add", lambda d: d.job_add(JobAddForm(company="ParityCo", title="Intern", url="https://example.com/p1",
                                              jd_text="Line one\nunicode ✓ é"))),
    ("job_add_dup", lambda d: d.job_add(JobAddForm(company="ParityCo", title="Intern", url="https://example.com/p1"))),
    ("job_submitted", lambda d: d.job_submitted(1, actor="someone-else")),
    ("draft_status", lambda d: d.draft_status(1, DraftStatusForm(status="approved"))),
    ("contact_update", lambda d: d.contact_update(1, ContactEditForm(stage="replied", warmth="hot", o_stage="contacted", o_warmth="warm"))),
    ("contact_update_noop", lambda d: d.contact_update(1, ContactEditForm(stage="replied", o_stage="replied"))),
    ("interaction_add", lambda d: d.interaction_add(2, InteractionForm(channel="call", direction="in", summary="quick call"))),
    ("contact_link", lambda d: d.contact_link(1, ContactLinkForm(other=2, kind="knows", note="met"))),
    ("contact_link_self", lambda d: d.contact_link(1, ContactLinkForm(other=1, kind="knows"))),
    ("contact_link_edit", lambda d: d.contact_link_edit(LinkEditForm(a=1, b=2, kind="knows", new_kind="former_colleague", note="x"))),
    ("contact_unlink", lambda d: d.contact_unlink(ContactUnlinkForm(a=1, b=2, kind="former_colleague"))),
    ("contact_cadence", lambda d: d.contact_cadence(2, CadenceForm(choice="30"))),
    ("contact_add_link", lambda d: d.contact_add_link(2, NewLinkForm(name="Par Person", company="Stripe", kind="knows"))),
    ("company_update", lambda d: d.company_update(1, "Stripe", CompanyEditForm(priority="2", o_priority="1"))),
    ("error_not_found", lambda d: d.job_status(99999, JobStatusForm(status="skipped"))),
    ("argparse_error", lambda d: d.run("job", "nonsense")),
    ("unknown_actor_flag_order", lambda d: d.run("job", "show", "1", actor="a b")),
]


async def test_every_typed_op_has_identical_results_and_events(tmp_path, seed_template):
    sa = make_settings(make_env(tmp_path / "a", seed_template), careerdb_worker=True)
    sb = make_settings(make_env(tmp_path / "b", seed_template), careerdb_worker=False)
    wa, wb = CareerDB(sa), CareerDB(sb)
    try:
        for name, op in OPS:
            ra, rb = await op(wa), await op(wb)
            assert isinstance(ra, WriteResult) and ra == rb, (name, ra, rb)
        assert events(sa) == events(sb)
        assert {e[0] for e in events(sa)} >= {"operator-dashboard", "someone-else"}  # actor comes from the call, not the environment
        assert worker_pid(wa) is not None and worker_pid(wb) is None
    finally:
        await wa.close()
        await wb.close()


async def test_one_child_serves_many_calls(settings):
    db = CareerDB(settings)
    try:
        assert (await db.job_notes(1, JobNotesForm(notes="a"))).ok
        pid = worker_pid(db)
        for i in range(5):
            assert (await db.job_notes(1, JobNotesForm(notes=f"n{i}"))).ok
        assert worker_pid(db) == pid and alive(pid)
    finally:
        await db.close()
    assert not alive(pid) and db._worker is None


async def test_worker_disabled_never_spawns_one(env):
    db = CareerDB(make_settings(env, careerdb_worker=False))
    assert (await db.job_notes(1, JobNotesForm(notes="a"))).ok and db._worker is None


async def test_child_killed_while_idle_is_respawned_transparently(settings):
    db = CareerDB(settings)
    try:
        await db.job_notes(1, JobNotesForm(notes="a"))
        first = worker_pid(db)
        os.kill(first, signal.SIGKILL)
        await asyncio.sleep(0.2)
        r = await db.job_notes(1, JobNotesForm(notes="b"))
        assert r.ok and worker_pid(db) not in (None, first)
    finally:
        await db.close()


# ----------------------------------------------------------------------------- misbehaving workers (fake binary)

FAKE = '''#!/usr/bin/env python3
import os, sys, time
MODE = open({mode!r}).read().strip()
LOG = {log!r}
def log(s):
    with open(LOG, "a") as f: f.write(s + "\\n")
if sys.argv[1:2] == ["serve"]:
    log("serve:" + MODE)
    if MODE == "exit_now":
        sys.exit(0)
    if MODE == "eof":
        sys.stdin.readline(); sys.exit(0)
    if MODE == "garbage":
        sys.stdin.readline(); print("this is not json", flush=True); time.sleep(30)
    if MODE == "badshape":
        sys.stdin.readline(); print('{{"rc": "x"}}', flush=True); time.sleep(30)
    if MODE == "hang":
        sys.stdin.readline(); time.sleep(60)
    os.execv({real!r}, [{real!r}] + sys.argv[1:])
log("oneshot")
os.execv({real!r}, [{real!r}] + sys.argv[1:])
'''


@pytest.fixture
def fake(env):
    mode, log, binp = env / "mode", env / "log", env / "fakecareerdb"
    mode.write_text("normal")
    binp.write_text(FAKE.format(mode=str(mode), log=str(log), real=DEFAULT_BIN))
    binp.chmod(binp.stat().st_mode | stat.S_IXUSR)

    class F:
        bin = str(binp)

        @staticmethod
        def set(m):
            mode.write_text(m)

        @staticmethod
        def log():
            return log.read_text().split() if log.exists() else []

    return F


@pytest.mark.parametrize("mode", ["eof", "garbage", "badshape", "exit_now"])
async def test_misbehaving_worker_idempotent_op_falls_back_to_one_shot(env, fake, mode):
    s = make_settings(env, careerdb_bin=fake.bin, write_timeout=5)
    db = CareerDB(s)
    fake.set(mode)
    try:
        r = await db.job_notes(1, JobNotesForm(notes="via fallback"))
        assert r.ok and r.message == "Saved"
        assert db._worker is None  # killed + reaped + cleared
        assert fake.log() == [f"serve:{mode}", "oneshot"]
        assert [e for e in events(s) if e[1:3] == ("job", 1)].count(("operator-dashboard", "job", 1, "update")) == 1
        fake.set("normal")
        assert (await db.job_notes(1, JobNotesForm(notes="after"))).ok and db._worker is not None  # respawned
    finally:
        await db.close()


@pytest.mark.parametrize("mode", ["eof", "garbage"])
async def test_non_idempotent_op_is_not_retried_after_the_request_was_sent(env, fake, mode):
    s = make_settings(env, careerdb_bin=fake.bin, write_timeout=5)
    db = CareerDB(s)
    fake.set(mode)
    try:
        before = events(s)
        r = await db.interaction_add(2, InteractionForm(channel="call", direction="in", summary="once only"))
        assert not r.ok and "may not have been saved" in r.message
        assert "oneshot" not in fake.log() and db._worker is None and events(s) == before
    finally:
        await db.close()


async def test_timeout_kills_the_child_and_never_retries(env, fake):
    s = make_settings(env, careerdb_bin=fake.bin, write_timeout=0.6)
    db = CareerDB(s)
    fake.set("hang")
    try:
        t = time.monotonic()
        r = await db.job_notes(1, JobNotesForm(notes="x"))
        assert time.monotonic() - t < 5
        assert not r.ok and r.message == "careerdb timed out; the change may not have been saved"  # same text as the one-shot path
        assert fake.log() == ["serve:hang"] and db._worker is None
        fake.set("normal")
        assert (await db.job_notes(1, JobNotesForm(notes="y"))).ok  # fresh child
    finally:
        await db.close()


async def test_cancelled_call_kills_the_child_so_replies_cannot_desync(env, fake):
    s = make_settings(env, careerdb_bin=fake.bin, write_timeout=30)
    db = CareerDB(s)
    fake.set("hang")
    task = asyncio.create_task(db.job_notes(1, JobNotesForm(notes="x")))
    await asyncio.sleep(0.5)
    pid = worker_pid(db)
    assert pid is not None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert db._worker is None
    await asyncio.sleep(0.2)
    assert not alive(pid)
    fake.set("normal")
    assert (await db.job_notes(1, JobNotesForm(notes="z"))).ok
    await db.close()


async def test_missing_binary_reports_not_started(env):
    db = CareerDB(make_settings(env, careerdb_bin=str(env / "nope")))
    r = await db.job_notes(1, JobNotesForm(notes="x"))
    assert not r.ok and r.message == "careerdb could not be started"


async def test_write_latency_report(tmp_path, seed_template, capsys):
    """Informational: 20 x job_notes through the worker vs the one-shot spawn (printed with -s)."""
    out = {}
    for label, worker in (("spawn", False), ("worker", True)):
        s = make_settings(make_env(tmp_path / label, seed_template), careerdb_worker=worker)
        db = CareerDB(s)
        await db.job_notes(1, JobNotesForm(notes="warm"))
        t = time.perf_counter()
        for i in range(20):
            assert (await db.job_notes(1, JobNotesForm(notes=f"n{i}"))).ok
        out[label] = (time.perf_counter() - t) / 20 * 1000
        await db.close()
    with capsys.disabled():
        print(f"\njob_notes mean ms: spawn {out['spawn']:.1f}, worker {out['worker']:.1f}")
    assert out["worker"] < out["spawn"]


# ----------------------------------------------------------------------------- dev failure switch

async def test_dev_fail_switch_simulates_failure_in_dev(env):
    s = make_settings(env, dev=True, dev_fail_writes=True)
    db = CareerDB(s)
    before = events(s)
    t = time.monotonic()
    r = await db.job_notes(1, JobNotesForm(notes="never written"))
    assert time.monotonic() - t >= 0.38
    assert r == WriteResult(ok=False, message="Simulated write failure (dev)")
    assert events(s) == before and db._worker is None  # nothing reached careerdb


async def test_dev_fail_switch_is_inert_outside_dev(env):
    s = make_settings(env, dev=False, dev_fail_writes=True)
    db = CareerDB(s)
    try:
        r = await db.job_notes(1, JobNotesForm(notes="really written"))
        assert r.ok and r.message == "Saved"
    finally:
        await db.close()


def test_dev_fail_env_var_name(monkeypatch):
    from careerops.settings import Settings
    monkeypatch.setenv("CAREEROPS_DEV_FAIL_WRITES", "1")
    monkeypatch.setenv("CAREEROPS_CAREERDB_WORKER", "0")
    s = Settings()
    assert s.dev_fail_writes is True and s.careerdb_worker is False and s.dev is False
    monkeypatch.delenv("CAREEROPS_DEV_FAIL_WRITES")
    monkeypatch.delenv("CAREEROPS_CAREERDB_WORKER")
    assert Settings().careerdb_worker is True and Settings().dev_fail_writes is False


async def test_app_shutdown_closes_the_worker(settings):
    from careerops.app import create_app
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        db = app.state.db
        await db.job_notes(1, JobNotesForm(notes="a"))
        pid = worker_pid(db)
        assert pid and alive(pid)
    assert db._worker is None
    await asyncio.sleep(0.1)
    assert not alive(pid)
