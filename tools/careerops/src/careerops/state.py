"""Dashboard-owned state (wave 8): saved views and bulk-undo snapshots in a small SQLite db.

Deliberately NOT career.db (the agents' database): this one is written only by the dashboard process, lives in
`settings.state_dir` (prod: /var/lib/careerops-state, a systemd StateDirectory; dev: next to the dev data). If the directory
cannot be created the store is disabled: saved views are empty and bulk writes refuse (reads of every page keep working).
Calls are synchronous: single-user, tiny tables, sub-millisecond.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import secrets
import sqlite3
from pathlib import Path

KEEP_BULK = 50
MAX_VIEWS_PER_PAGE = 50
TOKEN_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")

SCHEMA = """
CREATE TABLE IF NOT EXISTS views (
  id INTEGER PRIMARY KEY, page TEXT NOT NULL, name TEXT NOT NULL, query TEXT NOT NULL, created_at TEXT NOT NULL,
  UNIQUE (page, name COLLATE NOCASE));
CREATE TABLE IF NOT EXISTS bulk_ops (
  token TEXT PRIMARY KEY, page TEXT NOT NULL, before_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def _now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class StateStore:
    def __init__(self, directory: Path | None):
        self.path = Path(directory) / "careerops-state.db" if directory else None
        self._ready: bool | None = None

    @property
    def ok(self) -> bool:
        if self._ready is None:
            self._ready = False
            if self.path is not None:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    with contextlib.closing(sqlite3.connect(self.path, timeout=5)) as c:
                        c.execute("PRAGMA journal_mode=WAL")
                        c.executescript(SCHEMA)
                        c.commit()
                    self._ready = True
                except (OSError, sqlite3.Error):
                    self._ready = False
        return self._ready

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=5)
        c.row_factory = sqlite3.Row
        return c

    # ---- saved views
    def views(self, page: str) -> list[dict]:
        if not self.ok:
            return []
        with contextlib.closing(self._conn()) as c:
            return [dict(r) for r in c.execute("SELECT id, page, name, query, created_at FROM views WHERE page=? ORDER BY id", [page])]

    def view(self, vid: int) -> dict | None:
        if not self.ok:
            return None
        with contextlib.closing(self._conn()) as c:
            r = c.execute("SELECT id, page, name, query, created_at FROM views WHERE id=?", [vid]).fetchone()
            return dict(r) if r else None

    def add_view(self, page: str, name: str, query: str) -> int | None:
        """Insert, or replace the query of the view with the same name (case-insensitive). None when disabled / over the cap."""
        if not self.ok:
            return None
        with contextlib.closing(self._conn()) as c:
            row = c.execute("SELECT id FROM views WHERE page=? AND name=? COLLATE NOCASE", [page, name]).fetchone()
            if row:
                c.execute("UPDATE views SET query=? WHERE id=?", [query, row["id"]])
                c.commit()
                return int(row["id"])
            if c.execute("SELECT COUNT(*) FROM views WHERE page=?", [page]).fetchone()[0] >= MAX_VIEWS_PER_PAGE:
                return None
            cur = c.execute("INSERT INTO views (page, name, query, created_at) VALUES (?,?,?,?)", [page, name, query, _now()])
            c.commit()
            return int(cur.lastrowid)

    def delete_view(self, vid: int) -> bool:
        if not self.ok:
            return False
        with contextlib.closing(self._conn()) as c:
            n = c.execute("DELETE FROM views WHERE id=?", [vid]).rowcount
            c.commit()
            return n > 0

    # ---- bulk undo
    def put_bulk(self, page: str, before: list) -> str | None:
        if not self.ok:
            return None
        token = secrets.token_urlsafe(18)
        with contextlib.closing(self._conn()) as c:
            c.execute("INSERT INTO bulk_ops (token, page, before_json, created_at) VALUES (?,?,?,?)",
                      [token, page, json.dumps(before, separators=(",", ":")), _now()])
            c.execute("DELETE FROM bulk_ops WHERE token NOT IN (SELECT token FROM bulk_ops ORDER BY rowid DESC LIMIT ?)", [KEEP_BULK])
            c.commit()
        return token

    def get_bulk(self, token: str) -> dict | None:
        if not self.ok or not token or len(token) > 64 or not set(token) <= TOKEN_CHARS:
            return None
        with contextlib.closing(self._conn()) as c:
            r = c.execute("SELECT token, page, before_json, created_at FROM bulk_ops WHERE token=?", [token]).fetchone()
        return {"token": r["token"], "page": r["page"], "before": json.loads(r["before_json"]), "created_at": r["created_at"]} if r else None

    def drop_bulk(self, token: str) -> None:
        if self.ok:
            with contextlib.closing(self._conn()) as c:
                c.execute("DELETE FROM bulk_ops WHERE token=?", [token])
                c.commit()
