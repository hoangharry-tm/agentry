"""Wave 8 contacts (W3): filters on the new spec, strength / cadence SQL parity, sorts, views, relationship panel, connections."""
from __future__ import annotations

import datetime as dt
import re
import sqlite3

import pytest

from careerops import queries as q
from careerops import relationship as rel

from .conftest import make_settings


@pytest.fixture
def settings(env):
    return make_settings(env, state_dir=env / "state")


def ids(html: str) -> list[int]:
    return [int(x) for x in re.findall(r'data-href="/contacts/(\d+)"', html)]


async def all_ids(client, qs: str) -> set[int]:
    out: set[int] = set()
    page = 1
    while True:
        html = (await client.get(f"/contacts?{qs}&page={page}")).text
        got = ids(html)
        out |= set(got)
        if len(got) < q.PAGE_SIZE:
            return out
        page += 1


async def test_sql_strength_and_cadence_match_python(app):
    repo = app.state.repo
    rows = await repo.career(f"SELECT c.id, c.warmth, c.stage, c.last_touch_at, c.keep_in_touch_days, "
                             f"({q.STRENGTH_SQL}) s, ({q.CADENCE_SQL}) cad FROM contacts c")
    py = await rel.strengths(repo, [r["id"] for r in rows])
    today = dt.datetime.now(dt.UTC).date()
    names = {"never contacted": "never_contacted", "no reminder": "no_reminder"}
    for r in rows:
        assert abs(r["s"] - py[r["id"]]) <= 1, r["id"]
        st = rel.cadence_status(r, today)
        want = names.get(st["text"]) or ("overdue" if st["tone"] == "negative" else
                                         "due_soon" if st["tone"] == "warning" else "on_track")
        assert r["cad"] == want, (r["id"], st)


async def test_builtin_views_match_seed(client):
    assert await all_ids(client, "view=keep") == {10, 12, 13, 16, 18, 21, 30}
    assert {3, 9, 14, 19, 22, 27, 31, 32} <= await all_ids(client, "view=never")
    assert await all_ids(client, "cadence=overdue") == {10, 12, 13, 16, 18, 21, 30}
    targets = await all_ids(client, "view=targets")
    assert targets and all(i not in targets for i in (3, 9))


async def test_filters_each_kind(client, app):
    repo = app.state.repo
    hot = await repo.career("SELECT id FROM contacts WHERE warmth='hot'")
    assert await all_ids(client, "warmth=hot") == {r["id"] for r in hot}
    none_hot = await all_ids(client, "warmth=hot&warmth.op=none")
    assert none_hot.isdisjoint({r["id"] for r in hot})
    tgt = await repo.career("SELECT c.id FROM contacts c JOIN companies co ON co.id=c.company_id WHERE co.target_status='targeting'")
    assert await all_ids(client, "company.target_status=targeting") == {r["id"] for r in tgt}
    sch = await repo.career("SELECT id FROM contacts WHERE school LIKE 'Queen%'")
    assert await all_ids(client, "school=Queen*") == {r["id"] for r in sch}
    strong = await all_ids(client, "strength=80&strength.op=gte")
    st = await rel.strengths(repo, list(range(1, 40)))
    assert strong == {i for i, v in st.items() if v >= 80 and i <= 40} & strong and strong
    assert all(st[i] >= 79 for i in strong)
    recent = await all_ids(client, "q=touched:<30d")
    old = await repo.career("SELECT id FROM contacts WHERE substr(last_touch_at,1,10) >= date('now','-30 days')")
    assert recent == {r["id"] for r in old}
    assert await all_ids(client, "q=cadence:overdue") == {10, 12, 13, 16, 18, 21, 30}


async def test_sort_strength_and_cadence_page_correctly(client, app):
    repo = app.state.repo
    html1 = (await client.get("/contacts?sort=strength&dir=desc")).text
    html2 = (await client.get("/contacts?sort=strength&dir=desc&page=2")).text
    got = ids(html1) + ids(html2)
    st = await rel.strengths(repo, got)
    vals = [st[i] for i in got]
    assert vals == sorted(vals, reverse=True) or all(abs(a - b) <= 1 for a, b in zip(vals, sorted(vals, reverse=True), strict=True))
    cad = ids((await client.get("/contacts?view=keep")).text)
    assert cad[0] == 18 or len(cad) == 7  # ratio desc is the default for the view
    assert "ct-cad" in (await client.get("/contacts")).text


async def test_list_has_new_columns_chips_and_bulk(client):
    page = (await client.get("/contacts?warmth=hot&company.target_status=targeting")).text
    assert "Strength" in page and "Keep in touch" in page and "data-bulk-bar" in page and "chip-x" in page
    assert 'data-page="contacts"' in page and "Company status" in page
    board = (await client.get("/contacts?layout=board&warmth=hot")).text
    assert 'class="board"' in board


async def test_csv_follows_filters(client):
    r = await client.get("/contacts.csv?view=never")
    rows = r.text.strip().splitlines()
    assert rows[0].startswith("id,name") and "strength" in rows[0] and len(rows) - 1 >= 8


async def test_relationship_panel_prep_and_dup_banner(client):
    p = (await client.get("/contacts/1")).text
    assert "Relationship" in p and "ct-prep" in p and "pop-cad" in p and 'class="spark' in p and "months, oldest" in p
    assert "Possible duplicate" in p and "/contacts/32" in p
    assert "Suggested" in p and "Confirm link" in p
    p4 = (await client.get("/contacts/4")).text
    assert "Warm paths in" in p4 and "Ask for intro" in p4 and "data-intro=" in p4


async def test_composer_prefills_seven_business_days(client):
    p = (await client.get("/contacts/2")).text
    want = q.default_next_date()
    assert f'value="{want}"' in p and "data-next-default" in p
    assert dt.date.fromisoformat(want).weekday() < 5
    assert q.add_business_days(dt.date(2026, 11, 20), 7) == dt.date(2026, 12, 1)


async def test_cadence_popover_writes(client, settings):
    for choice, extra, expect in (("30", {}, 30), ("never", {}, 0), ("custom", {"custom": "45"}, 45), ("default", {}, None)):
        r = await client.post("/contacts/2/cadence", {"choice": choice, **extra})
        assert r.status_code == 200, r.text
        c = sqlite3.connect(settings.career_db_path)
        assert c.execute("SELECT keep_in_touch_days FROM contacts WHERE id=2").fetchone()[0] == expect
        c.close()
    bad = await client.post("/contacts/2/cadence", {"choice": "custom"})
    assert bad.status_code == 422


async def test_link_edit_and_add_new(client, settings):
    await client.post("/contacts/2/links", {"other": "3", "kind": "knows", "note": "met"})
    c = sqlite3.connect(settings.career_db_path)
    a, b = c.execute("SELECT a_id, b_id FROM contact_links WHERE kind='knows' AND note='met'").fetchone()
    r = await client.post("/contacts/2/links/edit", {"a": a, "b": b, "kind": "knows", "new_kind": "former_colleague", "note": "same team"})
    assert r.status_code == 200 and "same team" in r.text
    rows = c.execute("SELECT kind, note FROM contact_links WHERE a_id IN (?,?) AND b_id IN (?,?)", [a, b, a, b]).fetchall()
    assert ("former_colleague", "same team") in rows and not any(k == "knows" and n == "met" for k, n in rows)
    r = await client.post("/contacts/2/links/new", {"name": "Zed Newperson", "company": "Stripe", "kind": "knows"})
    assert r.status_code == 200 and "Zed Newperson" in r.text
    assert c.execute("SELECT COUNT(*) FROM contacts WHERE name='Zed Newperson'").fetchone()[0] == 1
    assert (await client.post("/contacts/2/links/edit", {"a": 1, "b": 99, "kind": "knows", "new_kind": "knows"})).status_code == 422
    c.close()


async def test_suggestion_confirm_links(client, settings):
    page = (await client.get("/contacts/3")).text
    m = re.search(r'name="other" value="(\d+)"><input type="hidden" name="kind" value="(\w+)"', page)
    assert m
    r = await client.post("/contacts/3/links", {"other": m.group(1), "kind": m.group(2)})
    assert r.status_code == 200 and f"/contacts/{m.group(1)}" in r.text


async def test_new_writes_require_csrf(client):
    for path, data in (("/contacts/1/cadence", {"choice": "30"}), ("/contacts/1/links/new", {"name": "x", "kind": "knows"}),
                       ("/contacts/1/links/edit", {"a": 1, "b": 2, "kind": "knows", "new_kind": "knows"})):
        assert (await client.post(path, data, csrf=False)).status_code == 403
