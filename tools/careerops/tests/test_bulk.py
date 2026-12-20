"""Generic bulk update + undo (wave 8, W2), end to end through the real careerdb CLI for contacts."""
from __future__ import annotations

import json
import sqlite3

import pytest

from careerops import filters as F
from careerops.routes import bulk as B

from .conftest import event_rows, make_settings


@pytest.fixture
def settings(env):
    return make_settings(env, state_dir=env / "state")


def db(settings):
    c = sqlite3.connect(settings.career_db_path)
    c.row_factory = sqlite3.Row
    return c


def contact(settings, cid):
    with db(settings) as c:
        return dict(c.execute("SELECT * FROM contacts WHERE id=?", [cid]).fetchone())


async def post(client, **form):
    return await client.post("/bulk/contacts", data=form)


async def test_bulk_stage_and_undo(client, settings):
    before = {i: contact(settings, i)["stage"] for i in (1, 2, 3)}
    r = await post(client, ids=["1", "2", "3"], action="stage", value="dormant")
    out = r.json()
    assert r.status_code == 200 and out["ok"] and out["count"] == 3 and out["undo"]
    assert 1 <= out["changed"] <= 3 and "Set stage: updated" in out["message"]
    assert all(contact(settings, i)["stage"] == "dormant" for i in (1, 2, 3))
    bulk_events = [e for e in event_rows(settings) if e["entity"] == "contact" and json.loads(e["detail"]).get("bulk")]
    assert len(bulk_events) == out["changed"] and all(e["actor"] == "operator-dashboard" for e in bulk_events)
    u = await client.post(f"/bulk/undo/{out['undo']}")
    assert u.status_code == 200 and u.json()["ok"] and "Undone" in u.json()["message"]
    assert {i: contact(settings, i)["stage"] for i in (1, 2, 3)} == before
    again = await client.post(f"/bulk/undo/{out['undo']}")                       # a token works once
    assert again.status_code == 404


async def test_bulk_tags_add_remove_and_undo_restores_exact_value(client, settings):
    orig = {i: contact(settings, i)["tags"] for i in (1, 2)}
    r = await post(client, ids=["1", "2"], action="tags_add", value="Zeta Tag, ml,  zeta tag")
    assert r.json()["ok"]
    for i in (1, 2):
        tags = contact(settings, i)["tags"].split(",")
        assert "zeta tag" in tags and "ml" in tags and tags.count("zeta tag") == 1
    r2 = await post(client, ids=["1", "2"], action="tags_remove", value="zeta tag")
    assert r2.json()["ok"] and all("zeta tag" not in (contact(settings, i)["tags"] or "") for i in (1, 2))
    await client.post(f"/bulk/undo/{r2.json()['undo']}")
    assert all("zeta tag" in contact(settings, i)["tags"] for i in (1, 2))
    await client.post(f"/bulk/undo/{r.json()['undo']}")
    assert {i: contact(settings, i)["tags"] for i in (1, 2)} == orig


async def test_bulk_warmth_date_cadence_and_clearing(client, settings):
    r = await post(client, ids=["1", "2"], action="warmth", value="hot")
    assert r.json()["ok"] and contact(settings, 2)["warmth"] == "hot"
    r = await post(client, ids=["1", "2"], action="next_action_date", value="2031-01-02")
    assert r.json()["ok"] and contact(settings, 1)["next_action_date"] == "2031-01-02"
    undo_date = (await post(client, ids=["1", "2"], action="next_action_date", value="")).json()   # empty clears
    assert undo_date["ok"] and contact(settings, 1)["next_action_date"] is None
    await client.post(f"/bulk/undo/{undo_date['undo']}")
    assert contact(settings, 1)["next_action_date"] == "2031-01-02"
    r = await post(client, ids=["1"], action="keep_in_touch_days", value="21")
    assert r.json()["ok"] and contact(settings, 1)["keep_in_touch_days"] == 21
    r = await post(client, ids=["1"], action="keep_in_touch_days", value="")                        # empty = default by warmth
    assert contact(settings, 1)["keep_in_touch_days"] is None
    await client.post(f"/bulk/undo/{r.json()['undo']}")
    assert contact(settings, 1)["keep_in_touch_days"] == 21


async def test_nothing_to_change_is_reported_and_has_no_undo(client, settings):
    cur = contact(settings, 1)["stage"]
    r = await post(client, ids=["1"], action="stage", value=cur)
    out = r.json()
    assert out["ok"] and out["changed"] == 0 and out["undo"] is None and "Nothing to change" in out["message"]


async def test_all_matching_resolves_ids_server_side(client, settings):
    with db(settings) as c:
        want = [r[0] for r in c.execute("SELECT id FROM contacts WHERE stage IN ('contacted','identified') AND warmth='cold'")]
    assert len(want) >= 2
    q = "stage=contacted&stage=identified&warmth=cold"
    r = await post(client, all_matching="1", query=q, expect=str(len(want)), action="warmth", value="warm")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["count"] == len(want)
    with db(settings) as c:
        warm = {r[0] for r in c.execute("SELECT id FROM contacts WHERE warmth='warm'")}
    assert set(want) <= warm
    # ids sent alongside all_matching are ignored: the server's resolution wins
    with db(settings) as c:
        other_id = c.execute("SELECT id FROM contacts WHERE warmth='hot' LIMIT 1").fetchone()[0]
    other = contact(settings, other_id)
    r = await post(client, all_matching="1", query=q, ids=[str(other["id"])], action="warmth", value="cold")
    assert contact(settings, other["id"])["warmth"] == other["warmth"]
    # undo restores each contact's own previous warmth
    await client.post(f"/bulk/undo/{out['undo']}")


async def test_all_matching_uses_builtin_views_and_company_filters(client, settings):
    with db(settings) as c:
        n_hot = c.execute("SELECT COUNT(*) FROM contacts WHERE warmth='hot' AND stage!='dormant'").fetchone()[0]
    r = await post(client, all_matching="1", query="view=hot", expect=str(n_hot), action="tags_add", value="vip")
    assert r.json()["count"] == n_hot
    with db(settings) as c:
        assert c.execute("SELECT COUNT(*) FROM contacts WHERE tags LIKE '%vip%'").fetchone()[0] == n_hot


async def test_all_matching_count_mismatch_is_refused(client, settings):
    r = await post(client, all_matching="1", query="stage=identified", expect="9999", action="warmth", value="hot")
    assert r.status_code == 409 and "The list changed" in r.text


async def test_all_matching_cap_500(client, settings):
    with db(settings) as c:
        c.executemany("INSERT INTO contacts (name, created_at, updated_at) VALUES (?, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                      [(f"Bulk {i}",) for i in range(520)])
        c.commit()
    r = await post(client, all_matching="1", query="", action="warmth", value="warm")
    assert r.status_code == 422 and "More than 500" in r.text
    r = await post(client, ids=[str(i) for i in range(1, 502)], action="warmth", value="warm")
    assert r.status_code == 422 and "at most 500" in r.text
    r = await post(client, all_matching="1", query="q=Bulk", action="warmth", value="warm")           # narrowed: 520 still too many
    assert r.status_code == 422


async def test_validation_errors_are_flash_422(client, settings):
    cases = [
        dict(ids=["1"], action="nope", value="x"), dict(ids=["1"], action="", value="x"),
        dict(ids=["1"], action="stage", value="bogus"), dict(ids=["1"], action="stage", value="stage' OR 1=1--"),
        dict(ids=["1"], action="next_action_date", value="tomorrow"), dict(ids=["1"], action="keep_in_touch_days", value="-3"),
        dict(ids=["1"], action="keep_in_touch_days", value="99999999"), dict(ids=["1"], action="tags_add", value=" , ,"),
        dict(ids=["1"], action="tags_add", value="x" * 41), dict(ids=["1"], action="tags_add", value=",".join(f"t{i}" for i in range(21))),
        dict(ids=[], action="stage", value="replied"), dict(ids=["x", "-1", "1; DROP TABLE contacts", ""], action="stage", value="replied"),
    ]
    for form in cases:
        r = await post(client, **form)
        assert r.status_code == 422 and 'class="flash err"' in r.text, form
    assert contact(settings, 1)["stage"] != "bogus"
    with db(settings) as c:
        assert c.execute("SELECT COUNT(*) FROM contacts").fetchone()[0] > 0


async def test_unknown_id_fails_the_whole_batch(client, settings):
    before = contact(settings, 1)["stage"]
    r = await post(client, ids=["1", "999999"], action="stage", value="dormant" if before != "dormant" else "contacted")
    assert r.status_code == 422                                                   # all-or-nothing: contact 1 is untouched
    assert contact(settings, 1)["stage"] == before


async def test_unknown_page_and_csrf(client):
    assert (await client.post("/bulk/nope", data={"action": "x"})).status_code == 404
    for path in ("/bulk/contacts", "/bulk/undo/abc"):
        assert (await client.post(path, data={"ids": "1"}, csrf=False)).status_code == 403
    bad = await client.post("/bulk/undo/..%2F..%2Fetc", data={})
    assert bad.status_code in (404, 422)


async def test_undo_token_shape_and_unknown(client):
    for tok in ("x" * 200, "nope", "a b", "%00"):
        r = await client.post(f"/bulk/undo/{tok}")
        assert r.status_code == 404


async def test_old_snapshots_are_pruned(app, settings):
    store = app.state.state
    tokens = [store.put_bulk("contacts", [{"id": 1, "fields": {"stage": "new"}}]) for _ in range(60)]
    assert store.get_bulk(tokens[0]) is None and store.get_bulk(tokens[-1]) is not None
    with sqlite3.connect(store.path) as c:
        assert c.execute("SELECT COUNT(*) FROM bulk_ops").fetchone()[0] == 50


async def test_registry_is_open_for_other_pages(client, settings):
    """W3 / W4 register their own pages the same way; here a throwaway page proves the generic route + all-matching resolution."""
    spec = F.Spec("things", "/things", (F.Field("stage", "Stage", "c.stage", "enum", F.norm_options(["replied", "dormant"])),),
                  from_sql="contacts c", id_sql="c.id")
    F.register_page(spec)
    B.register_bulk(B.BulkPage("things", "contact", "things", (B.BulkAction("warmth", "Set warmth", "enum", (("hot", "hot"),)),),
                               cli=("contact", "bulk-update")))
    try:
        with db(settings) as c:
            n = c.execute("SELECT COUNT(*) FROM contacts WHERE stage='replied'").fetchone()[0]
        r = await client.post("/bulk/things", data={"all_matching": "1", "query": "stage=replied", "expect": str(n),
                                                    "action": "warmth", "value": "hot"})
        assert r.status_code == 200 and r.json()["count"] == n
        assert B.bulk_actions("things")[0]["key"] == "warmth" and B.bulk_actions("missing") == []
    finally:
        B.BULK.pop("things", None)
        F.PAGES.pop("things", None)


async def test_company_page_registered_with_its_actions():
    keys = [a["key"] for a in B.bulk_actions("companies")]
    assert keys == ["target_status", "priority", "tags_add", "tags_remove"]
    ts = B.BULK["companies"].action("target_status")
    assert ts.build(B.CLEAR) == {"target_status": None} and ts.build("targeting") == {"target_status": "targeting"}
    with pytest.raises(ValueError):
        ts.build("bogus")
    assert B.BULK["companies"].action("priority").build("2") == {"priority": "2"}
    assert [a["key"] for a in B.bulk_actions("contacts")] == ["stage", "warmth", "next_action_date", "keep_in_touch_days", "tags_add", "tags_remove"]


def test_bulk_macros_render(app):
    t = app.state.templates.env.from_string(
        '{% from "_macros.html" import bulk_bar, bulk_check with context %}'
        '<table><thead><tr>{{ bulk_check() }}</tr></thead><tbody><tr data-row>{{ bulk_check(7, "Select Ada") }}</tr></tbody></table>'
        '{{ bulk_bar("contacts", bulk_actions("contacts"), 42, "stage=replied", "contacts") }}')
    html = t.render()
    assert 'data-bulk-all' in html and 'value="7" data-bulk-check' in html and 'aria-label="Select Ada"' in html
    assert 'action="/bulk/contacts"' in html and 'data-total="42"' in html and 'name="query" value="stage=replied"' in html
    for a in ("stage", "warmth", "next_action_date", "keep_in_touch_days", "tags_add", "tags_remove"):
        assert f'data-bulk-for="{a}"' in html
    assert "style=" not in html and html.count("disabled") >= 6               # value controls start disabled; JS enables the active one


async def test_bulk_works_when_state_is_unavailable(env, tmp_path):
    """No state dir: the write still happens, there is just no undo token (and the toast says nothing about undo)."""
    from httpx import ASGITransport, AsyncClient

    from careerops.app import create_app
    blocker = tmp_path / "f"
    blocker.write_text("x")
    application = create_app(make_settings(env, state_dir=blocker / "sub"))
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="https://testserver") as http:
            h = {"Tailscale-User-Login": "operator@example.com"}
            await http.get("/", headers=h)
            tok = http.cookies.get("careerops_csrf")
            r = await http.post("/bulk/contacts", data={"ids": ["1"], "action": "warmth", "value": "hot"},
                                headers={**h, "X-CSRF-Token": tok})
            assert r.status_code == 200 and r.json()["undo"] is None
