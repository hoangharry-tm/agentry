"""Companies list / board / detail / edit (wave 8, W4)."""
from __future__ import annotations

import re

from careerops import companies_q as cq
from careerops import filters as flt

from .conftest import cli, event_rows


def _rows(html: str) -> list[str]:
    return re.findall(r'<tr data-row[^>]*data-href="/companies/(\d+)"', html)


async def _names(client, qs: str = "") -> list[str]:
    html = (await client.get("/companies" + qs)).text
    return re.findall(r'<td class="cell-primary"><a class="truncate" href="/companies/\d+" title="([^"]*)"', html)


def _n(names: list[str]) -> list[str]:
    return [x.split(" · ")[0] for x in names]


def test_spec_registered_for_views_and_bulk():
    assert flt.PAGES["companies"] is cq.COMPANY_SPEC
    assert cq.COMPANY_SPEC.from_sql == "companies co" and cq.COMPANY_SPEC.id_sql == "co.id"


async def test_list_columns_and_seed(client):
    html = (await client.get("/companies")).text
    assert len(_rows(html)) == 9
    for col in ("Priority", "Status", "Coverage", "Best warm path", "Open jobs", "Next deadline", "Best status", "Last touch"):
        assert f">{col}" in html or f"{col}<" in html
    assert 'data-bulk-bar' in html and 'data-bulk-check' in html and 'id="view-bar"' in html
    assert "Grace Hopper" in html and "Frances Allen" in html  # Wealthsimple two-hop path
    assert 'data-w="hot"' in html and "hot" in html and "cold" in html


async def test_every_filter_kind(client):
    assert set(_n(await _names(client, "?target_status=applying&target_status=interviewing"))) == {"Datadog", "Shopify", "Cloudflare", "Ramp"}
    assert len(await _names(client, "?priority=1")) == 3
    assert set(_n(await _names(client, "?target_status.op=empty"))) == {"Lonely Labs"}
    assert len(await _names(client, "?tier=1")) == 3
    assert len(await _names(client, "?industry=Fintech")) == 3
    assert len(await _names(client, "?location=Tor*")) == 2            # wildcard
    assert len(await _names(client, "?tags=fintech")) == 2
    assert len(await _names(client, "?tags=fintech&tags.op=none")) == 7
    assert len(await _names(client, "?ats_type=greenhouse")) == 3
    assert len(await _names(client, "?open_jobs=3&open_jobs.op=gte")) == 5
    assert set(_n(await _names(client, "?contacts=0&contacts.op=eq"))) == {"Quiet Quarry", "Bad Fit Inc", "Lonely Labs"}
    assert len(await _names(client, "?warm=1")) == 6 and len(await _names(client, "?warm=0")) == 3
    assert len(await _names(client, "?last_touch.op=empty")) == 3
    assert len(await _names(client, "?last_touch=30&last_touch.op=last")) == 6
    assert len(await _names(client, "?deadline=7&deadline.op=next")) == 3
    assert set(_n(await _names(client, "?name=S*"))) == {"Stripe", "Shopify"}
    assert set(_n(await _names(client, "?q=priority:1 -tag:fintech"))) == {"Cloudflare", "Datadog", "Stripe"}
    html = (await client.get("/companies?priority=1&warm=1")).text
    assert "chip-v" in html and "Has warm contact" in html


async def test_builtin_views(client, settings):
    assert len(_n(await _names(client, "?view=targets"))) == 6
    assert _n(await _names(client, "?view=untriaged")) == ["Lonely Labs"]
    assert await _names(client, "?view=nowarm") == []
    assert await _names(client, "?view=zero") == []
    # a targeting company with no warm contact, and one with open jobs but nobody known
    cli(settings, "company", "upsert", "--name=Cold Co", "--target-status=targeting")
    cli(settings, "company", "upsert", "--name=Jobs Only Co")
    cli(settings, "job", "add", "--company=Jobs Only Co", "--title=Intern", "--url=https://x.example.com/1", "--source=test")
    assert _n(await _names(client, "?view=nowarm")) == ["Cold Co"]
    assert _n(await _names(client, "?view=zero")) == ["Jobs Only Co"]


async def test_sort_and_unknown_params_are_safe(client):
    for qs in ("?sort=open_jobs&dir=desc", "?sort=deadline", "?sort=bogus;drop", "?priority=1;DROP", "?open_jobs=x", "?view=zzz"):
        assert (await client.get("/companies" + qs)).status_code == 200
    names = _n(await _names(client, "?sort=open_jobs&dir=desc"))
    assert names[0] == "Shopify"


async def test_board_columns_and_cards(client):
    html = (await client.get("/companies?layout=board")).text
    for col in ("Untriaged", "Researching", "Targeting", "Applying", "Interviewing", "Paused", "Not a fit"):
        assert f">{col}</a>" in html
    assert html.count('class="kcard co-card"') == 9 and "co-pips" in html
    assert "Grace Hopper" in html
    only = (await client.get("/companies?layout=board&priority=1")).text
    assert only.count('class="kcard co-card"') == 3


async def test_list_queries_do_not_grow_with_rows(client, app, settings):
    repo = app.state.repo
    orig = repo.career
    n = 0

    async def counting(*a, **k):
        nonlocal n
        n += 1
        return await orig(*a, **k)

    async def measure(path: str) -> int:
        nonlocal n
        repo.invalidate()
        n = 0
        repo.career = counting
        try:
            assert (await client.get(path)).status_code == 200
        finally:
            repo.career = orig
        return n

    before = (await measure("/companies?layout=board"), await measure("/companies"))
    for i in range(12):
        cli(settings, "company", "upsert", f"--name=Bulk Co {i}", "--target-status=targeting")
        cli(settings, "contact", "add", f"--name=P {i}", f"--company=Bulk Co {i}", "--warmth=warm")
    after = (await measure("/companies?layout=board"), await measure("/companies"))
    assert all(a - b <= 3 for a, b in zip(after, before, strict=True)), (before, after)  # a few conditional batches, never per row
    assert max(after) <= 24


async def test_batched_best_path_matches_paths_module(app):
    from careerops.paths import warm_paths_to_company
    repo = app.state.repo
    rows = await repo.career("SELECT id, name FROM companies")
    rows = await cq.enrich(repo, [{**r, "deadline": None} for r in rows])
    for r in rows:
        want = [p for p in await warm_paths_to_company(repo, r["id"], limit=10) if p["warm"]]
        got = r["path"]
        assert (got is None) == (not want), r["name"]
        if want:
            assert got["score"] == want[0]["score"] and got["type"] == want[0]["type"], r["name"]


async def test_detail_sections(client):
    h = (await client.get("/companies/1")).text
    for s in ("Coverage", "Who to ask", "Pipeline", "Activity", "Details", "Connections"):
        assert s in h
    assert 'popovertarget="pop-status"' in h and 'popovertarget="pop-priority"' in h
    assert 'data-edit="/companies/1/edit"' in h and "Payments infra" in h
    assert "Ask Ada Lovelace" in h and "Warm paths in" in h and 'class="co-prog"' in h
    assert h.count('class="btn primary"') <= 2  # two popover Saves; the page itself has no primary
    assert (await client.get("/companies/9999")).status_code == 404


async def test_detail_no_contacts_and_two_hop(client):
    assert "No contacts at Lonely Labs yet" in (await client.get("/companies/7")).text
    h = (await client.get("/companies/6")).text  # Wealthsimple: two-hop only
    assert "for an intro to" in h


async def test_edit_fragment_and_drawer_save(client, settings):
    r = await client.get("/companies/1/edit")
    assert r.status_code == 200 and "<html" not in r.text
    for n in ("target_status", "priority", "industry", "location", "tags", "why_interested", "careers_url"):
        assert f'name="{n}"' in r.text and f'name="o_{n}"' in r.text
    before = len(event_rows(settings))
    r = await client.post("/companies/1/edit", {"ui": "drawer", "industry": "Payments", "o_industry": "Fintech", "tags": "b, a",
                                                "o_tags": "infra,payments,tier-1", "priority": "2", "o_priority": "1"})
    assert r.status_code == 200
    ev = event_rows(settings)
    assert len(ev) == before + 1 and "Payments" in ev[-1]["detail"] and ev[-1]["actor"] == "operator-dashboard"
    assert "Payments" in (await client.get("/companies/1")).text


async def test_unchanged_fields_are_not_rewritten(client, settings):
    cli(settings, "company", "upsert", "--name=Stripe", "--industry=Changed by agent")
    before = len(event_rows(settings))
    r = await client.post("/companies/1/edit", {"ui": "drawer", "industry": "Fintech", "o_industry": "Fintech"})
    assert r.status_code == 200 and "No changes" in r.text
    assert len(event_rows(settings)) == before


async def test_status_priority_popovers_and_untriage(client, settings):
    assert (await client.post("/companies/1/edit", {"target_status": "applying", "o_target_status": "targeting"})).status_code == 200
    assert "Applying" in (await client.get("/companies/1")).text or "applying" in (await client.get("/companies/1")).text
    assert (await client.post("/companies/1/edit", {"priority": "3", "o_priority": "1"})).status_code == 200
    assert "P3" in (await client.get("/companies/1")).text
    r = await client.post("/companies/1/edit", {"target_status": "", "o_target_status": "applying"})  # back to untriaged
    assert r.status_code == 200 and "Saved" in r.text
    assert "Untriaged" in (await client.get("/companies/1")).text
    assert "Lonely Labs" in (await client.get("/companies?view=untriaged")).text


async def test_edit_validation_errors(client, settings):
    before = len(event_rows(settings))
    r = await client.post("/companies/1/edit", {"ui": "drawer", "tags": "x" * 50, "industry": "Keep"})
    assert r.status_code == 422 and "field-error" in r.text and 'value="Keep"' in r.text and "<html" not in r.text
    assert (await client.post("/companies/1/edit", {"target_status": "bogus"})).status_code == 422
    assert (await client.post("/companies/1/edit", {"priority": "9"})).status_code == 422
    assert (await client.post("/companies/9999/edit", {"priority": "1"})).status_code == 404
    assert len(event_rows(settings)) == before


async def test_edit_requires_csrf(client):
    assert (await client.post("/companies/1/edit", {"priority": "2"}, csrf=False)).status_code in (400, 403)


async def test_bulk_status_on_filtered_set_and_undo(client, settings):
    import json
    q = "priority=1"
    r = await client.post("/bulk/companies", {"action": "target_status", "value": "paused", "all_matching": "1", "query": q, "expect": "3"})
    assert r.status_code == 200 and r.json()["changed"] >= 1, r.text
    tok = r.json()["undo"]
    assert len(await _names(client, "?target_status=paused")) == 4
    u = await client.post(f"/bulk/undo/{tok}")
    assert u.status_code == 200 and json.loads(u.text)["ok"]
    assert len(await _names(client, "?target_status=paused")) == 1


async def test_saved_view_roundtrip_uses_company_spec(client):
    r = await client.post("/views", {"page": "companies", "name": "Warm P1", "query": "priority=1&warm=1&evil=1&sort=name"})
    assert r.status_code == 200 and "Warm P1" in r.text
    html = (await client.get("/companies")).text
    assert "Warm P1" in html and "evil" not in html


def test_index_friendly_aggregates_match_contact_at_company_rule(settings):
    """CONTACTS/WARM/TOUCH (split for idx_contacts_company) equal the plain OR rule, incl. domain + email-domain matches."""
    import sqlite3

    from careerops.queries import CONTACT_AT_COMPANY_SQL as AT
    cli(settings, "company", "upsert", "--name", "Stripe", "--domain", "stripe.example.com")
    cli(settings, "company", "upsert", "--name", "Stripe Labs", "--domain", "Stripe.example.com ")
    cli(settings, "contact", "add", "--name", "Mail Match", "--email", "mm@stripe.example.com", "--warmth", "hot")
    cli(settings, "contact", "add", "--name", "Labs Person", "--company", "Stripe Labs")
    c = sqlite3.connect(f"file:{settings.career_db_path}?mode=ro", uri=True)
    plain = c.execute(f"SELECT co.id, (SELECT COUNT(*) FROM contacts c WHERE {AT}), "
                      f"EXISTS (SELECT 1 FROM contacts c WHERE {AT} AND c.warmth IN ('warm','hot')), "
                      f"(SELECT MAX(c.last_touch_at) FROM contacts c WHERE {AT}) FROM companies co ORDER BY co.id").fetchall()
    fast = c.execute(f"SELECT co.id, {cq.CONTACTS_SQL}, {cq.WARM_SQL}, {cq.TOUCH_SQL} FROM companies co ORDER BY co.id").fetchall()
    assert fast == plain
    stripe = next(r for r in plain if r[0] == 1)
    assert stripe[1] >= 3  # direct + same-domain company + email domain all counted
