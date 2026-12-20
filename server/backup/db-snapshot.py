#!/usr/bin/env python3
"""Snapshot every SQLite db under the given roots into a staging tree that mirrors absolute paths.

usage: db-snapshot.py STAGE_DIR ROOT[,ROOT...] -- PRUNE_DIR [PRUNE_DIR ...]

Each db is opened READ-ONLY (file:...?mode=ro) and copied with Connection.backup(), which is
consistent even while the gateway writes. STAGE/home/hermes/.hermes/state.db <-> /home/hermes/.hermes/state.db
Prints one line per db; exit 1 if any failed (others are still staged).
"""
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

EXT = (".db", ".sqlite", ".sqlite3")


def find_dbs(roots, prune):
    prune = {os.path.normpath(p) for p in prune}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if os.path.normpath(os.path.join(dirpath, d)) not in prune]
            for f in filenames:
                if f.endswith(EXT) and not os.path.islink(os.path.join(dirpath, f)):
                    yield os.path.join(dirpath, f)


def snapshot(src, dst):
    def do(path):
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            out = sqlite3.connect(dst)
            try:
                con.backup(out)
            finally:
                out.close()
        finally:
            con.close()

    try:
        do(src)
        return "ro"
    except sqlite3.Error as first:
        # A WAL db with no -shm cannot be opened read-only on a read-only mount. Fall back to a
        # scratch copy of db + wal and let SQLite recover it there.
        with tempfile.TemporaryDirectory(dir=os.path.dirname(dst)) as t:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(src + suffix):
                    shutil.copy2(src + suffix, os.path.join(t, "x.db" + suffix))
            try:
                con = sqlite3.connect(os.path.join(t, "x.db"), timeout=30)
                out = sqlite3.connect(dst)
                con.backup(out)
                out.close()
                con.close()
                return f"copy-fallback ({first})"
            except sqlite3.Error as second:
                raise RuntimeError(f"{first}; fallback: {second}")


def main():
    stage = Path(sys.argv[1])
    sep = sys.argv.index("--")
    roots = sys.argv[2].split(",")
    prune = sys.argv[sep + 1:]
    bad = 0
    n = 0
    for src in sorted(find_dbs(roots, prune)):
        dst = stage / src.lstrip("/")
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            how = snapshot(src, str(dst))
            st = os.stat(src)
            os.chown(dst, st.st_uid, st.st_gid)
            os.chmod(dst, st.st_mode & 0o7777)
            os.utime(dst, (st.st_atime, st.st_mtime))
            n += 1
            print(f"db ok   {src} [{how}]")
        except Exception as e:  # noqa: BLE001
            bad += 1
            dst.unlink(missing_ok=True)
            print(f"db FAIL {src}: {e}", file=sys.stderr)
    print(f"snapshotted {n} db(s), {bad} failure(s)")
    sys.exit(1 if bad else 0)


main()
