from __future__ import annotations

import pytest

from .conftest import cli, event_rows


async def _write(client, settings, path, data, expect=200):
    before = len(event_rows(settings))
    r = await client.post(path, data)
    assert r.status_code == expect, r.text
    return r, event_rows(settings)[before:]


async def test_job_status_one_event(client, settings):
    r, new = await _write(client, settings, "/jobs/1/status", {"status": "shortlisted"})
    assert "flash ok" in r.text
    assert len(new) == 1 and new[0]["actor"] == "operator-dashboard" and (new[0]["entity"], new[0]["entity_id"]) == ("job", 1)


async def test_job_status_with_note_logs_update_and_note(client, settings):
    _, new = await _write(client, settings, "/jobs/3/status", {"status": "interviewing", "note": "recruiter call set"})
    assert {e["action"] for e in new} == {"update", "note"} and {e["actor"] for e in new} == {"operator-dashboard"}


async def test_job_notes_one_event(client, settings):
    _, new = await _write(client, settings, "/jobs/2/notes", {"notes": "- starts with dash\nline 2"})
    assert len(new) == 1 and new[0]["actor"] == "operator-dashboard"
    assert cli(settings, "job", "show", "2")["notes"].startswith("- starts with dash")


async def test_draft_status_one_event(client, settings):
    r, new = await _write(client, settings, "/drafts/1/status", {"status": "approved"})
    assert len(new) == 1 and new[0]["actor"] == "operator-dashboard" and new[0]["entity"] == "draft"
    _, new = await _write(client, settings, "/drafts/2/status", {"status": "discarded"})
    assert len(new) == 1
    r = await client.post("/drafts/1/status", {"status": "discarded"})  # already approved
    assert r.status_code == 409


async def test_contact_edit_one_event_and_unchanged_fields_skipped(client, settings):
    data = {"stage": "replied", "warmth": "hot", "next_action": "send thanks", "next_action_date": "2026-12-01",
            "tags": "ml, alumni", "notes": "hello", "o_stage": "contacted", "o_warmth": "warm", "o_next_action": "x",
            "o_next_action_date": "", "o_tags": "", "o_notes": ""}
    _, new = await _write(client, settings, "/contacts/1/edit", data)
    assert len(new) == 1 and new[0]["actor"] == "operator-dashboard"
    c = cli(settings, "contact", "show", "1")
    assert (c["stage"], c["warmth"], c["next_action"], c["tags"]) == ("replied", "hot", "send thanks", "alumni,ml")
    # nothing changed relative to the rendered form -> refuse, no event
    r, new = await _write(client, settings, "/contacts/1/edit",
                          {"stage": "replied", "o_stage": "replied", "warmth": "hot", "o_warmth": "hot"}, expect=200)  # a no-op save is not an error
    assert not new and "No changes" in r.text


async def test_contact_edit_stale_form_does_not_overwrite_agent_change(client, settings):
    cli(settings, "contact", "update", "3", "--warmth=hot")  # an agent changed warmth meanwhile
    _, new = await _write(client, settings, "/contacts/3/edit",
                          {"stage": "contacted", "o_stage": "identified", "warmth": "cold", "o_warmth": "cold"})
    assert len(new) == 1
    assert cli(settings, "contact", "show", "3")["warmth"] == "hot"


async def test_interaction_add(client, settings):
    before = len(event_rows(settings))
    r = await client.post("/contacts/2/interaction", {"channel": "call", "direction": "in", "summary": "- quick call",
                                                      "outcome": "good", "stage": "call_done", "next_action": "send note",
                                                      "next_action_date": "2026-12-02"})
    assert r.status_code == 200, r.text
    new = event_rows(settings)[before:]
    assert [e["entity"] for e in new].count("interaction") == 1 and {e["actor"] for e in new} == {"operator-dashboard"}
    assert cli(settings, "contact", "show", "2")["stage"] == "call_done"


async def test_interaction_add_with_blank_optional_fields(client, settings):
    # regression: the browser form submits empty strings for every optional field (outcome used to 422)
    before = len(event_rows(settings))
    r = await client.post("/contacts/2/interaction", {"channel": "email", "direction": "out", "summary": "intro",
                                                      "outcome": "", "job": "", "at": "", "stage": "",
                                                      "next_action": "", "next_action_date": ""})
    assert r.status_code == 200, r.text
    new = event_rows(settings)[before:]
    assert [e["entity"] for e in new].count("interaction") == 1


@pytest.mark.parametrize("status", ["applied", "awaiting_approval", "package_ready", "apply", "needs_manual", "new", "bogus", ""])
async def test_forbidden_job_statuses(client, settings, status):
    r, new = await _write(client, settings, "/jobs/1/status", {"status": status}, expect=422)
    assert not new and "flash err" in r.text


@pytest.mark.parametrize("status", ["sent", "draft", "bogus"])
async def test_forbidden_draft_statuses(client, settings, status):
    _, new = await _write(client, settings, "/drafts/1/status", {"status": status}, expect=422)
    assert not new


@pytest.mark.parametrize("path,data", [
    ("/contacts/1/interaction", {"channel": "pigeon", "direction": "out", "summary": "x"}),
    ("/contacts/1/interaction", {"channel": "email", "direction": "out", "summary": ""}),
    ("/contacts/1/interaction", {"channel": "email", "direction": "out", "summary": "x", "at": "yesterday"}),
    ("/contacts/1/edit", {"stage": "nonsense"}),
    ("/contacts/1/edit", {"next_action_date": "12/01/2026"}),
])
async def test_invalid_input_rejected_before_cli(client, settings, path, data):
    _, new = await _write(client, settings, path, data, expect=422)
    assert not new


async def test_cli_error_shown_inline(client, settings):
    r = await client.post("/jobs/99999/status", {"status": "shortlisted"})
    assert r.status_code == 422 and "flash err" in r.text and "not found" in r.text.lower()


# --------------------------------------------------------------------------- add job (linkedin-manual) + people you know

async def test_add_job_drawer_form_renders(client):
    r = await client.get("/jobs/new")
    assert r.status_code == 200 and 'hx-post="/jobs/new"' in r.text and 'name="jd_text"' in r.text
    assert 'name="apply_url"' in r.text and "<script" not in r.text and "style=" not in r.text
    page = await client.get("/jobs")
    assert 'data-edit="/jobs/new"' in page.text and "Add job" in page.text


async def test_add_job_writes_via_careerdb_as_dashboard(client, settings):
    jd = "Build things.\nLine two with ünïcode.\n" * 50
    r, new = await _write(client, settings, "/jobs/new", {
        "company": "Pasted Co", "title": "Pasted Backend Intern", "location": "Toronto, ON",
        "url": "https://www.linkedin.com/jobs/view/999", "apply_url": "https://pasted.example.test/apply",
        "jd_text": jd})
    assert "flash ok" in r.text and r.headers.get("HX-Reswap") == "none"
    assert {e["actor"] for e in new} == {"operator-dashboard"} and any(e["entity"] == "job" for e in new)
    job = next(j for j in cli(settings, "job", "list", "--limit", "500") if j["title"] == "Pasted Backend Intern")
    shown = cli(settings, "job", "show", str(job["id"]))
    assert shown["source"] == "linkedin-manual" and shown["apply_url"] == "https://pasted.example.test/apply"
    assert shown["jd_text"] == jd.strip() and shown["location"] == "Toronto, ON"
    page = await client.get(f"/jobs/{job['id']}")
    assert "Job description" in page.text and "Open application" in page.text
    assert "linkedin-manual" in (await client.get("/jobs?source=linkedin-manual&view=table")).text


async def test_add_job_validation_and_duplicate(client, settings):
    bad = await client.post("/jobs/new", {"company": "", "title": "x", "url": "ftp://nope", "jd_text": "y" * 20_001})
    assert bad.status_code == 422 and "field-error" in bad.text and 'hx-post="/jobs/new"' in bad.text
    assert not [e for e in event_rows(settings) if e["actor"] == "operator-dashboard"]
    data = {"company": "Dup Co", "title": "Dev", "url": "https://www.linkedin.com/jobs/view/1000"}
    assert (await client.post("/jobs/new", data)).status_code == 200
    again = await client.post("/jobs/new", data)
    assert again.status_code == 422 and "already saved" in again.text


async def test_people_you_know_count_and_detail(client, settings):
    cli(settings, "contact", "add", "--name", "Warm Person", "--company", "Pasted Co2", "--warmth", "warm")
    cli(settings, "job", "add", "--company", "Pasted Co2", "--title", "Intern", "--url", "https://x.example.test/1",
        "--source", "linkedin-manual")
    jid = next(j["id"] for j in cli(settings, "job", "list", "--limit", "500") if j["company"] == "Pasted Co2")
    table = await client.get("/jobs?view=table")
    assert "People you know" in table.text
    detail = await client.get(f"/jobs/{jid}")
    assert "People you know at Pasted Co2" in detail.text and "Warm Person" in detail.text
    board = await client.get("/jobs")
    assert "People you know at Pasted Co2" in board.text
    assert (await client.get("/jobs?view=table&sort=contacts&dir=desc")).status_code == 200


async def test_mark_submitted(client, settings):
    from .conftest import cli, event_rows
    cli(settings, "job", "status", "1", "ready_to_submit")
    r = await client.post("/jobs/1/submitted")
    assert r.status_code == 200
    j = cli(settings, "job", "show", "1")
    assert j["status"] == "applied"
    assert any(e["actor"] == "operator-dashboard" and e["entity"] == "job" for e in event_rows(settings))
    assert (await client.post("/jobs/1/submitted")).status_code == 409  # already applied
    assert (await client.post("/jobs/9999/submitted")).status_code == 404


async def test_job_page_shows_mark_submitted_for_ready(client, settings):
    from .conftest import cli
    cli(settings, "job", "status", "2", "ready_to_submit")
    html = (await client.get("/jobs/2")).text
    assert "Mark submitted" in html and "/jobs/2/submitted" in html
    assert "ready to submit" in (await client.get("/jobs?status=ready_to_submit&view=table")).text.lower()
