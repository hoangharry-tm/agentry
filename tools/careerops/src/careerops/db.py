"""Read-only SQLite access.

career.db is live (WAL): a small pool of long-lived ro connections.
kanban.db is replaced by atomic rename by a snapshot service, so every kanban read uses a fresh
short-lived ro connection (never a pooled one that could point at a stale inode).
"""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import aiosqlite

from .settings import Settings


class CareerDBMissing(RuntimeError):
    pass


def _uri(path: Path) -> str:
    return f"file:{path}?mode=ro"


class Repo:
    def __init__(self, settings: Settings, pool_size: int = 3):
        self.s = settings
        self._pool: asyncio.Queue[aiosqlite.Connection] = asyncio.Queue()
        self._made = 0
        self._size = pool_size
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = asyncio.Lock()
        self.cache_version = 0

    # ---- career.db
    async def _open_career(self) -> aiosqlite.Connection:
        path = self.s.career_db_path
        if not path.exists():
            raise CareerDBMissing(str(path))
        conn = await aiosqlite.connect(_uri(path), uri=True, timeout=5)
        conn.row_factory = aiosqlite.Row
        await conn.execute("PRAGMA query_only=ON")
        await conn.execute("PRAGMA busy_timeout=5000")
        return conn

    async def _acquire(self) -> aiosqlite.Connection:
        try:
            return self._pool.get_nowait()
        except asyncio.QueueEmpty:
            pass
        async with self._lock:
            if self._made < self._size:
                conn = await self._open_career()
                self._made += 1
                return conn
        return await self._pool.get()

    async def career(self, sql: str, params: tuple | list = ()) -> list[dict]:
        conn = await self._acquire()
        try:
            cur = await conn.execute(sql, params)
            rows = [dict(r) for r in await cur.fetchall()]
            await cur.close()
        except BaseException:
            await asyncio.shield(self._discard(conn))
            raise
        self._pool.put_nowait(conn)
        return rows

    async def _discard(self, conn: aiosqlite.Connection) -> None:
        self._made -= 1
        try:
            await conn.close()
        except Exception:
            pass

    async def career_one(self, sql: str, params: tuple | list = ()) -> dict | None:
        rows = await self.career(sql, params)
        return rows[0] if rows else None

    async def career_scalar(self, sql: str, params: tuple | list = (), default: Any = 0) -> Any:
        row = await self.career_one(sql, params)
        if not row:
            return default
        v = next(iter(row.values()))
        return default if v is None else v

    def career_ok(self) -> bool:
        return self.s.career_db_path.exists()

    def kanban_ok(self) -> bool:
        return self.s.kanban_db.exists()

    # ---- kanban.db (fresh connection per call; any failure -> empty)
    async def kanban(self, sql: str, params: tuple | list = ()) -> list[dict]:
        path = self.s.kanban_db
        if not path.exists():
            return []
        try:
            async with aiosqlite.connect(_uri(path), uri=True, timeout=2) as conn:
                conn.row_factory = aiosqlite.Row
                await conn.execute("PRAGMA query_only=ON")
                cur = await conn.execute(sql, params)
                return [dict(r) for r in await cur.fetchall()]
        except Exception:
            return []

    async def kanban_cols(self, table: str) -> set[str]:
        rows = await self.kanban(f"PRAGMA table_info({table})")  # table is a constant, never user input
        return {r["name"] for r in rows}

    async def kanban_select(self, table: str, wanted: list[str], alias: str = "") -> str | None:
        """Column list limited to what exists (missing columns become NULL); None if the table is absent."""
        have = await self.kanban_cols(table)
        if not have:
            return None
        pre = f"{alias}." if alias else ""
        return ", ".join(f"{pre}{c}" if c in have else f"NULL AS {c}" for c in wanted)

    # ---- TTL cache for aggregates
    async def cached(self, key: str, factory: Callable[[], Awaitable[Any]]) -> Any:
        hit = self._cache.get(key)
        now = time.monotonic()
        if hit and now - hit[0] < self.s.cache_ttl:
            return hit[1]
        value = await factory()
        self._cache[key] = (now, value)
        return value

    def invalidate(self) -> None:
        self._cache.clear()
        self.cache_version += 1

    async def close(self) -> None:
        while not self._pool.empty():
            await self._pool.get_nowait().close()
