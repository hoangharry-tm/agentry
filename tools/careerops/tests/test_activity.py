from __future__ import annotations

from careerops import queries as q

from .conftest import cli

EMPTY = {"contacts": {}, "jobs": {}, "companies": {}, "drafts": {}}


def ev(entity, action, eid, detail):
    import json
    return {"entity": entity, "action": action, "entity_id": eid, "detail": json.dumps(detail)}


async def feed(app, **kw):
    return (await q.activity(app.state.repo, **kw))["items"]


async def test_contact_stage_move_has_name_and_company(app, settings):
    cli(settings, "contact", "update", "1", "--stage=replied", actor="career-network")
    items = await feed(app, entity="contact", actor="career-network")
    t = next(i["text"] for i in items if i["action"] == "update")
    assert t.startswith("career-network moved Ada Lovelace (Stripe) ") and "→ replied" in t


async def test_job_create_phrase_with_fit(app, settings):
    items = await feed(app, entity="job", action="create")
    t = items[0]["text"]
    assert t.startswith("career-scout added ") and " at " in t and "(fit " in t and "#" not in t
    assert any(s[1] for s in items[0]["segments"])  # title is a strong segment


async def test_draft_approved_and_interaction_phrasing(app, settings):
    cli(settings, "draft", "status", "1", "approved", actor="operator-dashboard")
    items = await feed(app, entity="draft", actor="operator-dashboard")
    assert items[0]["text"] == "operator-dashboard approved draft to Ada Lovelace (Stripe)"
    inter = (await feed(app, entity="interaction"))[0]["text"]
    assert " logged a" in inter and " interaction with " in inter and "(" in inter


async def test_job_link_and_note_phrases(app, settings):
    link = (await feed(app, entity="job_contact"))[0]["text"]
    assert " linked " in link and " to " in link and "#" not in link
    cli(settings, "job", "status", "3", "shortlisted", "--note=phone screen booked", actor="career-exec")
    note = (await feed(app, entity="job", action="note"))[0]["text"]
    assert note.startswith("career-exec noted ") and note.endswith(": phone screen booked")


async def test_missing_entity_falls_back_to_id():
    segs = q.phrase_event(ev("job", "update", 25, {"status": ["new", "shortlisted"]}), EMPTY)
    assert q.phrase_text("career-scout", segs) == "career-scout moved job #25 new → shortlisted"
    segs = q.phrase_event(ev("contact", "update", 9, {"warmth": ["cold", "warm"]}), EMPTY)
    assert q.phrase_text("a", segs) == "a updated contact #9 warmth: cold → warm"
    segs = q.phrase_event(ev("draft", "update", 4, {"status": ["draft", "discarded"]}), EMPTY)
    assert q.phrase_text("a", segs) == "a discarded draft to a contact"
    segs = q.phrase_event(ev("widget", "frob", 3, {}), EMPTY)  # unknown kinds stay readable
    assert q.phrase_text("a", segs).startswith("a frob widget #3")


async def test_kanban_rows_show_task_title(app):
    items = await feed(app, source="kanban")
    assert items and all("task " in i["text"] for i in items)
    assert any("Tailor resume for Shopify" in i["text"] for i in items)


async def test_activity_page_renders_names_and_keeps_rows(client, settings):
    cli(settings, "contact", "update", "1", "--stage=replied", actor="career-network")
    r = await client.get("/activity")
    assert "<strong>Ada Lovelace</strong>" in r.text and "data-row" in r.text and "/contacts/1" in r.text
