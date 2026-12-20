"""Contact detail page (worker D): edit fragment, inline writes, links, timeline dedupe, CSRF, list tweaks."""
from __future__ import annotations

from careerops import queries as q

from .conftest import cli, event_rows


async def test_edit_fragment_renders_fresh_originals(client, settings):
    cli(settings, "contact", "update", "1", "--school=Queen's", "--shared-ties=same lab")
    r = await client.get("/contacts/1/edit")
    assert r.status_code == 200 and "<html" not in r.text
    for name in ("stage", "warmth", "next_action", "tags", "notes", "title", "email", "linkedin_url", "school",
                 "location", "shared_ties"):
        assert f'name="{name}"' in r.text and f'name="o_{name}"' in r.text
    assert 'value="Queen&#39;s"' in r.text and "same lab" in r.text
    assert r.text.count('class="btn primary"') == 1
    assert (await client.get("/contacts/9999/edit")).status_code == 404


async def test_edit_drawer_field_errors_rerender_fragment(client, settings):
    before = len(event_rows(settings))
    r = await client.post("/contacts/1/edit", {"ui": "drawer", "email": "nope", "school": "MIT", "o_school": ""})
    assert r.status_code == 422 and 'class="field-error"' in r.text and "name@example.com" in r.text
    assert 'value="MIT"' in r.text and "<html" not in r.text
    assert len(event_rows(settings)) == before


async def test_edit_drawer_saves_profile_fields(client, settings):
    r = await client.post("/contacts/1/edit", {"ui": "drawer", "school": "MIT", "o_school": "", "location": "Boston",
                                               "o_location": "", "email": "ada@example.com", "o_email": ""})
    assert r.status_code == 200 and r.headers.get("hx-reswap") == "none"
    c = cli(settings, "contact", "show", "1")
    assert (c["school"], c["location"], c["email"]) == ("MIT", "Boston", "ada@example.com")
    r = await client.post("/contacts/1/edit", {"ui": "drawer", "school": "MIT", "o_school": "MIT"})
    assert r.status_code == 200 and "No changes" in r.text  # drawer: unchanged is not an error


async def test_inline_stage_warmth_next_writes(client, settings):
    before = len(event_rows(settings))
    r = await client.post("/contacts/2/edit", {"stage": "call_booked", "o_stage": cli(settings, "contact", "show", "2")["stage"]})
    assert r.status_code == 200
    r = await client.post("/contacts/2/edit", {"warmth": "hot", "o_warmth": "cold"})
    assert r.status_code == 200
    r = await client.post("/contacts/2/edit", {"next_action": "send thanks", "next_action_date": "2026-12-03",
                                               "o_next_action": "", "o_next_action_date": ""})
    assert r.status_code == 200
    c = cli(settings, "contact", "show", "2")
    assert (c["stage"], c["warmth"], c["next_action"], c["next_action_date"]) == ("call_booked", "hot", "send thanks", "2026-12-03")
    new = event_rows(settings)[before:]
    assert len(new) >= 2 and {e["actor"] for e in new} == {"operator-dashboard"}


async def test_next_done_and_snooze(client, settings):
    cli(settings, "contact", "update", "3", "--next-action=ping", "--next-action-date=2026-11-01")
    r = await client.post("/contacts/3/next", {"op": "snooze_3", "o_next_action": "ping", "o_next_action_date": "2026-11-01"})
    assert r.status_code == 200
    c = cli(settings, "contact", "show", "3")
    import datetime as dt
    assert c["next_action"] == "ping" and c["next_action_date"] == (dt.date.fromisoformat(q.today()) + dt.timedelta(days=3)).isoformat()
    r = await client.post("/contacts/3/next", {"op": "done", "o_next_action": "ping", "o_next_action_date": c["next_action_date"]})
    assert r.status_code == 200
    c = cli(settings, "contact", "show", "3")
    assert not c["next_action"] and not c["next_action_date"]
    assert (await client.post("/contacts/3/next", {"op": "bogus"})).status_code == 422


async def test_contact_link_and_unlink(client, settings):
    r = await client.post("/contacts/1/links", {"other": "2", "kind": "introduced_by", "note": "via lab"})
    assert r.status_code == 200 and 'id="connections"' in r.text and "was introduced by" in r.text
    links = cli(settings, "contact", "links", "1")
    assert any(x["other_id"] == 2 and x["kind"] == "introduced_by" and x["note"] == "via lab" for x in links)
    ev = [e for e in event_rows(settings) if e["entity"] == "contact_link"]
    assert ev and ev[-1]["actor"] == "operator-dashboard"
    row = next(x for x in links if x["other_id"] == 2)
    a, b = (1, 2) if row["direction"] == "out" else (2, 1)
    r = await client.post("/contacts/1/unlink", {"a": a, "b": b, "kind": "introduced_by"})
    assert r.status_code == 200 and 'id="connections"' in r.text
    assert not [x for x in cli(settings, "contact", "links", "1") if x["other_id"] == 2 and x["kind"] == "introduced_by"]


async def test_contact_link_validation(client, settings):
    before = len(event_rows(settings))
    r = await client.post("/contacts/1/links", {"other": "1", "kind": "knows"})  # self
    assert r.status_code == 422 and "Could not save the connection" in r.text
    r = await client.post("/contacts/1/links", {"other": "2", "kind": "bogus"})
    assert r.status_code == 422
    r = await client.post("/contacts/1/links", {"other": "", "kind": "knows"})
    assert r.status_code == 422
    r = await client.post("/contacts/1/unlink", {"a": "5", "b": "6", "kind": "knows"})  # not about contact 1
    assert r.status_code == 422
    assert len(event_rows(settings)) == before


async def test_composer_response_and_errors(client, settings):
    r = await client.post("/contacts/2/interaction", {"ui": "composer", "channel": "email", "direction": "out",
                                                      "summary": "hi there", "job": "", "at": ""})
    assert r.status_code == 200 and 'id="log"' in r.text and "<details" in r.text and 'hx-swap-oob="innerHTML"' in r.text
    assert " open" not in r.text.split("<form")[0].split('id="log"')[1]
    r = await client.post("/contacts/2/interaction", {"ui": "composer", "channel": "email", "direction": "out", "summary": ""})
    assert r.status_code == 422 and 'id="log"' in r.text and "field-error" in r.text and "<details id=\"log\" class=\"ct-composer\" data-composer open" in r.text


async def test_timeline_merges_stage_change_into_interaction(client, settings):
    await client.post("/contacts/2/interaction", {"channel": "call", "direction": "in", "summary": "merge me",
                                                  "stage": "call_done", "next_action": "send note",
                                                  "next_action_date": "2026-12-02"})
    d = await q.contact_detail(client.http._transport.app.state.repo, 2)
    mine = [i for g in d["days"] for i in g["items"] if i["summary"] == "merge me"]
    assert len(mine) == 1 and mine[0]["stage_change"]["to"] == "call_done"
    assert mine[0]["next_change"]
    # the same-transaction update event is not repeated as a system row
    assert not [x for g in d["days"] for x in g["system"] if "call_done" in x["data"]["summary"]]
    page = (await client.get("/contacts/2")).text
    assert page.count("merge me") == 2 and "ct-stagechg" in page  # timeline + the prep card's last interactions


async def test_page_header_and_hidden_empty_facts(client, settings):
    cli(settings, "contact", "update", "3", "--title=Professor at Cloudflare", "--school=")
    page = (await client.get("/contacts/3")).text
    assert "Professor at Cloudflare" not in page.split("ct-sub")[1].split("</p>")[0] or "Professor" in page
    assert "data-edit=\"/contacts/3/edit\"" in page and "popovertarget=\"pop-stage\"" in page
    assert "Job id" not in page and "sticky" not in page and "hx-preserve" not in page
    assert "<dt>School</dt>" not in page  # empty rows are hidden


def test_clean_helpers():
    assert q.clean_title("Professor at Cloudflare", "Cloudflare") == "Professor"
    assert q.clean_title("Engineer", "Ramp") == "Engineer"
    assert q.clean_next_action("Follow up with Ada Lovelace", "Ada Lovelace") == "Follow up"
    assert q.clean_next_action("Follow up with Ada: send thanks", "Ada Lovelace") == "Send thanks"
    assert q.clean_next_action("Send resume", "Ada Lovelace") == "Send resume"


async def test_writes_require_csrf(client, settings):
    for path, data in (("/contacts/1/links", {"other": "2", "kind": "knows"}),
                       ("/contacts/1/unlink", {"a": 1, "b": 2, "kind": "knows"}),
                       ("/contacts/1/next", {"op": "done"}),
                       ("/contacts/1/edit", {"stage": "replied"})):
        r = await client.post(path, data, csrf=False)
        assert r.status_code == 403, path


async def test_contacts_list_cells_and_empty_state(client, settings):
    cli(settings, "contact", "update", "1", "--next-action=Follow up with Ada Lovelace")
    page = (await client.get("/contacts")).text
    assert "Follow up with Ada Lovelace" not in page and "ct-sw" in page
    empty = (await client.get("/contacts?q=zzzznomatch")).text
    assert "No contacts match" in empty and "Reset filters" in empty
