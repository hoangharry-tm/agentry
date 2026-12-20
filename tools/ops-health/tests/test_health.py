import json, os, sqlite3, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import health as h

NOW = 1_800_000_000.0
TH = dict(h.THRESHOLDS)
MEMINFO = "MemTotal: 8000000 kB\nMemAvailable: {} kB\n"


def wjson(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f)


def by_id(sigs):
    return {s["id"]: s for s in sigs}


# ---- governor
def test_governor_healthy_warn_crit_and_stale(tmp_path):
    p = str(tmp_path / "g.json")
    wjson(p, {"level": 0, "pinned": None, "last_run": "2027-01-15T07:55:00+00:00"})  # NOW is 2027-01-15T08:00Z
    s = by_id(h.check_governor(p, NOW, TH))
    assert s["governor.level"]["status"] == "ok" and s["governor.tick"]["status"] == "ok"
    wjson(p, {"level": 1, "pinned": 1, "last_run": NOW - 3600})
    s = by_id(h.check_governor(p, NOW, TH))
    assert s["governor.level"]["status"] == "warn" and "pinned" in s["governor.level"]["reason"]
    assert s["governor.tick"]["status"] == "crit" or s["governor.tick"]["status"] == "warn"
    wjson(p, {"level": 2, "last_run": NOW - 7200})
    s = by_id(h.check_governor(p, NOW, TH))
    assert s["governor.level"]["status"] == "crit" and s["governor.tick"]["status"] == "crit"


def test_governor_missing_is_unknown(tmp_path):
    assert {x["status"] for x in h.check_governor(str(tmp_path / "nope"), NOW, TH)} == {"unknown"}


# ---- cron
def test_cron_states(tmp_path):
    home = str(tmp_path)
    wjson(f"{home}/profiles/p1/cron/jobs.json", {"jobs": [
        {"name": "good", "last_status": "ok", "last_run_at": NOW - 600, "next_run_at": NOW + 600, "failure_streak": 0},
        {"name": "bad", "last_status": "error", "last_error": "rate limited", "last_run_at": NOW - 60, "failure_streak": 1},
        {"name": "dead", "last_status": "error", "last_run_at": NOW - 60, "failure_streak": 4},
        {"name": "late", "last_status": "ok", "last_run_at": NOW - 7200, "next_run_at": NOW - 3600},
        {"name": "paused", "last_status": "error", "paused_at": 5},
    ]})
    wjson(f"{home}/cron/jobs.json", [{"name": "d", "last_status": "ok", "last_run_at": NOW - 60}])
    s = by_id(h.check_cron(home, NOW, TH))
    assert s["cron:p1/good"]["status"] == "ok" and s["cron:p1/good"]["last_success_age_min"] == 10
    assert s["cron:p1/bad"]["status"] == "warn" and "rate limited" in s["cron:p1/bad"]["reason"]
    assert s["cron:p1/dead"]["status"] == "crit"
    assert s["cron:p1/late"]["status"] == "warn" and "overdue" in s["cron:p1/late"]["reason"]
    assert "cron:p1/paused" not in s and s["cron:default/d"]["status"] == "ok"


# ---- couriers
def test_courier_backlog(tmp_path):
    out = tmp_path / "outbox"
    for job, ages in {"fresh": [5], "stale": [45, 2], "old": [400], "empty": []}.items():
        d = out / job
        (d / "sent").mkdir(parents=True)
        (d / "sent" / "done.md").write_text("x")
        os.utime(d / "sent" / "done.md", (NOW - 99999, NOW - 99999))
        for i, a in enumerate(ages):
            f = d / f"{i}.md"
            f.write_text("x")
            os.utime(f, (NOW - a * 60, NOW - a * 60))
    s = by_id(h.check_couriers(str(out), NOW, TH))
    assert s["courier:fresh"]["status"] == "ok" and s["courier:empty"]["status"] == "ok"
    assert s["courier:stale"]["status"] == "warn" and s["courier:stale"]["stale"] == 1
    assert s["courier:old"]["status"] == "crit"
    assert h.check_couriers(str(tmp_path / "none"), NOW, TH)[0]["status"] == "unknown"


# ---- kanban
def mk_kanban(path, rows, events=()):
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE tasks(id TEXT, title TEXT, assignee TEXT, status TEXT, created_at INT, started_at INT);"
                    "CREATE TABLE task_events(id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, created_at INT);")
    c.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?)", rows)
    c.executemany("INSERT INTO task_events(task_id,kind,created_at) VALUES(?,?,?)", events)
    c.commit(); c.close()


def test_kanban_healthy(tmp_path):
    db = str(tmp_path / "k.db")
    mk_kanban(db, [("a", "t", "x", "running", NOW - 7200, NOW - 600), ("b", "t", "x", "done", NOW - 99999, NOW - 99999),
                   ("c", "t", "x", "blocked", NOW - 3600, NOW - 3000)])
    assert h.check_kanban(db, NOW, TH)["status"] == "ok"


def test_kanban_stuck_warn_and_crit(tmp_path):
    db = str(tmp_path / "k.db")
    mk_kanban(db, [("run", "Scan", "career-scout", "running", NOW - 9999, NOW - 100 * 60),
                   ("blk", "Wait", "career-apps", "blocked", NOW - 20 * 86400, NOW - 20 * 86400)],
              events=[("blk", "blocked", NOW - 4 * 86400)])  # blocked 4 days: warn, though created 20d ago
    s = h.check_kanban(db, NOW, TH)
    assert s["status"] == "warn" and len(s["stuck"]) == 2
    assert {x["kind"] for x in s["stuck"]} == {"running", "blocked"}
    mk = str(tmp_path / "k2.db")
    mk_kanban(mk, [("run", "Scan", "x", "claimed", NOW - 99999, NOW - 7 * 3600)])
    s = h.check_kanban(mk, NOW, TH)
    assert s["status"] == "crit" and s["stuck"][0]["kind"] == "claimed"


def test_kanban_missing_and_corrupt(tmp_path):
    assert h.check_kanban(str(tmp_path / "no.db"), NOW, TH)["status"] == "unknown"
    bad = tmp_path / "bad.db"
    bad.write_text("not a database")
    assert h.check_kanban(str(bad), NOW, TH)["status"] == "unknown"


# ---- backup
def _bk(tmp_path, **kw):
    p = str(tmp_path / "backup-status.json")
    wjson(p, {"schema": 1, "published_at": NOW, **kw})
    return h.check_backup(p, NOW, TH)


def test_backup_ok(tmp_path):
    s = _bk(tmp_path, last_success=NOW - 5 * 3600, last_status="ok", last_check_result="ok", last_restore_test_result="ok")
    assert s["status"] == "ok" and s["age_h"] == 5.0


def test_backup_stale_warn_and_crit(tmp_path):
    assert _bk(tmp_path, last_success=NOW - 40 * 3600, last_status="ok")["status"] == "warn"
    assert _bk(tmp_path, last_success=NOW - 60 * 3600, last_status="ok")["status"] == "crit"


def test_backup_failure_after_success_is_crit(tmp_path):
    s = _bk(tmp_path, last_success=NOW - 3600, last_failure=NOW - 60, last_status="fail")
    assert s["status"] == "crit" and "failed" in s["reason"]
    # an older failure followed by a success is fine
    assert _bk(tmp_path, last_success=NOW - 60, last_failure=NOW - 3600, last_status="ok")["status"] == "ok"


def test_backup_failed_check_or_restore_test_is_warn(tmp_path):
    assert _bk(tmp_path, last_success=NOW - 3600, last_check_result="fail")["status"] == "warn"
    assert _bk(tmp_path, last_success=NOW - 3600, last_restore_test_result="fail")["status"] == "warn"


def test_backup_missing_or_corrupt_file_is_unknown(tmp_path):
    assert h.check_backup(str(tmp_path / "nope"), NOW, TH)["status"] == "unknown"
    bad = tmp_path / "bad.json"
    bad.write_text("{nope")
    assert h.check_backup(str(bad), NOW, TH)["status"] == "unknown"


def test_backup_publisher_is_sanitized(tmp_path):
    """Run the real common.sh write_status against a fake state dir; the published file must be allowlist-only."""
    import subprocess, stat
    root = os.path.join(os.path.dirname(__file__), "..", "..", "..", "server", "backup", "common.sh")
    state, hdir = tmp_path / "state", tmp_path / "health"
    state.mkdir()
    script = (f'. "{root}"; STATE="{state}"; HEALTH_DIR="{hdir}"; '
              'write_status last_ok=1800000000 last_snapshot=deadbeef repo_bytes=999 last_fail_rc=3; '
              'write_status last_check_ok=0 last_check=1800000100 last_restore_test_ok=1 last_restore_test=1800000200')
    subprocess.run(["bash", "-c", script], check=True, capture_output=True)
    f = hdir / "backup-status.json"
    pub = json.loads(f.read_text())
    assert set(pub) == {"schema", "published_at", "last_success", "last_success_iso", "last_failure", "last_status",
                        "last_backup_age_seconds", "last_check_result", "last_check_at",
                        "last_restore_test_result", "last_restore_test_at"}
    assert pub["last_check_result"] == "fail" and pub["last_restore_test_result"] == "ok" and pub["last_status"] == "ok"
    blob = f.read_text()
    assert "deadbeef" not in blob and "/var" not in blob and "restic" not in blob
    assert stat.S_IMODE(f.stat().st_mode) == 0o644


# ---- sandbox drift (docker output passed in)
def ctr(name, image, cfg="hermes-sandbox-company:latest", running=True):
    return {"Name": "/" + name, "Image": image, "Config": {"Image": cfg}, "State": {"Running": running}}


def test_sandbox_drift():
    cur = "sha256:" + "a" * 64
    ok = h.sandbox_drift([ctr("s1", cur), ctr("other", "sha256:zzz", cfg="redis")], cur)
    assert ok["status"] == "ok" and "1 running" in ok["reason"]
    bad = h.sandbox_drift([ctr("s1", cur), ctr("s2", "sha256:" + "b" * 64)], cur)
    assert bad["status"] == "warn" and bad["drifted"][0]["name"] == "s2" and "1/2" in bad["reason"]
    assert h.sandbox_drift([ctr("dead", "sha256:old", running=False)], cur)["status"] == "ok"
    assert h.sandbox_drift([], cur)["status"] == "ok"
    assert h.sandbox_drift([], None)["status"] == "unknown"


# ---- host
def test_host_mem_and_disk(tmp_path):
    m = tmp_path / "meminfo"
    m.write_text(MEMINFO.format(4000000))
    s = by_id(h.check_host(str(tmp_path), str(m), TH))
    assert s["host.mem"]["status"] == "ok" and s["host.disk"]["status"] in ("ok", "warn", "crit")
    m.write_text(MEMINFO.format(800000))   # 10%
    assert by_id(h.check_host(str(tmp_path), str(m), TH))["host.mem"]["status"] == "warn"
    m.write_text(MEMINFO.format(100000))   # 1.25%
    assert by_id(h.check_host(str(tmp_path), str(m), TH))["host.mem"]["status"] == "crit"
    assert by_id(h.check_host(str(tmp_path), str(tmp_path / "x"), TH))["host.mem"]["status"] == "unknown"
    assert h.grade(3, 15, 7, False) == "crit" and h.grade(10, 15, 7, False) == "warn" and h.grade(50, 15, 7, False) == "ok"


# ---- edge-trigger ledger
def doc(**statuses):
    return {"signals": [{"id": k.replace("_", "."), "status": v, "reason": f"{k} is {v}"} for k, v in statuses.items()]}


def test_edge_trigger_dedupe_escalation_recovery():
    lines, led = h.edge_alerts(doc(backup="ok", host_mem="ok"), {})
    assert lines == [] and led == {}
    lines, led = h.edge_alerts(doc(backup="warn", host_mem="ok"), led)
    assert lines == ["[WARN] backup: backup is warn"] and led == {"backup": "warn"}
    lines, led = h.edge_alerts(doc(backup="warn", host_mem="ok"), led)       # still bad: no nag
    assert lines == []
    lines, led = h.edge_alerts(doc(backup="crit", host_mem="ok"), led)       # escalation announced once
    assert lines == ["[CRIT] backup: backup is crit"]
    lines, led = h.edge_alerts(doc(backup="crit", host_mem="ok"), led)
    assert lines == []
    lines, led = h.edge_alerts(doc(backup="warn", host_mem="ok"), led)       # de-escalation silent
    assert lines == [] and led == {"backup": "warn"}
    lines, led = h.edge_alerts(doc(backup="ok", host_mem="ok"), led)         # recovery one-liner
    assert len(lines) == 1 and lines[0].startswith("[OK] backup: recovered") and led == {}
    lines, led = h.edge_alerts(doc(backup="ok", host_mem="ok"), led)
    assert lines == []


def test_edge_unknown_keeps_state_and_never_alerts():
    lines, led = h.edge_alerts(doc(backup="unknown"), {})
    assert lines == [] and led == {}
    lines, led = h.edge_alerts(doc(backup="unknown"), {"backup": "crit"})
    assert lines == [] and led == {"backup": "crit"}
    lines, led = h.edge_alerts(doc(backup="crit"), led)   # still crit after the blind tick: no re-announce
    assert lines == []


def test_edge_vanished_signal_dropped():
    lines, led = h.edge_alerts(doc(other="ok"), {"cron:gone": "warn"})
    assert lines == [] and led == {}


# ---- end to end via CLI
def run_cli(tmp_path, *extra):
    home = tmp_path / "home"
    shared = tmp_path / "shared"
    (shared / "career" / "outbox" / "hq-system").mkdir(parents=True, exist_ok=True)
    wjson(str(home / "company/state/quota-governor.json"), {"level": 0, "last_run": NOW - 60})
    wjson(str(tmp_path / "docker.json"), {"containers": [], "image_id": "sha256:x"})
    mk = str(tmp_path / "k.db")
    if not os.path.exists(mk):
        mk_kanban(mk, [])
    wjson(str(tmp_path / "status.json"), {"last_success": NOW - 3600})
    mem = tmp_path / "meminfo"
    mem.write_text(MEMINFO.format(4000000))
    return h.main(["--home", str(home), "--shared", str(shared), "--kanban-db", mk, "--backup-status", str(tmp_path / "status.json"),
                   "--docker-json", str(tmp_path / "docker.json"), "--meminfo", str(mem), "--now", str(NOW), "--threshold", "disk_warn_free_pct=0", "--threshold", "disk_crit_free_pct=-1", *extra])


def test_cli_document_and_snapshot_written(tmp_path, capsys):
    assert run_cli(tmp_path) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["overall"] == "ok" and d["generated_at"] == int(NOW)
    ids = {s["id"] for s in d["signals"]}
    assert {"governor.level", "governor.tick", "kanban.stuck", "backup", "sandbox.drift", "host.disk", "host.mem",
            "courier:hq-system"} <= ids
    snap = json.loads((tmp_path / "home/company/state/ops-health.json").read_text())
    assert snap == d


def test_cli_alert_is_silent_when_healthy_then_edges(tmp_path, capsys):
    assert run_cli(tmp_path, "--alert") == 0
    assert capsys.readouterr().out == ""
    # backup goes stale -> exactly one alert; second run silent; fix -> recovery
    wjson(str(tmp_path / "status.json"), {"last_success": NOW - 100 * 3600})
    h.main(["--home", str(tmp_path / "home"), "--shared", str(tmp_path / "shared"), "--kanban-db", str(tmp_path / "k.db"),
            "--backup-status", str(tmp_path / "status.json"), "--docker-json", str(tmp_path / "docker.json"),
            "--meminfo", str(tmp_path / "meminfo"), "--now", str(NOW), "--alert", "--threshold", "disk_warn_free_pct=0", "--threshold", "disk_crit_free_pct=-1"])
    out = capsys.readouterr().out
    assert out.startswith("[CRIT] backup:") and out.count("\n") == 1
    h.main(["--home", str(tmp_path / "home"), "--shared", str(tmp_path / "shared"), "--kanban-db", str(tmp_path / "k.db"),
            "--backup-status", str(tmp_path / "status.json"), "--docker-json", str(tmp_path / "docker.json"),
            "--meminfo", str(tmp_path / "meminfo"), "--now", str(NOW), "--alert", "--threshold", "disk_warn_free_pct=0", "--threshold", "disk_crit_free_pct=-1"])
    assert capsys.readouterr().out == ""
    assert oct(os.stat(tmp_path / "home/company/state/ops-health-ledger.json").st_mode)[-3:] == "600"
    wjson(str(tmp_path / "status.json"), {"last_success": NOW - 60})
    run_cli(tmp_path, "--alert")
    assert capsys.readouterr().out.startswith("[OK] backup: recovered")


def test_threshold_override_and_md(tmp_path, capsys):
    run_cli(tmp_path, "--threshold", "backup_warn_h=0.5", "--md")
    out = capsys.readouterr().out
    assert "Ops health: WARN" in out and "backup" in out
