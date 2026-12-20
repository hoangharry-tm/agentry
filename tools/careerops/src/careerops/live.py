"""Live updates: DB watcher + in-process pub/sub + SSE framing."""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from collections import deque
from collections.abc import AsyncIterator

from .db import Repo
from .queries import iso, jload, summarize_event
from .settings import Settings

log = logging.getLogger("careerops.live")
SAFE = re.compile(r"[^A-Za-z0-9_-]")
QUIET_KINDS = ("heartbeat",)


def topic_id(v: object) -> str:
    return SAFE.sub("", str(v))[:64]


class Live:
    def __init__(self, settings: Settings, repo: Repo):
        self.s, self.repo = settings, repo
        self.seq = 0
        self.ring: deque[dict] = deque(maxlen=500)
        self.subs: set[asyncio.Queue] = set()
        self._task: asyncio.Task | None = None
        self._poke = asyncio.Event()
        self._career_last: int | None = None
        self._kanban_last: dict[str, int | None] = {"task_events": None, "task_comments": None}
        self._kanban_sig: tuple | None = None
        self.polls = 0

    # ---- lifecycle
    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="careerops-live")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def poke(self) -> None:
        self._poke.set()

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("live poll failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._poke.wait(), timeout=self.s.poll_interval)
            self._poke.clear()

    # ---- pub/sub
    def publish(self, topics: list[str], payload: dict) -> int:
        self.seq += 1
        frames = []
        for t in dict.fromkeys(topics):
            frames.append({"id": self.seq, "topic": t, "data": json.dumps({**payload, "topic": t})})
        if payload.get("agent"):
            frames.append({"id": self.seq, "topic": "toast", "data": json.dumps({**payload, "topic": "toast"})})
        for f in frames:
            self.ring.append(f)
            for q in list(self.subs):
                if q.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        q.get_nowait()  # drop oldest
                q.put_nowait(f)
        return self.seq

    async def stream(self, last_event_id: int | None) -> AsyncIterator[str]:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        backlog = []
        if last_event_id is not None and last_event_id <= self.seq:
            backlog = [f for f in self.ring if f["id"] > last_event_id]
        self.subs.add(q)  # no await between snapshot and subscribe: no gaps, no duplicates
        try:
            yield "retry: 3000\n\n"
            for f in backlog:
                yield self.frame(f)
            while True:
                try:
                    f = await asyncio.wait_for(q.get(), timeout=self.s.heartbeat_interval)
                except TimeoutError:
                    yield ": ping\n\n"
                    continue
                yield self.frame(f)
        finally:
            self.subs.discard(q)

    @staticmethod
    def frame(f: dict) -> str:
        return f"id: {f['id']}\nevent: {f['topic']}\ndata: {f['data']}\n\n"

    # ---- watcher
    async def poll_once(self) -> None:
        self.polls += 1
        await asyncio.gather(self._poll_career(), self._poll_kanban())

    async def _poll_career(self) -> None:
        if not self.repo.career_ok():
            return
        mx = await self.repo.career_scalar("SELECT MAX(id) FROM events", default=0)
        if self._career_last is None:
            self._career_last = mx
            return
        if mx < self._career_last:
            self._career_last = mx
        if mx == self._career_last:
            return
        rows = await self.repo.career(
            "SELECT id, at, actor, entity, entity_id, action, detail FROM events WHERE id>? ORDER BY id LIMIT 500",
            [self._career_last])
        self._career_last = rows[-1]["id"] if rows else mx
        self.repo.invalidate()
        for r in rows:
            d = jload(r["detail"])
            topics = ["activity", "overview", f"lane-{topic_id(r['actor'])}"]
            ent, eid = r["entity"], r["entity_id"]
            if ent == "contact":
                topics += ["contacts", f"contact-{eid}"]
            elif ent == "interaction":
                topics += ["contacts", f"contact-{topic_id(d.get('contact_id'))}"]
            elif ent == "draft":
                topics += ["drafts", "contacts"]
                cid = d.get("contact_id")
                if cid is None and eid:
                    cid = await self.repo.career_scalar("SELECT contact_id FROM drafts WHERE id=?", [eid], default=None)
                if cid:
                    topics.append(f"contact-{cid}")
            elif ent == "contact_link":
                topics += ["contacts", "graph"] + [f"contact-{topic_id(d.get(k))}" for k in ("a_id", "b_id") if d.get(k)]
            elif ent in ("job", "job_contact"):
                topics += ["jobs", f"job-{eid}"]
            elif ent == "company":
                topics += ["companies", f"company-{eid}"]
            self.publish(topics, {"source": "careerdb", "entity": ent, "id": eid, "actor": r["actor"],
                                  "summary": f"{r['actor']}: {summarize_event(r)}"[:200],
                                  "at": iso(r["at"]), "agent": r["actor"] != self.s.actor})

    def _kanban_signature(self) -> tuple | None:
        try:
            st = os.stat(self.s.kanban_db)
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_size, os.path.exists(f"{self.s.kanban_db}-wal"))

    async def _poll_kanban(self) -> None:
        sig = self._kanban_signature()
        if sig is None:
            self._kanban_last = {"task_events": None, "task_comments": None}
            self._kanban_sig = None
            return
        # Snapshot files are replaced by rename (new inode/mtime) in DELETE journal mode; a WAL file
        # means a live db whose main file does not change on commit, so always query in that case.
        if sig == self._kanban_sig and not sig[3]:
            return
        self._kanban_sig = sig
        for table in ("task_events", "task_comments"):
            rows = await self.repo.kanban(f"SELECT MAX(id) m FROM {table}")
            if not rows:
                continue
            mx = rows[0]["m"] or 0
            last = self._kanban_last[table]
            if last is None or mx < last:
                self._kanban_last[table] = mx
                continue
            if mx == last:
                continue
            extra = "e.kind kind" if table == "task_events" else "e.author actor_, 'comment' kind"
            evs = await self.repo.kanban(
                f"SELECT e.id, e.task_id, {extra}, t.assignee, t.title FROM {table} e "
                f"LEFT JOIN tasks t ON t.id=e.task_id WHERE e.id>? ORDER BY e.id LIMIT 500", [last])
            self._kanban_last[table] = evs[-1]["id"] if evs else mx
            self.repo.invalidate()
            for e in evs:
                if e["kind"] in QUIET_KINDS:
                    continue
                who = e["assignee"] or "kanban"
                topics = ["kanban", "activity", "overview", f"lane-{topic_id(who)}", f"task-{topic_id(e['task_id'])}"]
                self.publish(topics, {"source": "kanban", "entity": "task", "id": e["task_id"], "actor": who,
                                      "summary": f"{who}: {e['kind']} · {e['title'] or e['task_id']}"[:200],
                                      "agent": True})
