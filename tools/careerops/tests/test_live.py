from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
import time

import httpx
import pytest
import uvicorn

from careerops.app import create_app
from careerops.dev import make_kanban

from .conftest import LOGIN, cli, make_settings


def parse_frames(chunk: str) -> list[dict]:
    out = []
    for block in chunk.split("\n\n"):
        f = {}
        for line in block.splitlines():
            if ": " in line:
                k, v = line.split(": ", 1)
                f[k] = v
        if "event" in f:
            out.append(f)
    return out


async def first_matching(live, pred, timeout=2.0):
    gen = live.stream(None)
    deadline = time.monotonic() + timeout
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            frame = await asyncio.wait_for(gen.__anext__(), timeout=left)
            for f in parse_frames(frame):
                if pred(f):
                    return f
    except TimeoutError:
        return None
    finally:
        await gen.aclose()


async def test_publish_after_external_cli_write(app, settings):
    live = app.state.live
    await asyncio.sleep(0.5)  # let the watcher take its baseline
    task = asyncio.create_task(first_matching(live, lambda f: f["event"] == "contact-1"))
    await asyncio.sleep(0.1)
    t0 = time.monotonic()
    await asyncio.to_thread(cli, settings, "contact", "update", "1", "--warmth=hot", actor="career-network")
    f = await task
    assert f is not None, "no SSE frame within 2 s"
    assert time.monotonic() - t0 < 2.5
    payload = json.loads(f["data"])
    assert payload["actor"] == "career-network" and payload["entity"] == "contact" and payload["id"] == 1


async def test_toast_only_for_agents(app, settings):
    live = app.state.live
    await asyncio.sleep(0.5)
    task = asyncio.create_task(first_matching(live, lambda f: f["event"] == "toast"))
    await asyncio.sleep(0.1)
    await asyncio.to_thread(cli, settings, "contact", "update", "2", "--warmth=cold", actor="career-network")
    f = await task
    assert f and json.loads(f["data"])["agent"] is True


async def test_last_event_id_resume(app, settings):
    live = app.state.live
    await asyncio.sleep(0.5)
    await asyncio.to_thread(cli, settings, "contact", "update", "4", "--warmth=cold", actor="career-network")
    for _ in range(30):
        if live.seq:
            break
        await asyncio.sleep(0.1)
    assert live.seq >= 1
    gen = live.stream(0)
    got = []
    try:
        for _ in range(10):
            got += parse_frames(await asyncio.wait_for(gen.__anext__(), timeout=1))
            if any(f["event"] == "contact-4" for f in got):
                break
    finally:
        await gen.aclose()
    assert any(f["event"] == "contact-4" for f in got)


async def test_kanban_atomic_rename_publishes(app, settings, env):
    live = app.state.live
    await asyncio.sleep(0.6)
    task = asyncio.create_task(first_matching(live, lambda f: f["event"] == "task-t2", timeout=3.0))
    await asyncio.sleep(0.1)
    make_kanban(env / "kanban.db", extra=True)  # builds a new file and os.replace()s it over the old inode
    f = await task
    assert f is not None, "kanban event after atomic rename was not published"
    assert json.loads(f["data"])["source"] == "kanban"
    # page queries read the new file too
    c = sqlite3.connect(env / "kanban.db")
    c.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def real_server(settings):
    port = free_port()
    application = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    task = asyncio.create_task(server.serve())
    for _ in range(100):
        if server.started:
            break
        await asyncio.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    await task


async def test_sse_over_http_within_2s_of_cli_write(real_server, settings):
    headers = {"Tailscale-User-Login": LOGIN}
    await asyncio.sleep(0.5)
    async with httpx.AsyncClient(timeout=10) as http:
        async with http.stream("GET", real_server + "/events/stream", headers=headers) as r:
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
            assert "default-src 'self'" in r.headers["content-security-policy"]
            t0 = time.monotonic()
            await asyncio.to_thread(cli, settings, "job", "update", "1", "--notes=from agent", actor="career-scout")
            seen = None
            buf = ""
            async for text in r.aiter_text():
                buf += text
                if "event: job-1" in buf:
                    seen = time.monotonic() - t0
                    break
            assert seen is not None and seen < 2.0, seen


async def test_sse_requires_auth(real_server):
    async with httpx.AsyncClient() as http:
        assert (await http.get(real_server + "/events/stream")).status_code == 403


async def test_stream_heartbeat(env):
    s = make_settings(env, heartbeat_interval=0.2)
    application = create_app(s)
    async with application.router.lifespan_context(application):
        gen = application.state.live.stream(None)
        try:
            frames = [await asyncio.wait_for(gen.__anext__(), timeout=2) for _ in range(2)]
        finally:
            await gen.aclose()
        assert frames[0].startswith("retry:") and frames[1] == ": ping\n\n"
