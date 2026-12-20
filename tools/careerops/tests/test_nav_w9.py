"""Wave 9 phase 2: boosted navigation markup contracts (server side). Browser behaviour is verified with playwright-cli."""
import json
import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "src" / "careerops" / "static"
JS = STATIC / "js"
PAGES = ["/", "/contacts", "/jobs", "/ops", "/activity", "/companies"]


def _config(html: str) -> dict:
    m = re.search(r'name="htmx-config" content=\'([^\']*)\'', html)
    assert m
    return json.loads(m.group(1))


async def test_body_is_boosted_once_and_history_elt_is_app(client):
    html = (await client.get("/")).text
    assert re.search(r'<body[^>]*\bhx-boost="true"', html)
    assert html.count('hx-boost="true"') == 1
    assert re.search(r'<div id="app"[^>]*\bhx-history-elt', html)
    # the boost target is chosen in nav.js (beforeSwap), never inherited via attributes on a container
    assert "hx-select-oob" not in html.split("<main")[0]
    assert not re.search(r'<body[^>]*\bhx-(target|select|swap)=', html)


async def test_304_not_swapped_and_history_miss_reloads(client):
    cfg = _config((await client.get("/")).text)
    rh = cfg["responseHandling"]
    assert rh[0] == {"code": "304", "swap": False}
    assert {"code": "204", "swap": False} in rh
    assert cfg["refreshOnHistoryMiss"] is True
    assert cfg["allowEval"] is False and cfg["allowScriptTags"] is False


@pytest.mark.parametrize("path", ["/contacts", "/jobs", "/companies", "/activity", "/ops"])
async def test_live_refreshes_on_co_refresh(client, path):
    html = (await client.get(path)).text
    m = re.search(r'<div id="live"[^>]*hx-trigger="([^"]*)"', html)
    assert m, path
    assert "co-refresh from:body" in m.group(1)
    assert "co-refresh from:body throttle" not in m.group(1)
    assert "sse:" in m.group(1)
    assert 'hx-disinherit="hx-select hx-target hx-swap"' in html


@pytest.mark.parametrize("path", PAGES)
async def test_assets_use_versioned_urls(client, path):
    html = (await client.get(path)).text
    head = html.split("</head>")[0]
    urls = re.findall(r'(?:href|src)="(/static/[^"]+)"', head)
    assert urls
    assert all(re.match(r"/static/v/[0-9a-f]{10}/", u) for u in urls), urls
    assert any(u.endswith("/js/main.js") for u in urls)


async def test_graph_and_design_scripts_are_versioned(client):
    for path in ("/graph", "/_design"):
        r = await client.get(path)
        if r.status_code != 200:
            continue
        assert 'src="/static/vendor' not in r.text and 'href="/static/css/design.css"' not in r.text


async def test_progress_bar_and_announcer_exist_outside_history_elt(client):
    html = (await client.get("/")).text
    app_start = html.index('<div id="app"')
    assert html.index('id="nav-progress"') < app_start and html.index('id="nav-announce"') < app_start
    assert 'aria-live="polite"' in html[html.index('id="nav-announce"') - 10 : html.index('id="nav-announce"') + 120]


async def test_graph_csv_and_design_links_are_not_boostable(client):
    """nav.js decides on the path; keep the allow-list and the links in the templates in sync."""
    js = (JS / "features" / "nav.js").read_text()
    m = re.search(r"const PAGE = /(.*)/;", js)
    assert m
    page = re.compile(m.group(1))
    for ok in ["/", "/contacts", "/contacts/12", "/jobs", "/jobs/3", "/ops", "/ops/task/t_1", "/activity", "/companies", "/companies/4", "/search"]:
        assert page.match(ok), ok
    for bad in ["/graph", "/graph/ego", "/contacts.csv", "/_design", "/static/js/main.js", "/events/stream", "/jobs/3/file/resume",
                "/jobs/3/fill-plan", "/contacts/3/edit", "/bulk/contacts", "/api/graph", "/healthz", "/counters"]:
        assert not page.match(bad), bad
    html = (await client.get("/contacts")).text
    assert 'href="/graph"' in html and 'href="/contacts.csv' in html   # present, but outside the allow-list above


def test_navigation_is_one_helper_everywhere():
    for name in ("chords", "rows", "cmdk"):
        src = (JS / "features" / f"{name}.js").read_text()
        assert "navigate(" in src and 'from "./nav.js"' in src, name
        assert "location.assign(" not in src and "location.href =" not in src, name


def test_prefetch_only_boostable_gets_and_drops_on_writes():
    src = (JS / "features" / "prefetch.js").read_text()
    assert "boostUrl(a)" in src and "htmx:sseMessage" in src and "co-refresh" in src and '"get"' in src
    assert "eval(" not in src and "new Function" not in src
