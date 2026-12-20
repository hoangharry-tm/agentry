#!/usr/bin/env python3
"""Ops health collector for the Hermes agent company (read-only, stdlib only, no LLM, no network).

Aggregates the signals that make the company observable instead of success-silent and emits ONE JSON document
(the default) or a compact markdown digest (`--md`). Every signal is {id, status, reason, ...} with status in
ok | warn | crit | unknown. `unknown` means "could not look" (missing/unreadable artifact); it never alerts.

Signals (ids): governor.level, governor.tick, cron:<profile>/<job>, courier:<job>, kanban.stuck, backup,
sandbox.drift, host.disk, host.mem.

Modes:
  (default)   print the document.
  --out FILE  the document is also written atomically to FILE on every run (default
              <home>/company/state/ops-health.json; the Career Ops snapshotter copies it for the /health panel).
  --alert     EDGE-TRIGGERED: keep {signal id: last status} in a ledger and print ONLY signals that newly crossed
              into warn/crit (or escalated warn -> crit), plus a one-line recovery when one returns to ok.
              Empty stdout = silent (what a no-agent cron job needs). The document itself is not printed.

Usage: health.py [--home DIR] [--shared DIR] [--kanban-db F] [--backup-status F] [--ledger F] [--out F]
                 [--docker-json F] [--threshold key=value ...] [--alert] [--md]
Defaults come from HERMES_HOME (~/.hermes) and HEALTH_* env vars; see build_paths() / THRESHOLDS.
Never prints message contents or secrets: only names, counts, ages.
"""
import argparse, glob, json, os, shutil, sqlite3, subprocess, sys, time
from datetime import datetime, timezone

SEVERITY = {"ok": 0, "unknown": 0, "warn": 1, "crit": 2}

THRESHOLDS = {
    "governor_tick_warn_min": 30,      # minutes since the governor last ran
    "governor_tick_crit_min": 90,
    "cron_overdue_min": 30,            # next_run_at this far in the past (and not paused) => missed
    "cron_fail_crit_streak": 3,        # consecutive failures => crit
    "courier_warn_min": 30,            # outbox file unsent for this long (couriers run every 10 min)
    "courier_crit_min": 180,
    "kanban_run_warn_min": 90,         # claimed/running longer than this
    "kanban_run_crit_min": 360,
    "kanban_blocked_warn_days": 3,     # blocked longer than this
    "kanban_blocked_crit_days": 10,
    "backup_warn_h": 30,               # nightly job: >30h = one missed night
    "backup_crit_h": 54,
    "disk_warn_free_pct": 15,
    "disk_crit_free_pct": 7,
    "mem_warn_avail_pct": 12,
    "mem_crit_avail_pct": 5,
}
SANDBOX_IMAGE = "hermes-sandbox-company:latest"
OK_STATUSES = {"ok", "success", "completed", "done"}


def sig(id_, status, reason, **extra):
    return {"id": id_, "status": status, "reason": reason, **extra}


def minutes(secs):
    return int(secs // 60)


def human(mins):
    if mins < 90:
        return f"{mins}m"
    if mins < 48 * 60:
        return f"{mins // 60}h"
    return f"{mins // 1440}d"


def to_epoch(v):
    """epoch number, numeric string or ISO-8601 -> float epoch; None if unparseable."""
    if v is None or v == "" or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    try:
        return float(s)
    except ValueError:
        pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def grade(value, warn, crit, higher_is_worse=True):
    if higher_is_worse:
        return "crit" if value >= crit else "warn" if value >= warn else "ok"
    return "crit" if value <= crit else "warn" if value <= warn else "ok"


# --------------------------------------------------------------------------------------------- governor

def check_governor(path, now, th):
    d = read_json(path)
    if not isinstance(d, dict) or "level" not in d:
        return [sig("governor.level", "unknown", "governor state unreadable"),
                sig("governor.tick", "unknown", "governor state unreadable")]
    level = d.get("level")
    pinned = d.get("pinned")
    pin = f" (pinned {pinned})" if pinned is not None else ""
    lvl_status = "ok" if level == 0 else "warn" if level == 1 else "crit"
    out = [sig("governor.level", lvl_status, f"level {level}{pin}" + ("" if level == 0 else ": models shed to save quota"),
               level=level, pinned=pinned)]
    last = to_epoch(d.get("last_run"))
    if last is None:
        out.append(sig("governor.tick", "unknown", "no last_run recorded"))
    else:
        age = minutes(now - last)
        st = grade(age, th["governor_tick_warn_min"], th["governor_tick_crit_min"])
        out.append(sig("governor.tick", st, f"last tick {human(age)} ago" + ("" if st == "ok" else " (timer stalled?)"), age_min=age))
    return out


# --------------------------------------------------------------------------------------------- cron

def cron_files(home):
    files = [os.path.join(home, "cron", "jobs.json")]
    files += sorted(glob.glob(os.path.join(home, "profiles", "*", "cron", "jobs.json")))
    return [f for f in files if os.path.exists(f)]


def check_cron(home, now, th):
    out = []
    for path in cron_files(home):
        parent = os.path.dirname(os.path.dirname(path))
        prof = "default" if os.path.abspath(parent) == os.path.abspath(home) else os.path.basename(parent)
        d = read_json(path)
        jobs = d.get("jobs") if isinstance(d, dict) else d
        for j in jobs or []:
            if not isinstance(j, dict) or not j.get("name"):
                continue
            if j.get("paused_at") or j.get("enabled") is False or j.get("paused"):
                continue
            name = f"{prof}/{j['name']}"
            status = (j.get("last_status") or "").lower()
            streak = int(j.get("failure_streak") or 0)
            last_run = to_epoch(j.get("last_run_at"))
            nxt = to_epoch(j.get("next_run_at"))
            last_ok = to_epoch(j.get("last_success_at")) or (last_run if status in OK_STATUSES else None)
            extra = {"last_run_age_min": minutes(now - last_run) if last_run else None,
                     "last_success_age_min": minutes(now - last_ok) if last_ok else None}
            if streak or (status and status not in OK_STATUSES):
                st = "crit" if streak >= th["cron_fail_crit_streak"] else "warn"
                why = f"last run {status or 'failed'}" + (f", {streak} in a row" if streak else "")
                if j.get("last_error"):
                    why += f": {' '.join(str(j['last_error']).split())[:100]}"
                out.append(sig(f"cron:{name}", st, why, **extra))
            elif nxt is not None and now - nxt > th["cron_overdue_min"] * 60:
                out.append(sig(f"cron:{name}", "warn", f"overdue: should have run {human(minutes(now - nxt))} ago", **extra))
            else:
                when = f"{human(extra['last_run_age_min'])} ago ok" if last_run else "never"
                out.append(sig(f"cron:{name}", "ok", f"last run {when}", **extra))
    return out


# --------------------------------------------------------------------------------------------- couriers

def check_couriers(outbox, now, th):
    """Outbox files (not yet moved to sent/) older than the threshold: a courier that is not draining."""
    if not os.path.isdir(outbox):
        return [sig("courier", "unknown", "outbox directory not found")]
    out = []
    for d in sorted(glob.glob(os.path.join(outbox, "*"))):
        if not os.path.isdir(d):
            continue
        job = os.path.basename(d)
        ages = []
        for f in glob.glob(os.path.join(d, "*.md")):   # sent/ is a subdirectory, so it is never counted
            if os.path.basename(f).startswith(".") or not os.path.isfile(f):
                continue
            ages.append(minutes(now - os.path.getmtime(f)))
        stale = [a for a in ages if a >= th["courier_warn_min"]]
        if not stale:
            out.append(sig(f"courier:{job}", "ok", "outbox drained" if not ages else f"{len(ages)} pending, none stale", pending=len(ages)))
        else:
            oldest = max(stale)
            out.append(sig(f"courier:{job}", grade(oldest, th["courier_warn_min"], th["courier_crit_min"]),
                           f"{len(stale)} unsent file(s), oldest {human(oldest)}", pending=len(ages), stale=len(stale), oldest_min=oldest))
    return out


# --------------------------------------------------------------------------------------------- kanban

def check_kanban(db, now, th):
    if not db or not os.path.exists(db):
        return sig("kanban.stuck", "unknown", "kanban db not found")
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        c.row_factory = sqlite3.Row
        try:
            rows = c.execute("SELECT id, title, assignee, status, created_at, started_at FROM tasks "
                             "WHERE status IN ('claimed','running','blocked')").fetchall()
            blocked_at = {}
            try:
                for tid, ts in c.execute("SELECT task_id, MAX(created_at) FROM task_events WHERE kind='blocked' GROUP BY task_id"):
                    blocked_at[tid] = ts
            except sqlite3.Error:
                pass
        finally:
            c.close()
    except sqlite3.Error as e:
        return sig("kanban.stuck", "unknown", f"kanban db unreadable ({type(e).__name__})")
    stuck, worst = [], "ok"
    for r in rows:
        if r["status"] in ("claimed", "running"):
            since = to_epoch(r["started_at"]) or to_epoch(r["created_at"])
            if since is None:
                continue
            age = minutes(now - since)
            st = grade(age, th["kanban_run_warn_min"], th["kanban_run_crit_min"])
            kind = r["status"]
        else:
            since = to_epoch(blocked_at.get(r["id"])) or to_epoch(r["started_at"]) or to_epoch(r["created_at"])
            if since is None:
                continue
            age = minutes(now - since)
            st = grade(age / 1440, th["kanban_blocked_warn_days"], th["kanban_blocked_crit_days"])
            kind = "blocked"
        if st != "ok":
            stuck.append({"id": r["id"], "assignee": r["assignee"], "kind": kind, "age_min": age, "status": st,
                          "title": " ".join(str(r["title"] or "").split())[:60]})
            if SEVERITY[st] > SEVERITY[worst]:
                worst = st
    if not stuck:
        return sig("kanban.stuck", "ok", f"{len(rows)} running/blocked card(s), none stuck", stuck=[])
    stuck.sort(key=lambda s: -s["age_min"])
    top = ", ".join(f"{s['kind']} {s['id']} {human(s['age_min'])}" for s in stuck[:3])
    return sig("kanban.stuck", worst, f"{len(stuck)} stuck card(s): {top}" + (" ..." if len(stuck) > 3 else ""), stuck=stuck[:20])


# --------------------------------------------------------------------------------------------- backup

def check_backup(path, now, th):
    """Reads the SANITIZED freshness file published by the root backup scripts
    (/var/lib/hermes-health/backup-status.json): last_success, last_failure, last_check_result,
    last_restore_test_result ('ok'|'fail'). The root-only restic status.json is never readable here."""
    d = read_json(path) if path else None
    if not isinstance(d, dict):
        return sig("backup", "unknown", "backup freshness file not readable here")
    last_ok = to_epoch(d.get("last_success"))
    last_fail = to_epoch(d.get("last_failure"))
    problems, st = [], "ok"

    def bump(level, why):
        nonlocal st
        problems.append(why)
        if SEVERITY[level] > SEVERITY[st]:
            st = level
    if last_ok is None:
        bump("crit", "no successful backup recorded")
        age_h = None
    else:
        age_h = (now - last_ok) / 3600
        lvl = grade(age_h, th["backup_warn_h"], th["backup_crit_h"])
        if lvl != "ok":
            bump(lvl, f"last good backup {age_h:.0f}h ago")
    if last_fail and (last_ok is None or last_fail > last_ok):
        bump("crit", "latest backup run failed")
    if d.get("last_check_result") == "fail":
        bump("warn", "last restic check failed")
    if d.get("last_restore_test_result") == "fail":
        bump("warn", "last restore test failed")
    reason = "; ".join(problems) or f"last good backup {age_h:.0f}h ago"
    return sig("backup", st, reason, age_h=round(age_h, 1) if age_h is not None else None)


# --------------------------------------------------------------------------------------------- sandbox drift

def sandbox_drift(containers, current_image_id, image_name=SANDBOX_IMAGE):
    """containers: parsed `docker inspect <running ids>` (list of dicts). current_image_id: Id of `image_name` now.
    Flags every running sandbox container whose image Id differs. Pure function: pass the docker output in."""
    if not current_image_id:
        return sig("sandbox.drift", "unknown", f"could not resolve {image_name}")
    base = image_name.split(":")[0]
    mine = [c for c in containers or [] if isinstance(c, dict)
            and str((c.get("Config") or {}).get("Image", "")).split(":")[0] == base
            and (c.get("State") or {}).get("Running", True)]
    drifted = [{"name": str(c.get("Name", "")).lstrip("/"), "image": str(c.get("Image", ""))[:19]} for c in mine
               if c.get("Image") != current_image_id]
    if drifted:
        names = ", ".join(d["name"] or "?" for d in drifted[:3])
        return sig("sandbox.drift", "warn", f"{len(drifted)}/{len(mine)} sandbox(es) on a stale image: {names}", drifted=drifted)
    return sig("sandbox.drift", "ok", f"{len(mine)} running sandbox(es) on the current image")


def docker(args, timeout=15):
    env = dict(os.environ)
    env.setdefault("DOCKER_HOST", f"unix:///run/user/{os.getuid()}/docker.sock")
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, env=env)
    if r.returncode != 0:
        raise RuntimeError("docker failed")
    return r.stdout


def collect_docker(image_name=SANDBOX_IMAGE):
    """(containers, current_image_id) from the rootless docker; (None, None) if docker is unavailable."""
    try:
        ids = docker(["ps", "-q", "--filter", f"ancestor={image_name}"]).split()
        cur = json.loads(docker(["image", "inspect", image_name]))[0]["Id"]
        cont = json.loads(docker(["inspect", *ids])) if ids else []
        return cont, cur
    except (OSError, RuntimeError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return None, None


# --------------------------------------------------------------------------------------------- host

def check_host(disk_path, meminfo, th):
    out = []
    try:
        u = shutil.disk_usage(disk_path)
        free = 100.0 * u.free / u.total
        out.append(sig("host.disk", grade(free, th["disk_warn_free_pct"], th["disk_crit_free_pct"], False),
                       f"{free:.0f}% free of {u.total / 2**30:.0f} GiB", free_pct=round(free, 1)))
    except OSError:
        out.append(sig("host.disk", "unknown", "disk usage unavailable"))
    try:
        m = {}
        with open(meminfo) as f:
            for line in f:
                k, _, v = line.partition(":")
                if v.split():
                    m[k] = int(v.split()[0])
        avail = 100.0 * m["MemAvailable"] / m["MemTotal"]
        out.append(sig("host.mem", grade(avail, th["mem_warn_avail_pct"], th["mem_crit_avail_pct"], False),
                       f"{avail:.0f}% memory available of {m['MemTotal'] / 2**20:.1f} GiB", avail_pct=round(avail, 1)))
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        out.append(sig("host.mem", "unknown", "memory info unavailable"))
    return out


# --------------------------------------------------------------------------------------------- assemble

def collect(paths, th, now, containers=None, current_image_id=None):
    signals = []
    signals += check_governor(paths["governor"], now, th)
    signals += check_cron(paths["home"], now, th)
    signals += check_couriers(paths["outbox"], now, th)
    signals.append(check_kanban(paths["kanban_db"], now, th))
    signals.append(check_backup(paths["backup_status"], now, th))
    signals.append(sandbox_drift(containers, current_image_id) if current_image_id is not None
                   else sig("sandbox.drift", "unknown", "docker unavailable"))
    signals += check_host(paths["disk_path"], paths["meminfo"], th)
    worst = max((s["status"] for s in signals), key=lambda s: SEVERITY[s], default="ok")
    counts = {k: sum(1 for s in signals if s["status"] == k) for k in ("ok", "warn", "crit", "unknown")}
    return {"generated_at": int(now), "overall": worst if SEVERITY[worst] else "ok", "counts": counts, "signals": signals}


# --------------------------------------------------------------------------------------------- alerting

def atomic_write(path, text, mode=0o640):
    tmp = f"{path}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def load_ledger(path):
    d = read_json(path)
    return d if isinstance(d, dict) else {}


def save_ledger(path, ledger):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    atomic_write(path, json.dumps(ledger, indent=1, sort_keys=True), 0o600)


LABEL = {"warn": "WARN", "crit": "CRIT"}


def edge_alerts(doc, ledger):
    """-> (lines, new_ledger). Announced: ok -> warn|crit, warn -> crit, warn|crit -> ok (recovery).
    crit -> warn is a de-escalation: recorded, not announced. `unknown` keeps the previous state (we could not look).
    The new ledger holds only non-ok signals, so a vanished signal (deleted job) is dropped silently."""
    lines, new = [], {}
    for s in doc["signals"]:
        sid, cur = s["id"], s["status"]
        prev = ledger.get(sid, "ok")
        if cur == "unknown":
            if prev != "ok":
                new[sid] = prev
            continue
        if SEVERITY[cur] > SEVERITY[prev]:
            lines.append(f"[{LABEL[cur]}] {sid}: {s['reason']}")
        elif cur == "ok" and SEVERITY[prev] > 0:
            lines.append(f"[OK] {sid}: recovered ({s['reason']})")
        if cur != "ok":
            new[sid] = cur
    return lines, new


def render_md(doc):
    c = doc["counts"]
    lines = [f"**Ops health: {doc['overall'].upper()}** ({c['crit']} crit, {c['warn']} warn, {c['unknown']} unknown)"]
    for s in sorted(doc["signals"], key=lambda s: -SEVERITY[s["status"]]):
        if s["status"] != "ok":
            lines.append(f"- {s['status']} {s['id']}: {s['reason']}")
    return "\n".join(lines)


def build_paths(a):
    home = a.home or os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
    shared = a.shared or os.environ.get("HEALTH_SHARED") or "/home/hermes/shared"
    state = os.path.join(home, "company", "state")
    return {
        "home": home,
        "governor": os.path.join(state, "quota-governor.json"),
        "outbox": os.path.join(shared, "career", "outbox"),
        "kanban_db": a.kanban_db or os.environ.get("HEALTH_KANBAN_DB") or os.path.join(home, "kanban.db"),
        "backup_status": a.backup_status or os.environ.get("HEALTH_BACKUP_STATUS") or "/var/lib/hermes-health/backup-status.json",
        "ledger": a.ledger or os.environ.get("HEALTH_LEDGER") or os.path.join(state, "ops-health-ledger.json"),
        "out": a.out or os.environ.get("HEALTH_OUT") or os.path.join(state, "ops-health.json"),
        "disk_path": a.disk_path or home,
        "meminfo": a.meminfo,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--home"); ap.add_argument("--shared"); ap.add_argument("--kanban-db")
    ap.add_argument("--backup-status"); ap.add_argument("--ledger"); ap.add_argument("--out")
    ap.add_argument("--no-out", action="store_true", help="do not write the snapshot document")
    ap.add_argument("--disk-path"); ap.add_argument("--meminfo", default="/proc/meminfo")
    ap.add_argument("--docker-json", help='file with {"containers": [...], "image_id": "sha256:..."} instead of calling docker')
    ap.add_argument("--threshold", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--alert", action="store_true"); ap.add_argument("--md", action="store_true")
    ap.add_argument("--now", type=float, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    th = dict(THRESHOLDS)
    for kv in a.threshold:
        k, _, v = kv.partition("=")
        if k not in th:
            ap.error(f"unknown threshold {k!r}")
        th[k] = float(v)
    paths = build_paths(a)
    now = a.now or time.time()
    if a.docker_json:
        dj = read_json(a.docker_json) or {}
        containers, image_id = dj.get("containers"), dj.get("image_id")
    else:
        containers, image_id = collect_docker()
    doc = collect(paths, th, now, containers, image_id)
    if not a.no_out:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(paths["out"])), exist_ok=True)
            atomic_write(paths["out"], json.dumps(doc, indent=1))
        except OSError as e:
            print(f"ops-health: cannot write {paths['out']}: {e}", file=sys.stderr)
    if a.alert:
        lines, new = edge_alerts(doc, load_ledger(paths["ledger"]))
        save_ledger(paths["ledger"], new)
        if lines:
            print("\n".join(lines))
        return 0
    print(render_md(doc) if a.md else json.dumps(doc, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
