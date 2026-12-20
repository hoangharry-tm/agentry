"""Wave 9 transport: versioned static tree, gzip (never SSE), block-only live fragments + ETag/304, HX-Trigger on writes."""
from __future__ import annotations

import gzip
import re

import httpx
import pytest

from careerops.app import static_build

from .conftest import LOGIN

H = {"Tailscale-User-Login": LOGIN}
LIVE_HX = {**H, "HX-Request": "true", "HX-Target": "live"}
IMMUTABLE = "public, max-age=31536000, immutable"


# ----------------------------------------------------------------------------- static

async def test_build_is_stable_and_ten_hex(app):
    b = app.state.static_build
    assert re.fullmatch(r"[0-9a-f]{10}", b)
    from careerops.settings import PKG
    assert static_build(PKG / "static") == b


async def test_asset_global_points_at_the_build(app):
    asset = app.state.templates.env.globals["asset"]
    assert asset("js/main.js") == f"/static/v/{app.state.static_build}/js/main.js"
    assert asset("/css/type.css") == f"/static/v/{app.state.static_build}/css/type.css"


async def test_current_build_is_immutable(client, app):
    r = await client.get(f"/static/v/{app.state.static_build}/js/main.js")
    assert r.status_code == 200 and r.headers["cache-control"] == IMMUTABLE
    assert "javascript" in r.headers["content-type"]


async def test_old_build_is_served_but_not_immutable(client):
    r = await client.get("/static/v/0123456789/js/main.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
    assert "immutable" not in r.headers["cache-control"]


async def test_plain_static_is_no_cache_with_etag_revalidation(client):
    r = await client.get("/static/css/type.css", headers=H)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache" and r.headers.get("etag")
    r2 = await client.get("/static/css/type.css", headers={**H, "If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304 and r2.headers["cache-control"] == "no-cache"


async def test_versioned_etag_revalidates_too(client, app):
    url = f"/static/v/{app.state.static_build}/css/type.css"
    r = await client.get(url, headers=H)
    r2 = await client.get(url, headers={**H, "If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304 and r2.headers["cache-control"] == IMMUTABLE


@pytest.mark.parametrize("path", [
    "/static/../app.py", "/static/%2e%2e/app.py", "/static/..%2fapp.py", "/static/css/../../app.py",
    "/static/css/%2e%2e/%2e%2e/app.py", "/static/v/{b}/../../app.py", "/static/v/{b}/%2e%2e/%2e%2e/app.py",
    "/static/v/{b}/..%2f..%2fapp.py", "/static/v/{b}/css/../../../settings.py", "/static/v/zzzzzzzzzz/../../app.py",
])
async def test_static_traversal_is_impossible(client, app, path):
    r = await client.get(path.format(b=app.state.static_build))
    assert r.status_code in (400, 404) and "create_app" not in r.text and "class Settings" not in r.text


async def test_missing_versioned_file_404_without_immutable(client, app):
    r = await client.get(f"/static/v/{app.state.static_build}/js/nope.js")
    assert r.status_code == 404 and "immutable" not in r.headers.get("cache-control", "")


async def test_pages_use_versioned_urls(client, app):
    html = (await client.get("/")).text
    assert f"/static/v/{app.state.static_build}/" in html


# ----------------------------------------------------------------------------- gzip

async def test_html_is_gzipped_when_accepted(client):
    r = await client.get("/contacts", headers={**H, "Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and "Accept-Encoding" in r.headers["vary"]
    assert "<html" in r.text  # httpx decoded it
    r2 = await client.get("/contacts", headers={**H, "Accept-Encoding": "identity"})
    assert "content-encoding" not in r2.headers and r2.num_bytes_downloaded > r.num_bytes_downloaded * 2


async def test_json_css_js_gzipped_small_not(client, app):
    r = await client.get(f"/static/v/{app.state.static_build}/css/components.css", headers={"Accept-Encoding": "gzip", **H})
    assert r.headers.get("content-encoding") == "gzip"
    hz = await client.get("/healthz", headers={"Accept-Encoding": "gzip", **H})
    assert "content-encoding" not in hz.headers  # under minimum_size


async def test_event_stream_is_not_gzipped_and_streams(app):
    """Raw ASGI call: the first SSE chunk arrives immediately and uncompressed, even with Accept-Encoding: gzip."""
    import asyncio
    sent: list[dict] = []
    got_body = asyncio.Event()

    async def send(msg):
        sent.append(msg)
        if msg["type"] == "http.response.body" and msg.get("body"):
            got_body.set()

    disconnect = asyncio.Event()

    async def receive():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "https",
             "path": "/events/stream", "raw_path": b"/events/stream", "query_string": b"", "root_path": "",
             "headers": [(b"host", b"testserver"), (b"accept-encoding", b"gzip"), (b"tailscale-user-login", LOGIN.encode())],
             "client": ("127.0.0.1", 1), "server": ("testserver", 443), "state": {}}
    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(got_body.wait(), 5)
    finally:
        disconnect.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    start = next(m for m in sent if m["type"] == "http.response.start")
    hdrs = {k.lower(): v for k, v in start["headers"]}
    assert start["status"] == 200 and hdrs[b"content-type"].startswith(b"text/event-stream")
    assert b"content-encoding" not in hdrs
    first = next(m["body"] for m in sent if m["type"] == "http.response.body" and m.get("body"))
    assert not first.startswith(b"\x1f\x8b")  # not a gzip stream
    assert b"retry" in first or b"event" in first or first.startswith((b":", b"id", b"data"))


def test_gzip_roundtrip_helper():
    assert gzip.decompress(gzip.compress(b"x")) == b"x"


# ----------------------------------------------------------------------------- fragments

PAGES = ["/", "/contacts", "/jobs", "/jobs/1", "/contacts/1", "/ops", "/activity", "/companies", "/companies/1",
         "/contacts?layout=board", "/jobs?view=table", "/companies?layout=board"]


def _live_of(full: str) -> str:
    i = full.index('<div id="live"')
    return full[i:]


@pytest.mark.parametrize("path", PAGES)
async def test_fragment_is_just_the_live_block(client, path):
    full = (await client.get(path, headers=H)).text
    r = await client.get(path, headers=LIVE_HX)
    assert r.status_code == 200
    frag = r.text.strip()
    assert frag.startswith('<div id="live"') and frag.endswith("</div>")
    assert "<html" not in frag and "<head>" not in frag and 'id="counters"' not in frag and "Career Ops</title>" not in frag
    assert len(frag) < len(full)
    assert frag in full  # byte-identical to the region the full page carries (macros imported at top level resolved)
    assert "UndefinedError" not in frag and "Undefined" not in frag
    assert r.headers["cache-control"] == "no-store" and r.headers["etag"].startswith('W/"')
    assert "HX-Target" in r.headers["vary"]


@pytest.mark.parametrize("hdrs", [
    {"HX-Request": "true", "HX-Target": "live", "HX-Boosted": "true"},   # boosted nav: full page
    {"HX-Request": "true", "HX-Target": "main"},
    {"HX-Request": "true"},
    {"HX-Target": "live"},
])
async def test_other_requests_get_the_full_page(client, hdrs):
    r = await client.get("/contacts", headers={**H, **hdrs})
    assert "<html" in r.text and r.headers["cache-control"] == "no-store" and "etag" not in r.headers
    assert "HX-Target" in r.headers["vary"]


@pytest.mark.parametrize("path", ["/", "/contacts", "/jobs/1"])
async def test_etag_304_without_body(client, path):
    r = await client.get(path, headers=LIVE_HX)
    et = r.headers["etag"]
    r2 = await client.get(path, headers={**LIVE_HX, "If-None-Match": et})
    assert r2.status_code == 304 and r2.content == b"" and r2.headers["etag"] == et
    assert r2.headers["cache-control"] == "no-store"
    r3 = await client.get(path, headers={**LIVE_HX, "If-None-Match": 'W/"nope", ' + et})
    assert r3.status_code == 304
    r4 = await client.get(path, headers={**LIVE_HX, "If-None-Match": 'W/"nope"'})
    assert r4.status_code == 200 and r4.headers["etag"] == et


async def test_etag_changes_when_content_changes(client):
    r = await client.get("/jobs/1", headers=LIVE_HX)
    assert (await client.post("/jobs/1/notes", {"notes": "fragment etag changes"})).status_code == 200
    r2 = await client.get("/jobs/1", headers={**LIVE_HX, "If-None-Match": r.headers["etag"]})
    assert r2.status_code == 200 and r2.headers["etag"] != r.headers["etag"] and "fragment etag changes" in r2.text


async def test_fragment_still_requires_auth(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as c:
        r = await c.get("/contacts", headers={"HX-Request": "true", "HX-Target": "live"})
    assert r.status_code in (401, 403)


# ----------------------------------------------------------------------------- HX-Trigger on writes

OK_POSTS = [
    ("/jobs/new", {"company": "TrigCo", "title": "Intern", "url": "https://example.com/trig-1"}),
    ("/jobs/1/status", {"status": "shortlisted"}),
    ("/jobs/2/notes", {"notes": "n"}),
    ("/jobs/3/edit", {"status": "shortlisted", "notes": "x"}),
    ("/drafts/1/status", {"status": "approved"}),
    ("/contacts/1/edit", {"warmth": "hot", "o_warmth": "cold"}),
    ("/contacts/1/edit", {"ui": "drawer", "warmth": "warm", "o_warmth": "hot"}),
    ("/contacts/3/next", {"op": "snooze_3", "o_next_action": "a", "o_next_action_date": "2026-11-01"}),
    ("/contacts/2/interaction", {"channel": "call", "direction": "in", "summary": "quick call"}),
    ("/contacts/2/interaction", {"ui": "composer", "channel": "call", "direction": "in", "summary": "again"}),
    ("/contacts/2/cadence", {"choice": "30"}),
    ("/contacts/1/links", {"other": "2", "kind": "knows", "note": "met"}),
    ("/contacts/1/links/new", {"name": "Trig Newperson", "company": "Stripe", "kind": "knows"}),
    ("/companies/1/edit", {"priority": "2", "o_priority": "1"}),
    ("/companies/1/edit", {"ui": "drawer", "industry": "Trig", "o_industry": "x"}),
    ("/views", {"page": "contacts", "name": "Trig view", "query": "view=hot"}),
    ("/bulk/contacts", {"ids": ["1"], "action": "warmth", "value": "warm"}),
]
BAD_POSTS = [
    ("/jobs/new", {"company": "", "title": "x", "url": "ftp://nope"}),
    ("/jobs/99999/status", {"status": "shortlisted"}),
    ("/jobs/1/status", {"status": "bogus"}),
    ("/jobs/9999/submitted", {}),
    ("/jobs/1/notes", {"notes": "x" * 6000}),
    ("/jobs/1/edit", {"status": "nope"}),
    ("/drafts/9999/status", {"status": "approved"}),
    ("/contacts/1/edit", {"stage": "bogus"}),
    ("/contacts/1/edit", {"ui": "drawer", "stage": "bogus"}),
    ("/contacts/3/next", {"op": "bogus"}),
    ("/contacts/2/interaction", {"channel": "nope"}),
    ("/contacts/2/interaction", {"ui": "composer", "channel": "nope"}),
    ("/contacts/2/cadence", {"choice": "custom"}),
    ("/contacts/1/links", {"other": "1", "kind": "knows"}),
    ("/contacts/1/unlink", {"a": "5", "b": "6", "kind": "knows"}),
    ("/contacts/1/links/edit", {"a": 1, "b": 99, "kind": "knows", "new_kind": "knows"}),
    ("/contacts/1/links/new", {"name": "", "kind": "knows"}),
    ("/companies/1/edit", {"priority": "9"}),
    ("/companies/9999/edit", {"priority": "1"}),
    ("/views", {"page": "nope", "name": "x", "query": ""}),
    ("/views", {"page": "contacts", "name": "", "query": ""}),
    ("/views/99999/delete", {}),
    ("/bulk/contacts", {"action": "stage", "value": "dormant"}),
    ("/bulk/undo/nope", {}),
]


@pytest.mark.parametrize("path,data", OK_POSTS)
async def test_successful_writes_trigger_co_refresh(client, path, data):
    r = await client.post(path, data)
    assert r.status_code == 200, (path, r.status_code, r.text[:200])
    assert r.headers.get("hx-trigger") == "co-refresh"


async def test_mark_submitted_triggers(client, settings):
    from .conftest import cli
    cli(settings, "job", "status", "1", "ready_to_submit")
    r = await client.post("/jobs/1/submitted")
    assert r.status_code == 200 and r.headers.get("hx-trigger") == "co-refresh"
    r = await client.post("/jobs/1/submitted")  # already applied
    assert r.status_code == 409 and "hx-trigger" not in r.headers


@pytest.mark.parametrize("path,data", BAD_POSTS)
async def test_failed_writes_do_not_trigger(client, path, data):
    r = await client.post(path, data)
    assert r.status_code >= 400, (path, r.status_code, r.text[:200])
    assert "hx-trigger" not in r.headers


async def test_connection_and_view_deletes_trigger(client):
    await client.post("/contacts/1/links", {"other": "2", "kind": "introduced_by", "note": "via"})
    r = await client.post("/contacts/1/unlink", {"a": "1", "b": "2", "kind": "introduced_by"})
    assert r.status_code == 200 and r.headers.get("hx-trigger") == "co-refresh"
    await client.post("/views", {"page": "contacts", "name": "Gone", "query": "view=hot"})
    from careerops import filters as flt
    assert "contacts" in flt.PAGES
    rows = [v for v in client.http._transport.app.state.state.views("contacts") if v["name"] == "Gone"]
    r = await client.post(f"/views/{rows[0]['id']}/delete", {"query": ""})
    assert r.status_code == 200 and r.headers.get("hx-trigger") == "co-refresh"


async def test_post_endpoints_are_all_covered(app):
    """Adding a POST route without adding it to the tables above fails here (so it cannot forget the trigger)."""
    covered = set()
    for path, _ in OK_POSTS + BAD_POSTS + [("/contacts/1/unlink", 0), ("/views/1/delete", 0), ("/bulk/undo/x", 0),
                                          ("/contacts/1/links/edit", 0), ("/jobs/1/submitted", 0)]:
        covered.add(re.sub(r"/\d+(?=/|$)", "/{}", path))
    routes = set()
    for r in app.routes:
        if "POST" in (getattr(r, "methods", None) or ()) and not r.path.startswith("/api/ext"):
            routes.add(re.sub(r"\{[^}]+\}", "{}", r.path))
    covered = {re.sub(r"/(nope|x)$", "/{}", p) for p in covered}
    assert routes <= covered, sorted(routes - covered)


async def test_get_and_ext_responses_never_trigger(client):
    for path in ("/", "/contacts", "/jobs/1"):
        assert "hx-trigger" not in (await client.get(path)).headers
