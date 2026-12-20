from __future__ import annotations

from .conftest import LOGIN


async def test_no_header_403(client):
    assert (await client.http.get("/")).status_code == 403


async def test_wrong_login_403(client):
    r = await client.http.get("/", headers={"Tailscale-User-Login": "mallory@example.com"})
    assert r.status_code == 403


async def test_bad_host_403(client):
    r = await client.http.get("/", headers={"Tailscale-User-Login": LOGIN, "Host": "evil.example.com"})
    assert r.status_code == 403


async def test_post_without_csrf_403(client):
    r = await client.post("/jobs/1/status", {"status": "shortlisted"}, csrf=False)
    assert r.status_code == 403


async def test_post_bad_csrf_403(client):
    await client.get("/")
    r = await client.post("/jobs/1/status", {"status": "shortlisted"}, headers={"X-CSRF-Token": "x" * 43})
    assert r.status_code == 403


async def test_post_without_login_403(client):
    await client.get("/")
    tok = client.http.cookies.get("careerops_csrf")
    r = await client.http.post("/jobs/1/status", data={"status": "shortlisted"}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 403


async def test_security_headers_and_cookie(client):
    r = await client.get("/")
    h = r.headers
    assert "default-src 'self'" in h["content-security-policy"] and "script-src 'self'" in h["content-security-policy"]
    assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "no-referrer"
    sc = h["set-cookie"]
    assert "SameSite=Strict" in sc and "Secure" in sc and "HttpOnly" not in sc


async def test_no_inline_script_or_handlers(client):
    import re
    for p in ("/", "/contacts/1", "/jobs/1", "/ops"):
        html = (await client.get(p)).text
        assert not re.search(r"<script(?![^>]*\bsrc=)", html)
        assert not re.search(r"\son[a-z]+\s*=", html)
        assert "style=" not in html


async def test_rate_limit(env):
    from httpx import ASGITransport, AsyncClient

    from careerops.app import create_app

    from .conftest import Client, make_settings
    application = create_app(make_settings(env, post_rate_limit=3))
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="https://testserver") as http:
            c = Client(http)
            codes = [(await c.post("/jobs/1/notes", {"notes": f"n{i}"})).status_code for i in range(5)]
            assert 429 in codes and codes[0] == 200


async def _status(env, host, fwd, **overrides):
    from httpx import ASGITransport, AsyncClient

    from careerops.app import create_app

    from .conftest import make_settings
    application = create_app(make_settings(env, allowed_hosts="hermes.example.ts.net", **overrides))
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="https://testserver") as http:
            headers = {"Tailscale-User-Login": LOGIN, "Host": host}
            if fwd:
                headers["X-Forwarded-Host"] = fwd
            return (await http.get("/", headers=headers)).status_code


async def test_forwarded_host_only_when_trusted(env):
    # tailscale serve -> unix socket: Host is localhost, real name in X-Forwarded-Host
    assert await _status(env, "localhost", "hermes.example.ts.net", trust_forwarded_host=True) == 200
    assert await _status(env, "localhost", "hermes.example.ts.net") == 403          # not trusted by default
    assert await _status(env, "localhost", "evil.example.com", trust_forwarded_host=True) == 403
    assert await _status(env, "localhost", None, trust_forwarded_host=True) == 403
