from __future__ import annotations

import json
import time

from careerops import ops

from .conftest import LOGIN


def write_health(env, generated_at=None, signals=None, overall="warn"):
    d = env / "home" / "company" / "state"
    d.mkdir(parents=True, exist_ok=True)
    (d / "ops-health.json").write_text(json.dumps({
        "generated_at": generated_at if generated_at is not None else int(time.time()), "overall": overall,
        "signals": signals if signals is not None else [
            {"id": "backup", "status": "ok", "reason": "last good backup 3h ago"},
            {"id": "courier:hq-system", "status": "crit", "reason": "2 unsent file(s), oldest 4h"},
            {"id": "sandbox.drift", "status": "warn", "reason": "1/2 sandbox(es) on a stale image: s2"},
            {"id": "host.mem", "status": "bogus", "reason": "<script>x</script>"}]}))


async def test_health_requires_login(client):
    r = await client.get("/health", headers={})
    assert r.status_code in (401, 403)


async def test_health_renders_signals_worst_first(client, env):
    write_health(env)
    r = await client.get("/health")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    t = r.text
    assert "courier:hq-system" in t and "stale image" in t
    assert t.index("courier:hq-system") < t.index("sandbox.drift") < t.index("backup")   # crit, warn, then ok
    assert "<script>x</script>" not in t and "&lt;script&gt;" in t                      # autoescaped, unknown status tolerated
    assert "Health data is stale" not in t


async def test_health_stale_and_missing(client, env):
    write_health(env, generated_at=int(time.time()) - 3 * 3600)
    assert "Health data is stale" in (await client.get("/health")).text
    (env / "home" / "company" / "state" / "ops-health.json").unlink()
    r = await client.get("/health")
    assert r.status_code == 200 and "No health snapshot available" in r.text


async def test_health_fragment_refresh_and_poll_attr(client, env):
    write_health(env)
    full = await client.get("/health")
    assert "every 30s" in full.text and 'id="live"' in full.text
    frag = await client.get("/health", headers={"Tailscale-User-Login": LOGIN, "HX-Request": "true", "HX-Target": "live"})
    assert frag.status_code == 200 and "<header" not in frag.text and "courier:hq-system" in frag.text


def test_health_doc_garbage_is_unknown(settings, env):
    d = env / "home" / "company" / "state"
    d.mkdir(parents=True, exist_ok=True)
    (d / "ops-health.json").write_text("{not json")
    assert ops.health(settings)["known"] is False
