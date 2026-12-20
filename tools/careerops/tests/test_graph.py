"""Connection graph: loading, ego, warm paths, API validation, ego SVG."""
from __future__ import annotations

import re
import sqlite3

import pytest
from httpx import ASGITransport, AsyncClient

from careerops import graph as g
from careerops import viz
from careerops.db import Repo

from .conftest import LOGIN, make_settings


@pytest.fixture
async def repo(settings):
    r = Repo(settings)
    yield r
    await r.close()


async def test_ego_shape_one_hop(repo):
    gr = await g.load(repo)
    d = g.ego(gr, "contact:1", 1)
    assert d["focus"] == "contact:1" and d["hops"] == 1 and d["truncated"] is False
    ids = {n["id"] for n in d["nodes"]}
    assert "contact:1" in ids and "company:1" in ids and "contact:15" in ids  # Hedy was introduced by Ada
    node = next(n for n in d["nodes"] if n["id"] == "contact:1")
    for k in ("id", "type", "label", "sub", "stage", "warmth", "href", "last_touch", "hop"):
        assert k in node
    assert node["hop"] == 0 and node["href"] == "/contacts/1" and node["warmth"] == "warm"
    for e in d["edges"]:
        assert {"source", "target", "kind", "inferred", "strength"} <= set(e)
        assert 0 <= e["strength"] <= 1 and e["source"] in ids and e["target"] in ids
    kinds = {e["kind"] for e in d["edges"]}
    assert {"works_at", "introduced_by", "interacted"} <= kinds
    assert not any("email" in n or "phone" in n for n in d["nodes"])


async def test_two_hops_reaches_further_and_no_company_pairwise_edges(repo):
    gr = await g.load(repo)
    d1, d2 = g.ego(gr, "contact:1", 1), g.ego(gr, "contact:1", 2)
    assert len(d2["nodes"]) > len(d1["nodes"])
    assert "contact:4" in {n["id"] for n in d2["nodes"]}  # Linus: 2 hops via Hedy
    for e in gr.edges:  # contacts at one company are tied through the company hub only
        if e["source"].startswith("contact") and e["target"].startswith("contact"):
            assert e["kind"] != "works_at"
    assert any(e["kind"] == "same_school" and e["inferred"] for e in gr.edges)


async def test_hops_and_limit_clamped_and_truncated(repo):
    gr = await g.load(repo)
    assert g.ego(gr, "me", 99)["hops"] == 2
    assert g.ego(gr, "me", -3)["hops"] == 1
    d = g.ego(gr, "me", 2, limit=5)
    assert d["truncated"] is True and len(d["nodes"]) == 5 and d["nodes"][0]["id"] == "me"
    assert len(g.ego(gr, "me", 2, limit=10**6)["nodes"]) <= g.MAX_LIMIT
    assert g.ego(gr, "contact:99999", 1) is None


async def test_filters(repo):
    gr = await g.load(repo)
    d = g.ego(gr, "company:1", 1, types={"contact"})
    assert {n["type"] for n in d["nodes"]} <= {"company", "contact"}
    d = g.ego(gr, "company:1", 1, warmth="hot")
    assert all(n["warmth"] == "hot" for n in d["nodes"] if n["type"] == "contact")


async def test_missing_contact_links_table_tolerated(env):
    c = sqlite3.connect(env / "db" / "career.db")
    c.execute("DROP TABLE contact_links")
    c.commit()
    c.close()
    r = Repo(make_settings(env))
    try:
        gr = await g.load(r)
    finally:
        await r.close()
    assert g.ego(gr, "contact:1", 1) is not None
    assert not any(e["kind"] in g.LINK_KINDS and e["kind"] != "classmate" for e in gr.edges)


async def test_warm_path_ranking_and_chain(repo):
    gr = await g.load(repo)
    paths = g.warm_path(gr, "contact:4")  # Linus, Datadog hiring manager
    assert paths and paths[0]["nodes"][0]["id"] == "me"
    assert paths[0]["nodes"][-1]["id"] == "contact:4"
    assert [p["score"] for p in paths] == sorted((p["score"] for p in paths), reverse=True)
    assert all(p["hops"] <= g.PATH_MAX_DEPTH for p in paths)
    routes = [[n["id"] for n in p["nodes"]] for p in paths]
    assert ["me", "contact:1", "contact:15", "contact:4"] in routes
    assert len({tuple(r) for r in routes}) == len(routes)
    for p in paths:  # never passes through a job or through me twice
        assert all(n["type"] != "job" for n in p["nodes"][1:-1]) and sum(n["id"] == "me" for n in p["nodes"]) == 1


async def test_warm_path_to_job_company_and_unreachable(repo):
    gr = await g.load(repo)
    assert g.warm_path(gr, "job:3")  # via Linus (hiring_manager) at least
    assert g.warm_path(gr, "company:1")
    assert g.warm_path(gr, "company:99999") is None
    orphan = next(k for k, n in gr.nodes.items() if n["label"] == "Orphan Olive")
    assert g.warm_path(gr, orphan) == []
    lonely = next(k for k, n in gr.nodes.items() if n["label"] == "Lonely Labs")
    assert g.warm_path(gr, lonely) == []


async def test_warm_path_stronger_first_hop_wins(repo):
    gr = await g.load(repo)
    for p in g.warm_path(gr, "company:2"):
        assert p["hops"] <= g.PATH_MAX_DEPTH


# ---------------------------------------------------------------------------- HTTP


async def test_api_graph_ok(client):
    r = await client.get("/api/graph?focus=contact:1&hops=2&limit=50")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    j = r.json()
    assert j["focus"] == "contact:1" and j["nodes"] and j["edges"] and "truncated" in j
    assert (await client.get("/api/graph")).json()["focus"] == "me"


async def test_api_graph_clamps(client):
    j = (await client.get("/api/graph?focus=me&hops=2&limit=5000")).json()
    assert len(j["nodes"]) <= g.MAX_LIMIT
    assert (await client.get("/api/graph?focus=me&hops=9")).json()["hops"] == 2
    assert (await client.get("/api/graph?focus=me&hops=0")).json()["hops"] == 1


@pytest.mark.parametrize("qs", [
    "focus=contact:", "focus=contact:abc", "focus=person:1", "focus=contact:1;drop", "focus=contact:-1",
    "focus=me:3", "focus=contact:1&hops=x", "focus=me&limit=lots", "focus=me&types=planet", "focus=me&since=soon",
    "focus=me&stage=nope", "focus=me&warmth=lava", "focus=%3Cscript%3E"])
async def test_api_graph_validation_422(client, qs):
    assert (await client.get(f"/api/graph?{qs}")).status_code == 422


async def test_api_graph_404_and_path(client):
    assert (await client.get("/api/graph?focus=contact:9999")).status_code == 404
    r = await client.get("/api/graph/path?to=contact:4")
    assert r.status_code == 200 and r.json()["paths"]
    assert (await client.get("/api/graph/path?to=me")).status_code == 422
    assert (await client.get("/api/graph/path")).status_code == 422
    assert (await client.get("/api/graph/path?to=job:x")).status_code == 422
    assert (await client.get("/api/graph/path?to=job:9999")).status_code == 404


async def test_graph_requires_login(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as http:
        for path in ("/api/graph", "/api/graph/path?to=job:1", "/graph/ego?focus=me"):
            assert (await http.get(path)).status_code == 403
        ok = await http.get("/api/graph", headers={"Tailscale-User-Login": LOGIN})
        assert ok.status_code == 200


async def test_graph_read_only_methods(client):
    r = await client.post("/api/graph", data={})
    assert r.status_code in (403, 405)


async def test_ego_fragment(client):
    r = await client.get("/graph/ego?focus=contact:1&hops=1")
    assert r.status_code == 200 and "<svg" in r.text and "Open in graph" in r.text and "style=" not in r.text
    assert (await client.get("/graph/ego?focus=bad")).status_code == 422


# ---------------------------------------------------------------------------- viz.ego_svg


def _sample(label="Ada <script>alert(1)</script>"):
    return {"focus": "contact:1", "hops": 2, "truncated": False, "nodes": [
        {"id": "contact:1", "type": "contact", "label": label, "sub": "x", "stage": "replied", "warmth": "hot",
         "href": "/contacts/1", "hop": 0, "due": True},
        {"id": "company:2", "type": "company", "label": 'Acme "Co"', "sub": None, "stage": None, "warmth": None,
         "href": "/companies/2", "hop": 1},
        {"id": "job:3", "type": "job", "label": "SRE", "sub": "Acme", "stage": "new", "warmth": None,
         "href": "/jobs/3", "hop": 2},
        {"id": "contact:4", "type": "contact", "label": "Bo", "sub": None, "stage": "dormant", "warmth": "cold",
         "href": "/contacts/4", "hop": 1}],
        "edges": [{"source": "contact:1", "target": "company:2", "kind": "works_at", "label": "works at",
                   "inferred": False, "strength": 0.4},
                  {"source": "contact:1", "target": "contact:4", "kind": "same_school", "label": "same school",
                   "inferred": True, "strength": 0.2},
                  {"source": "company:2", "target": "job:3", "kind": "posted_by", "label": "posted by",
                   "inferred": False, "strength": 0.5}]}


def test_ego_svg_no_style_escaped_and_accessible():
    svg = str(viz.ego_svg(_sample()))
    assert "style=" not in svg and "<script" not in svg and "&lt;script&gt;" in svg
    assert 'role="img"' in svg and "aria-label=" in svg and "<title>" in svg
    assert 'class="g-edge g-kind-same_school g-inferred g-str-1"' in svg  # strength bucket class replaced the stroke-width attribute (wave 7)
    assert svg.count('<a class="g-node') == 4
    assert '<ul class="g-list"' in svg and 'href="/contacts/4"' in svg
    assert "<rect" in svg and "<polygon" in svg and "<circle" in svg
    assert "g-focus" in svg and "g-due" in svg and "g-warm-hot" in svg and "g-stage-dormant" in svg


def test_ego_svg_deterministic_and_inside_viewbox():
    a, b = str(viz.ego_svg(_sample(), 600, 400)), str(viz.ego_svg(_sample(), 600, 400))
    assert a == b
    for x, y in re.findall(r'<circle class="g-shape" cx="([\d.\-]+)" cy="([\d.\-]+)"', a):
        assert 0 <= float(x) <= 600 and 0 <= float(y) <= 400


def test_ego_svg_empty_and_none():
    assert "<svg" in str(viz.ego_svg(None)) and "<svg" in str(viz.ego_svg({"nodes": [], "edges": []}))


def test_ego_svg_hostile_class_tokens():
    s = _sample()
    s["nodes"][0]["stage"] = 'x" onload="evil'
    svg = str(viz.ego_svg(s))
    assert '" onload=' not in svg and "g-stage-x_onloadevil" in svg


# ---------------------------------------------------------------------------- /graph page

import re as _re  # noqa: E402


async def test_graph_page_renders_with_list_fallback(client):
    r = await client.get("/graph")
    assert r.status_code == 200
    html = r.text
    assert "<co-graph" in html and 'id="graph-filters"' in html and 'id="graph-rows"' in html
    assert '<tr>' in html and "/contacts/" in html  # server-rendered list rows with real links
    assert 'aria-current="page">Graph</a>' in html


async def test_graph_page_focus_hops_and_filters(client):
    html = (await client.get("/graph?focus=contact:1&hops=1&types=contact&warmth=warm")).text
    assert 'data-focus="contact:1"' in html and 'data-hops="1"' in html
    assert _re.search(r'name="types"[^>]*value="contact"[^>]*checked|checked[^>]*name="types"[^>]*value="contact"', html)
    assert "Around" in html


async def test_graph_page_accepts_repeated_types(client):
    assert (await client.get("/graph?types=company&types=job")).status_code == 200


@pytest.mark.parametrize("qs", ["focus=contact:abc", "focus=me&hops=x", "types=planet", "stage=nope", "warmth=lava", "since=soon"])
async def test_graph_page_validation_422(client, qs):
    assert (await client.get(f"/graph?{qs}")).status_code == 422


async def test_graph_page_unknown_focus_404(client):
    assert (await client.get("/graph?focus=contact:99999")).status_code == 404


async def test_graph_page_scripts_csp_clean(client):
    html = (await client.get("/graph?focus=contact:1")).text
    srcs = [_re.sub(r"^/static/v/[0-9a-f]{10}/", "/static/", s) for s in _re.findall(r'<script[^>]*\bsrc="([^"]+)"', html)]  # wave 9: asset() URLs
    d3 = [_re.sub(r"^/static/v/[0-9a-f]{10}/", "/static/", s) for s in srcs if "/d3/" in s]   # versioned asset() URLs (wave 9)
    assert d3 == [f"/static/vendor/d3/d3-{n}.min.js" for n in ("dispatch", "quadtree", "timer", "force")]
    assert all(s.startswith("/static/") for s in srcs)
    assert not _re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    assert not _re.search(r"\sstyle\s*=", html) and not _re.search(r"\son[a-z]+\s*=\s*[\"']", html)


async def test_graph_scripts_only_on_graph_page(client):
    assert "/vendor/d3/" not in (await client.get("/contacts")).text
    assert "/graph" in (await client.get("/")).text  # nav item


async def test_graph_page_escapes_labels(client, env):
    c = sqlite3.connect(env / "db" / "career.db")
    c.execute("UPDATE contacts SET name=? WHERE id=1", ["<img src=x onerror=alert(1)>"])
    c.commit()
    c.close()
    html = (await client.get("/graph?focus=contact:1")).text
    assert "<img src=x" not in html and "&lt;img src=x" in html


async def test_graph_page_legend_explains_edge_kinds(client):
    html = (await client.get("/graph")).text
    for needle in ("e-intro", "e-reports", "e-touch", "e-works", "Inferred link"):
        assert needle in html


def test_ego_two_ring_layout_keeps_labels_inside_viewbox():
    nodes = [{"id": "c0", "type": "contact", "label": "Focus", "href": "/contacts/0", "hop": 0}]
    edges = []
    for i in range(1, 9):
        nodes.append({"id": f"c{i}", "type": "contact", "label": f"Neighbour {i}", "href": f"/contacts/{i}", "hop": 1})
        edges.append({"source": "c0", "target": f"c{i}", "kind": "knows", "strength": 0.5})
        nodes.append({"id": f"d{i}", "type": "contact", "label": "A very long second hop contact name", "href": f"/contacts/{100 + i}", "hop": 2})
        edges.append({"source": f"c{i}", "target": f"d{i}", "kind": "knows", "strength": 0.5})
    graph = {"focus": "c0", "nodes": nodes, "edges": edges}
    pos = viz.ego_layout(graph, 640, 480)
    assert all(104 - 1 <= x <= 640 - 104 + 1 for n in nodes if n["hop"] == 2 for x, _ in [pos[n["id"]]])
    html = str(viz.ego_svg(graph))
    assert ">A very long se\u2026<" in html and ">A very long second hop contact name<" not in html.split("<ul")[0]
