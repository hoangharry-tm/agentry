#!/usr/bin/env python3
"""careerops-snapshot: copy the few Hermes state files the Career Ops dashboard shows into its own
read-only snapshot dir, so the web-facing process never needs access to ~/.hermes.

Runs as hermes, stdlib only, no network. Every ~2 s, for each source whose mtime changed:
- ~/.hermes/kanban.db (WAL)          -> <out>/kanban.db           (SQLite backup API, DELETE journal mode)
- ~/.hermes/profiles/<p>/cron/jobs.json -> <out>/hermes/profiles/<p>/cron/jobs.json
- ~/.hermes/company/state/quota-governor.json -> <out>/hermes/company/state/quota-governor.json
- ~/.hermes/company/state/ops-health.json -> <out>/hermes/company/state/ops-health.json
Each target is written to a temp file and renamed into place (atomic for readers).
"""
from __future__ import annotations

import os
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path

HERMES = Path(os.environ.get("HERMES_HOME", "/home/hermes/.hermes"))
OUT = Path(os.environ.get("SNAPSHOT_DIR", "/var/lib/careerops/snap"))
INTERVAL = float(os.environ.get("SNAPSHOT_INTERVAL", "2"))
PROFILES = os.environ.get("SNAPSHOT_PROFILES", "career-exec career-apps career-portfolio career-scout "
                          "career-network career-interview").split()

running = True


def stop(*_):
    global running
    running = False


def stamp(*paths: Path) -> tuple:
    out = []
    for p in paths:
        try:
            st = p.stat()
            out.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except FileNotFoundError:
            out.append(None)
    return tuple(out)


def snap_sqlite(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.unlink(missing_ok=True)
    source = sqlite3.connect(f"{src.as_uri()}?mode=ro", uri=True, timeout=10)
    target = sqlite3.connect(tmp)
    try:
        source.backup(target)
        target.execute("PRAGMA journal_mode=DELETE")
    finally:
        target.close()
        source.close()
    os.chmod(tmp, 0o640)
    os.replace(tmp, dst)


def snap_file(src: Path, dst: Path) -> None:
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copyfile(src, tmp)
    os.chmod(tmp, 0o640)
    os.replace(tmp, dst)


def main() -> int:
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    os.umask(0o027)
    jobs = [(HERMES / "kanban.db", OUT / "kanban.db", snap_sqlite,
             (HERMES / "kanban.db", HERMES / "kanban.db-wal"))]
    for p in PROFILES:
        rel = Path("profiles") / p / "cron" / "jobs.json"
        jobs.append((HERMES / rel, OUT / "hermes" / rel, snap_file, (HERMES / rel,)))
    for name in ("quota-governor.json", "ops-health.json"):
        rel = Path("company/state") / name
        jobs.append((HERMES / rel, OUT / "hermes" / rel, snap_file, (HERMES / rel,)))

    seen: dict[Path, tuple] = {}
    while running:
        for src, dst, fn, watch in jobs:
            st = stamp(*watch)
            if st == seen.get(src) or st[0] is None:
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                fn(src, dst)
                seen[src] = st
            except (OSError, sqlite3.Error) as e:
                print(f"snapshot {src.name}: {e}", file=sys.stderr, flush=True)
        time.sleep(INTERVAL)
    return 0


if __name__ == "__main__":
    sys.exit(main())
