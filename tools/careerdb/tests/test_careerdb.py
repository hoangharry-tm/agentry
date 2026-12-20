import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import careerdb  # noqa: E402


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    """run("job", "list") -> (exit_code, parsed_json_or_text). Always uses --json."""
    monkeypatch.setenv("CAREERDB_DIR", str(tmp_path))
    monkeypatch.setenv("HERMES_PROFILE", "test-profile")

    def _run(*argv, raw=False):
        code = careerdb.main([*argv, "--json"] if not raw else list(argv))
        out = capsys.readouterr()
        text = out.out.strip()
        if raw:
            return code, out
        return code, json.loads(text) if text else None

    return _run


def ok(result):
    code, data = result
    assert code == 0, data
    return data


def add_job(run, title="SWE Intern", url="https://x.com/1", company="Acme", **extra):
    flags = [f"--{k.replace('_', '-')}={v}" for k, v in extra.items()]
    return ok(run("job", "add", "--company", company, "--title", title, "--url", url, *flags))


def test_init_creates_db_wal_and_is_idempotent(run, tmp_path):
    data = ok(run("init"))
    assert data["journal_mode"] == "wal" and data["schema_version"] >= 1
    assert (tmp_path / "career.db").exists()
    assert ok(run("migrate"))["schema_version"] == data["schema_version"]


def test_job_dedupe_by_url_and_by_key(run):
    first = add_job(run, location="Remote, US")
    assert first["duplicate"] is False
    same_url = add_job(run, title="Different", url="https://x.com/1")
    assert same_url == {**same_url, "id": first["id"], "duplicate": True}
    # same company/title/location/ats id, different URL and different case/punctuation
    same_key = add_job(run, title="swe  intern!", url="https://x.com/2", location="remote us")
    assert same_key["duplicate"] is True and same_key["id"] == first["id"]
    # different location is a different job
    other = add_job(run, url="https://x.com/3", location="NYC")
    assert other["duplicate"] is False and other["id"] != first["id"]
    assert len(ok(run("job", "list"))) == 2


def test_company_upsert_updates_only_given_fields(run):
    created = ok(run("company", "upsert", "--name", "Acme", "--ats-type", "Greenhouse", "--tier", "1"))
    again = ok(run("company", "upsert", "--name", "acme", "--ats-slug", "acme"))
    assert created["created"] and not again["created"] and again["id"] == created["id"]
    (row,) = ok(run("company", "list"))
    assert (row["ats_type"], row["ats_slug"], row["tier"]) == ("greenhouse", "acme", "1")


@pytest.mark.parametrize("argv, expected", [
    (["job", "status", "1", "banana"], "Allowed values: new, shortlisted"),
    (["company", "upsert", "--name", "X", "--ats-type", "taleo"], "greenhouse, lever, ashby, workday, other"),
    (["contact", "add", "--name", "A", "--stage", "ghosted"], "identified, contacted"),
    (["contact", "add", "--name", "A", "--type", "wizard"], "alumni, recruiter"),
    (["job", "update", "1", "--fit-score", "101"], "0 to 100"),
    (["job", "update", "1", "--deadline", "next friday"], "YYYY-MM-DD"),
    (["interaction", "add", "--contact", "1", "--channel", "pigeon", "--direction", "out", "--summary", "s"],
     "email, call, linkedin"),
    (["draft", "add", "--contact", "1", "--kind", "tweet", "--body", "b"], "email, linkedin"),
])
def test_enum_and_value_validation(run, argv, expected):
    add_job(run)
    ok(run("contact", "add", "--name", "Seed"))
    code, data = run(*argv)
    assert code == 1 and expected in data["error"]


def test_job_status_update_and_applied_at(run):
    jid = add_job(run)["id"]
    res = ok(run("job", "status", str(jid), "applied", "--note", "approved by the operator"))
    assert res["old_status"] == "new" and res["status"] == "applied"
    job = ok(run("job", "show", str(jid)))
    assert job["status"] == "applied" and job["applied_at"]
    code, data = run("job", "status", "999", "applied")
    assert code == 1 and "job 999 not found" in data["error"]


def test_job_update_blocks_creating_duplicate(run):
    a, b = add_job(run, url="https://x.com/a")["id"], add_job(run, title="Other", url="https://x.com/b")["id"]
    code, data = run("job", "update", str(b), "--url", "https://x.com/a")
    assert code == 1 and f"duplicate job {a}" in data["error"]
    assert ok(run("job", "update", str(b), "--fit-score", "88", "--team", "ML"))["changed"] == ["fit_score", "team"]


def test_job_list_filters(run):
    low = add_job(run, url="https://x.com/l", title="Low", fit_score=40)["id"]
    high = add_job(run, url="https://x.com/h", title="High", fit_score=90, company="Beta")["id"]
    ok(run("job", "status", str(high), "shortlisted"))
    assert [j["id"] for j in ok(run("job", "list", "--min-fit", "70"))] == [high]
    assert [j["id"] for j in ok(run("job", "list", "--status", "new"))] == [low]
    assert [j["id"] for j in ok(run("job", "list", "--company", "Beta"))] == [high]
    assert ok(run("job", "list", "--since", "2999-01-01")) == []


def test_contact_flow_interaction_bumps_last_touch(run):
    cid = ok(run("contact", "add", "--name", "Ada", "--company", "Acme", "--type", "alumni",
                 "--tags", "ML, Alumni", "--email", "ADA@acme.com", "--source-url", "https://acme.com/team"))["id"]
    dup = ok(run("contact", "add", "--name", "Ada Again", "--email", "ada@acme.com"))
    assert dup["duplicate"] and dup["id"] == cid
    res = ok(run("interaction", "add", "--contact", str(cid), "--channel", "email", "--direction", "out",
                 "--summary", "intro", "--at", "2026-01-05", "--stage", "contacted",
                 "--next-action", "follow up", "--next-action-date", "2026-01-09"))
    assert res["last_touch_at"] == "2026-01-05"
    contact = ok(run("contact", "show", str(cid)))
    assert contact["stage"] == "contacted" and contact["last_touch_at"] == "2026-01-05"
    assert contact["tags"] == "alumni,ml" and len(contact["interactions"]) == 1
    assert [c["id"] for c in ok(run("contact", "list", "--due"))] == [cid]
    assert [c["id"] for c in ok(run("contact", "list", "--tag", "ML", "--stage", "contacted"))] == [cid]
    assert ok(run("contact", "list", "--tag", "m")) == []
    ok(run("contact", "update", str(cid), "--next-action-date", "2999-01-01"))
    assert ok(run("contact", "list", "--due")) == []


def test_drafts_and_job_link(run):
    jid, cid = add_job(run)["id"], ok(run("contact", "add", "--name", "Bob"))["id"]
    did = ok(run("draft", "add", "--contact", str(cid), "--job", str(jid), "--kind", "email",
                 "--subject", "Hi", "--body", "Hello Bob"))["id"]
    assert [d["id"] for d in ok(run("draft", "list", "--status", "draft"))] == [did]
    ok(run("draft", "status", str(did), "approved"))
    assert ok(run("draft", "list", "--status", "draft")) == []
    assert ok(run("draft", "show", str(did)))["body"] == "Hello Bob"
    ok(run("job", "link", str(jid), str(cid), "--relation", "referrer"))
    assert ok(run("job", "show", str(jid)))["contacts"][0]["relation"] == "referrer"


def test_ready_to_submit_status(run):
    jid = add_job(run, url="https://x.com/rts", title="Rts")["id"]
    ok(run("job", "status", str(jid), "ready_to_submit"))
    assert ok(run("job", "show", str(jid)))["status"] == "ready_to_submit"
    ok(run("job", "status", str(jid), "awaiting_approval"))  # legacy value still accepted
    ok(run("job", "status", str(jid), "applied"))


def test_today_digest(run):
    today = dt.date.today()
    soon = (today + dt.timedelta(days=3)).isoformat()
    later = (today + dt.timedelta(days=30)).isoformat()
    hot = add_job(run, url="https://x.com/hot", title="Hot", fit_score=92, deadline=soon)["id"]
    add_job(run, url="https://x.com/meh", title="Meh", fit_score=30, deadline=soon)
    add_job(run, url="https://x.com/far", title="Far", fit_score=80, deadline=later)
    waiting = add_job(run, url="https://x.com/w", title="Waiting")["id"]
    ok(run("job", "status", str(waiting), "awaiting_approval"))
    cid = ok(run("contact", "add", "--name", "Cy", "--next-action", "email Cy",
                 "--next-action-date", today.isoformat()))["id"]
    ok(run("draft", "add", "--contact", str(cid), "--kind", "linkedin", "--body", "hi"))

    d = ok(run("today"))
    assert d["date"] == today.isoformat()
    assert d["job_status_counts"] == {"awaiting_approval": 1, "new": 3}
    assert d["new_high_fit_jobs"][0]["id"] == hot
    assert [j["title"] for j in d["new_high_fit_jobs"]] == ["Hot", "Far"]
    assert [c["id"] for c in d["contacts_due"]] == [cid]
    assert len(d["drafts_pending_review"]) == 1
    assert [j["id"] for j in d["awaiting_approval"]] == [waiting]
    assert {j["title"] for j in d["deadlines_next_7_days"]} == {"Hot", "Meh"}
    # jobs created "today" are not "since yesterday" when the digest is run a week later
    assert ok(run("today", "--date", (today + dt.timedelta(days=7)).isoformat()))["new_high_fit_jobs"] == []
    code, out = run("today", raw=True)
    assert code == 0 and "# careerdb digest" in out.out and "Hot" in out.out


def test_sql_is_read_only(run, tmp_path):
    add_job(run)
    rows = ok(run("sql", "SELECT title FROM jobs"))
    assert rows == [{"title": "SWE Intern"}]
    for bad in ["DELETE FROM jobs", "UPDATE jobs SET status='x'", "DROP TABLE jobs",
                "INSERT INTO events(at,actor,entity,action) VALUES ('a','b','c','d')",
                "PRAGMA journal_mode=DELETE"]:
        code, data = run("sql", bad)
        assert code == 1 and "SELECT" in data["error"], bad
    # smuggling a write behind a SELECT/CTE must fail too (read-only connection)
    code, data = run("sql", "WITH x AS (SELECT 1) DELETE FROM jobs")
    assert code == 1
    code, data = run("sql", "SELECT 1; DELETE FROM jobs")
    assert code == 1
    assert len(ok(run("job", "list"))) == 1


def test_events_log_records_actor_and_is_append_only(run):
    jid = add_job(run)["id"]
    ok(run("job", "update", str(jid), "--fit-score", "75", "--actor", "career-scout"))
    ok(run("job", "status", str(jid), "shortlisted"))
    add_job(run)  # duplicate: must not log a create
    events = ok(run("sql", "SELECT actor, entity, action, detail FROM events WHERE entity='job' ORDER BY id"))
    assert [(e["actor"], e["action"]) for e in events] == [
        ("test-profile", "create"), ("career-scout", "update"), ("test-profile", "update")]
    assert json.loads(events[1]["detail"]) == {"fit_score": [None, 75]}
    # company auto-created by job add is logged too
    assert ok(run("sql", "SELECT COUNT(*) AS n FROM events WHERE entity='company'"))[0]["n"] == 1
    # failed commands leave no events behind
    before = ok(run("sql", "SELECT COUNT(*) AS n FROM events"))[0]["n"]
    run("job", "status", str(jid), "banana")
    assert ok(run("sql", "SELECT COUNT(*) AS n FROM events"))[0]["n"] == before
    # the table itself rejects tampering
    import sqlite3
    conn = sqlite3.connect(careerdb_db(run))
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM events")


def careerdb_db(run):
    import os
    return Path(os.environ["CAREERDB_DIR"]) / "career.db"


def test_no_delete_commands_exist():
    parser = careerdb.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["job", "delete", "1"])
    with pytest.raises(SystemExit):
        parser.parse_args(["contact", "delete", "1"])


def test_export_csv(run, tmp_path):
    add_job(run)
    out = tmp_path / "sub" / "jobs.csv"
    assert ok(run("export", "jobs", "--out", str(out)))["rows"] == 1
    lines = out.read_text().splitlines()
    assert lines[0].startswith("id,company_id,title") and "SWE Intern" in lines[1]
    code, data = run("export", "secrets", "--out", str(out))
    assert code == 1 and "Allowed" in data["error"]


def test_human_table_output_and_wrapper_script(tmp_path):
    env = {"CAREERDB_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"}
    wrapper = str(ROOT / "careerdb")
    add = subprocess.run([wrapper, "job", "add", "--company", "Acme", "--title", "ML Intern",
                          "--url", "https://x.com/z", "--fit-score", "80"], env=env, capture_output=True, text=True)
    assert add.returncode == 0 and "duplicate: False" in add.stdout
    listing = subprocess.run([wrapper, "job", "list"], env=env, capture_output=True, text=True)
    assert "ML Intern" in listing.stdout and listing.stdout.splitlines()[0].startswith("id")
    bad = subprocess.run([wrapper, "job", "status", "1", "nope"], env=env, capture_output=True, text=True)
    assert bad.returncode == 1 and bad.stderr.startswith("error: invalid job status")


def test_concurrent_writers(tmp_path):
    env = {"CAREERDB_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"}
    procs = [subprocess.Popen([str(ROOT / "careerdb"), "job", "add", "--company", "Acme", "--title", f"Job {i}",
                               "--url", f"https://x.com/{i}", "--json"], env=env, stdout=subprocess.PIPE)
             for i in range(8)]
    assert [p.wait() for p in procs] == [0] * 8
    listing = subprocess.run([str(ROOT / "careerdb"), "job", "list", "--json"], env=env, capture_output=True, text=True)
    assert len(json.loads(listing.stdout)) == 8


# --------------------------------------------------------------------------- events (audit log reader)

def test_events_filters_by_actor_entity_and_since(run):
    jid = add_job(run)["id"]
    ok(run("job", "status", str(jid), "shortlisted", "--actor", "operator-dashboard"))
    rows = ok(run("events", "--by", "operator-dashboard"))
    assert rows and all(r["actor"] == "operator-dashboard" for r in rows)
    assert {r["entity"] for r in rows} == {"job"}
    assert ok(run("events", "--entity", "job", "--entity-id", str(jid)))
    assert ok(run("events", "--since", "1h"))
    assert ok(run("events", "--since", "2999-01-01")) == []
    newest_first = ok(run("events"))
    assert [r["id"] for r in newest_first] == sorted((r["id"] for r in newest_first), reverse=True)


def test_events_rejects_bad_entity(run):
    code, data = run("events", "--entity", "nope")
    assert code == 1 and "entity" in data["error"]


# --------------------------------------------------------------------------- contact links

def add_contact(run, name):
    return ok(run("contact", "add", "--name", name, "--source-url", "https://x.com/t", "--how-found", "test"))["id"]


def test_contact_link_directional_keeps_direction_and_logs_event(run):
    a, b = add_contact(run, "Ana"), add_contact(run, "Raj")
    res = ok(run("contact", "link", str(b), str(a), "--kind", "introduced_by", "--note", "at hackathon"))
    assert res == {"id": res["id"], "duplicate": False, "a_id": b, "b_id": a, "kind": "introduced_by"}
    again = ok(run("contact", "link", str(b), str(a), "--kind", "introduced_by"))
    assert again["duplicate"] is True and again["id"] == res["id"]
    # reverse direction is a distinct fact
    rev = ok(run("contact", "link", str(a), str(b), "--kind", "introduced_by"))
    assert rev["duplicate"] is False
    ev = ok(run("events", "--entity", "contact_link"))
    assert ev[-1]["action"] == "link" and ev[-1]["actor"] == "test-profile"
    links = ok(run("contact", "links", str(b)))
    out = next(x for x in links if x["other_id"] == a and x["id"] == res["id"])
    assert out["direction"] == "out" and out["note"] == "at hackathon" and out["other_name"] == "Ana"
    assert ok(run("contact", "links", str(a)))[0]["direction"] in ("in", "out")


def test_contact_link_symmetric_is_normalised(run):
    a, b = add_contact(run, "Ana"), add_contact(run, "Raj")
    first = ok(run("contact", "link", str(b), str(a), "--kind", "knows"))
    assert (first["a_id"], first["b_id"]) == (min(a, b), max(a, b))
    second = ok(run("contact", "link", str(a), str(b), "--kind", "knows", "--note", "updated"))
    assert second["duplicate"] is True and second["id"] == first["id"]
    assert ok(run("contact", "links", str(a)))[0]["direction"] == "both"
    assert ok(run("contact", "links", str(a)))[0]["note"] == "updated"


def test_contact_link_errors(run):
    a = add_contact(run, "Ana")
    assert run("contact", "link", str(a), str(a), "--kind", "knows")[0] == 1
    assert run("contact", "link", str(a), "99", "--kind", "knows")[0] == 1
    code, data = run("contact", "link", str(a), str(add_contact(run, "B")), "--kind", "bestie")
    assert code == 1 and "Allowed values" in data["error"]
    assert run("contact", "unlink", str(a), "99", "--kind", "knows")[0] == 1


def test_contact_unlink_and_show_includes_links(run):
    a, b = add_contact(run, "Ana"), add_contact(run, "Raj")
    ok(run("contact", "link", str(a), str(b), "--kind", "reports_to"))
    shown = ok(run("contact", "show", str(a)))
    assert [(l["kind"], l["other_id"]) for l in shown["links"]] == [("reports_to", b)]
    assert ok(run("contact", "show", str(b)))["links"][0]["direction"] == "in"
    assert ok(run("contact", "unlink", str(a), str(b), "--kind", "reports_to"))["removed"] is True
    assert ok(run("contact", "show", str(a)))["links"] == []
    assert ok(run("events", "--entity", "contact_link"))[0]["action"] == "unlink"


def test_contact_links_table_constraints(run, tmp_path):
    import sqlite3
    ok(run("init"))
    conn = sqlite3.connect(tmp_path / "career.db", isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    a, b = add_contact(run, "Ana"), add_contact(run, "Raj")
    with pytest.raises(sqlite3.IntegrityError):  # symmetric kind with a_id > b_id
        conn.execute("INSERT INTO contact_links(a_id,b_id,kind,created_at,created_by) VALUES (?,?,'knows','t','x')", (b, a))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO contact_links(a_id,b_id,kind,created_at,created_by) VALUES (?,?,'nope','t','x')", (a, b))
    ok(run("contact", "link", str(a), str(b), "--kind", "knows"))
    conn.execute("DELETE FROM contacts WHERE id=?", (b,))  # ON DELETE CASCADE
    assert conn.execute("SELECT COUNT(*) FROM contact_links").fetchone()[0] == 0
    conn.close()


def test_migrates_existing_v1_database(tmp_path, monkeypatch, capsys):
    import sqlite3
    monkeypatch.setenv("CAREERDB_DIR", str(tmp_path))
    conn = sqlite3.connect(tmp_path / "career.db")
    conn.executescript((ROOT / "schema.sql").read_text() + "PRAGMA user_version=1;")
    conn.execute("INSERT INTO contacts(name, created_at, updated_at) VALUES ('Old', 't', 't')")
    conn.commit()
    conn.close()
    assert careerdb.main(["migrate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_version"] == 6
    conn = sqlite3.connect(tmp_path / "career.db")
    assert conn.execute("SELECT name FROM sqlite_master WHERE name='contact_links'").fetchone()
    assert [r[1] for r in conn.execute("PRAGMA table_info(jobs)")][-2:] == ["jd_text", "apply_url"]
    assert conn.execute("SELECT name FROM contacts").fetchone()[0] == "Old"


# --------------------------------------------------------------------------- LinkedIn import, warm paths, manual intake

LINKEDIN_CSV = '''Notes:
"When exporting your connection data, you may notice that some of the email addresses are missing. You will only see email addresses for connections who have allowed their connections to see or download their email address."

First Name,Last Name,URL,Email Address,Company,Position,Connected On
Ada,Testerson,https://www.linkedin.com/in/ada-testerson/?trk=x,ada@example.test,Example Corp,Staff Engineer,12 Mar 2024
Zoë,Müller-Łukasz,http://LinkedIn.com/in/zoe-muller,,example corp,Data Scientist,01 Jan 2023
Bob,NoCompany,https://www.linkedin.com/in/bob-nc,,,,05 Feb 2022
Ada,Testerson,https://www.linkedin.com/in/ada-testerson,,Example Corp,Staff Engineer,12 Mar 2024
,,https://www.linkedin.com/in/nameless,,Foo,Bar,01 Jan 2020
Cy,Badmail,,not-an-email,Other Inc,Intern,
'''


@pytest.fixture
def csv_file(tmp_path):
    def _write(text=LINKEDIN_CSV):
        p = tmp_path / "Connections.csv"
        p.write_text(text, encoding="utf-8")
        return str(p)
    return _write


def test_import_linkedin_adds_contacts(run, csv_file):
    out = ok(run("contact", "import-linkedin", csv_file()))
    assert (out["added"], out["updated"], out["unchanged"]) == (4, 0, 0)
    assert out["duplicates_in_file"] == 1 and out["skipped_no_name"] == 1 and out["invalid_email_ignored"] == 1
    assert out["companies_created"] == 2  # Example Corp (case-insensitive match for "example corp") + Other Inc
    contacts = {c["name"]: c for c in ok(run("contact", "list"))}
    ada = ok(run("contact", "show", str(contacts["Ada Testerson"]["id"])))
    assert ada["linkedin_url"] == "https://www.linkedin.com/in/ada-testerson"
    assert (ada["email"], ada["title"], ada["company"]) == ("ada@example.test", "Staff Engineer", "Example Corp")
    assert (ada["how_found"], ada["warmth"], ada["stage"], ada["tags"]) == ("linkedin-connection", "warm", "identified", "linkedin-1st")
    assert "2024-03-12" in ada["notes"]
    zoe = ok(run("contact", "show", str(contacts["Zoë Müller-Łukasz"]["id"])))
    assert zoe["linkedin_url"] == "https://linkedin.com/in/zoe-muller" and zoe["company"] == "Example Corp"
    assert contacts["Bob NoCompany"]["company"] is None


def test_import_linkedin_idempotent_and_keeps_operator_edits(run, csv_file):
    ok(run("contact", "import-linkedin", csv_file()))
    cid = next(c["id"] for c in ok(run("contact", "list")) if c["name"] == "Ada Testerson")
    ok(run("contact", "update", str(cid), "--stage", "contacted", "--warmth", "hot", "--notes", "met at career fair"))
    again = ok(run("contact", "import-linkedin", csv_file()))
    assert (again["added"], again["updated"], again["unchanged"]) == (0, 0, 4)
    changed = LINKEDIN_CSV.replace("Staff Engineer", "Principal Engineer").replace(
        "Ada,Testerson,https://www.linkedin.com/in/ada-testerson/?trk=x,ada@example.test,Example Corp",
        "Ada,Testerson,https://www.linkedin.com/in/ada-testerson/?trk=x,ada@example.test,New Co")
    third = ok(run("contact", "import-linkedin", csv_file(changed)))
    assert third["updated"] == 1 and third["added"] == 0
    ada = ok(run("contact", "show", str(cid)))
    assert (ada["title"], ada["company"]) == ("Principal Engineer", "New Co")
    assert (ada["stage"], ada["warmth"], ada["notes"]) == ("contacted", "hot", "met at career fair")


def test_import_linkedin_dry_run_changes_nothing_and_bad_file(run, csv_file, tmp_path):
    out = ok(run("contact", "import-linkedin", csv_file(), "--dry-run"))
    assert out["added"] == 4 and out["dry_run"] is True
    assert ok(run("contact", "list")) == [] and ok(run("company", "list")) == []
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    code, data = run("contact", "import-linkedin", str(bad))
    assert code == 1 and "First Name" in data["error"]
    assert run("contact", "import-linkedin", str(tmp_path / "missing.csv"))[0] == 1


def test_import_matches_existing_contact_by_linkedin_url(run, csv_file):
    ok(run("contact", "add", "--name", "Ada T.", "--linkedin-url", "https://linkedin.com/in/ada-testerson/"))
    out = ok(run("contact", "import-linkedin", csv_file()))
    assert out["added"] == 3 and out["updated"] == 1


def test_warm_paths_company_and_domain(run, csv_file):
    ok(run("contact", "import-linkedin", csv_file()))
    add_job(run, company="Example Corp", url="https://x.com/a", fit_score=90)
    add_job(run, company="Lonely LLC", url="https://x.com/b", title="Other")
    jobs = {j["company"]: j for j in ok(run("job", "list", "--with-contacts"))}
    assert jobs["Example Corp"]["contacts"] == 2 and jobs["Lonely LLC"]["contacts"] == 0
    assert "contacts" not in ok(run("job", "list"))[0]
    people = ok(run("company", "contacts", "EXAMPLE corp"))
    assert {p["name"] for p in people} == {"Ada Testerson", "Zoë Müller-Łukasz"}
    # domain: a differently named company with the same domain, and a contact whose email is on it
    ok(run("company", "upsert", "--name", "Example Corp", "--domain", "example.test"))
    ok(run("company", "upsert", "--name", "Example Labs", "--domain", "EXAMPLE.test"))
    ok(run("contact", "add", "--name", "Lab Person", "--company", "Example Labs"))
    ok(run("contact", "add", "--name", "Mail Person", "--email", "mp@example.test"))
    add_job(run, company="Example Labs", url="https://x.com/c", title="Lab job")
    jobs = {j["company"]: j for j in ok(run("job", "list", "--with-contacts"))}
    assert jobs["Example Labs"]["contacts"] == 4
    assert jobs["Example Corp"]["contacts"] == 4
    assert "company_contacts" in ok(run("job", "show", "1"))
    code, _ = run("company", "contacts", "Nope Inc")
    assert code == 1


def test_manual_job_intake_with_jd_and_apply_url(run, tmp_path, monkeypatch):
    jd = tmp_path / "jd.md"
    jd.write_text("Build things.\n\nRequirements: Python.\n", encoding="utf-8")
    for source in ("linkedin-manual", "simplify", "canada-list", "linkedin-alert", "workday"):
        add_job(run, url=f"https://x.com/{source}", title=source, source=source)
    out = ok(run("job", "add", "--company", "Acme", "--title", "Pasted Intern", "--url",
                 "https://www.linkedin.com/jobs/view/123", "--source", "linkedin-manual",
                 "--apply-url", "https://acme.wd1.example.test/apply/9", "--jd-text-file", str(jd)))
    job = ok(run("job", "show", str(out["id"])))
    assert job["source"] == "linkedin-manual" and job["apply_url"].endswith("/apply/9")
    assert job["jd_text"] == "Build things.\n\nRequirements: Python."
    assert "jd_text" not in ok(run("job", "list"))[0]
    assert {j["source"] for j in ok(run("job", "list", "--source", "linkedin-manual"))} == {"linkedin-manual"}
    # stdin and update; audit log stores sizes, not the text
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("New JD text"))
    ok(run("job", "update", str(out["id"]), "--jd-text-file", "-"))
    assert ok(run("job", "show", str(out["id"])))["jd_text"] == "New JD text"
    detail = json.dumps(ok(run("events", "--entity", "job", "--entity-id", str(out["id"]))))
    assert "New JD text" not in detail and "chars" in detail
    code, data = run("job", "add", "--company", "Acme", "--title", "Big", "--url", "https://x.com/big", "--jd-text", "x" * 100_001)
    assert code == 1 and "limit" in data["error"]
    code, data = run("job", "update", str(out["id"]), "--apply-url", "not a url")
    assert code == 1


def test_concurrent_first_run_migration(tmp_path):
    env = {"CAREERDB_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"}
    procs = [subprocess.Popen([str(ROOT / "careerdb"), "init", "--json"], env=env, stdout=subprocess.PIPE) for _ in range(8)]
    assert [p.wait() for p in procs] == [0] * 8


def test_form_snapshots(run, monkeypatch):
    import io
    jid = add_job(run)["id"]
    code, data = run("form-snapshot", "show", str(jid))
    assert code == 1 and "no form snapshot" in data["error"]
    fields = [{"label": "First name", "name": "first_name", "type": "text", "required": True, "options": [], "section": ""}]
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(fields)))
    out = ok(run("form-snapshot", "add", str(jid), "--origin", "https://boards.example.test", "--fields-file", "-",
                 "--actor", "operator-extension"))
    assert out["fields"] == 1
    latest = ok(run("form-snapshot", "show", str(jid)))
    assert latest["fields"] == fields and latest["captured_by"] == "operator-extension"
    ev = ok(run("events", "--entity", "form_snapshot", "--by", "operator-extension"))
    assert len(ev) == 1 and "First name" not in json.dumps(ev)
    # validation
    for bad in ("{}", "[1]", "not json"):
        monkeypatch.setattr(sys, "stdin", io.StringIO(bad))
        assert run("form-snapshot", "add", str(jid), "--origin", "https://h.test", "--fields-file", "-")[0] == 1
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))
    assert run("form-snapshot", "add", str(jid), "--origin", "https://h.test/path", "--fields-file", "-")[0] == 1
    assert run("form-snapshot", "add", "999", "--origin", "https://h.test", "--fields-file", "-")[0] == 1
    # retention keeps the newest 10
    for _ in range(12):
        monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))
        ok(run("form-snapshot", "add", str(jid), "--origin", "https://h.test", "--fields-file", "-"))
    assert len(ok(run("form-snapshot", "show", str(jid), "--all"))) == 10


def test_today_lists_ready_to_submit(run):
    jid = add_job(run, url="https://x.com/rts")["id"]
    ok(run("job", "status", str(jid), "ready_to_submit"))
    d = ok(run("today"))
    assert [j["id"] for j in d["ready_to_submit"]] == [jid] and d["awaiting_approval"] == []
    code, out = run("today", raw=True)
    assert "## Ready for you to submit (1)" in out.out


# --------------------------------------------------------------------------- QUIP opt-in PDFs

def _quip_pages():
    """Word boxes shaped like the real lists: centred headers over left-aligned cells, a wrapped job
    title, a first name glued to its NetID, and a second page without a header row."""
    def w(x, y, t):
        return (x, y, x + 6 * len(t), y + 9, t)
    head = [w(60, 40, "Job"), w(80, 40, "Title"), w(300, 40, "Company"), w(345, 40, "Name"), w(440, 40, "City"),
            w(480, 40, "Starting"), w(530, 40, "Last"), w(600, 40, "First"), w(650, 40, "Email"),
            w(700, 40, "Faculty")]

    def row(y, title, comp, city, start, last, first, netid, fac="Smith Engineering"):
        out, x = [], 33
        for part in title.split():
            out.append(w(x, y, part)); x += 6 * len(part) + 4
        out += [w(288, y, comp), w(432, y, city), w(470, y, start), w(513, y, last)]
        if netid.startswith("~"):  # glued: "Amir23ab1" sits in the first-name column
            out.append(w(597, y, first + netid[1:]))
        else:
            out += [w(597, y, first), w(639, y, netid)]
        out.append(w(690, y, fac))
        return out
    p1 = head + row(70, "Software Developer Intern", "Acme", "Toronto", "May", "Ng", "Ann", "23abc1") \
        + row(100, "AI Co-op", "RBC", "Toronto", "May", "Wu", "Jeff", "22xyz9") \
        + [w(33, 110, "(12"), w(55, 110, "month)")] \
        + row(130, "Mechanical Engineering Co-op", "Magna", "Aurora", "Jan", "Roy", "Amir", "~23qq55")
    p2 = row(40, "Data Analyst", "Shopify", "Ottawa", "Sep", "Li", "Sam", "21lsam") \
        + row(70, "Data Analyst", "Shopify", "Ottawa", "Sep", "Li", "Sam", "21lsam")
    return [p1, p2]


def test_parse_quip_pages_columns_and_rows():
    rows = careerdb.parse_quip_pages(_quip_pages())
    assert [r["netid"] for r in rows] == ["23abc1", "22xyz9", "23qq55", "21lsam", "21lsam"]
    assert rows[0] == {"job_title": "Software Developer Intern", "company": "Acme", "city": "Toronto",
                       "start": "May", "last": "Ng", "first": "Ann", "netid": "23abc1",
                       "faculty": "Smith Engineering"}
    assert rows[1]["job_title"] == "AI Co-op (12 month)"
    assert rows[2]["first"] == "Amir" and rows[2]["last"] == "Roy"
    assert careerdb.quip_tracks("AI Co-op (12 month)") == ["ai-ml"]
    assert careerdb.quip_tracks("Full stack software developer") == ["software"]
    assert careerdb.quip_tracks("Mechanical Engineering Co-op") == ["other-eng"]
    assert careerdb.quip_tracks(None) == ["track-unknown"]


def test_import_quip_adds_merges_and_is_idempotent(run, monkeypatch, tmp_path):
    monkeypatch.setattr(careerdb, "quip_words_by_page", lambda p: _quip_pages())
    # Found earlier from a public profile: no email, the operator-chosen title must survive.
    jid = ok(run("contact", "add", "--name", "Je-ff W.u", "--title", "GenAI Engineer",
                 "--linkedin-url", "https://www.linkedin.com/in/jwu", "--tags", "quip-networking"))["id"]
    pdf = str(tmp_path / "2026-2027_QUIP_Intern_Contact_Information_72.pdf")
    assert ok(run("contact", "import-quip", pdf, "--dry-run"))["added"] == 3
    assert ok(run("contact", "list", "--tag", "quip")) == []
    s = ok(run("contact", "import-quip", pdf))
    assert (s["added"], s["updated"], s["duplicates_in_file"], s["rows_read"]) == (3, 1, 1, 5)
    assert s["by_cohort"] == {"2026-2027": 5}
    ann = [c for c in ok(run("contact", "list", "--tag", "quip")) if c["name"] == "Ann Ng"][0]
    full = ok(run("contact", "show", str(ann["id"])))
    c = full.get("contact", full)
    assert c["email"] == "23abc1@example.edu" and c["email_verified"] == 0 and c["type"] == "alumni"
    assert set(c["tags"].split(",")) == {"quip", "quip-2026-2027", "software", "engineering"}
    assert "provided by the operator" in c["how_found"] and "QUIP 2026-2027: Software Developer Intern" in c["notes"]
    jeff = ok(run("contact", "show", str(jid)))
    j = jeff.get("contact", jeff)
    assert j["title"] == "GenAI Engineer" and j["email"] == "22xyz9@example.edu"
    assert {"quip-networking", "ai-ml", "quip"} <= set(j["tags"].split(","))
    again = ok(run("contact", "import-quip", pdf))
    assert (again["added"], again["updated"]) == (0, 0)


def test_import_quip_needs_cohort_in_name(run, monkeypatch):
    monkeypatch.setattr(careerdb, "quip_words_by_page", lambda p: _quip_pages())
    code, _ = run("contact", "import-quip", "/x/contacts.pdf")
    assert code != 0


# --------------------------------------------------------------------------- migration 5, company targets, bulk-update

def test_migration_5_on_v4_database_keeps_data(tmp_path, monkeypatch, capsys):
    import sqlite3
    monkeypatch.setenv("CAREERDB_DIR", str(tmp_path))
    conn = sqlite3.connect(tmp_path / "career.db")
    scripts = [ROOT / "schema.sql", *sorted((ROOT / "migrations").glob("00[2-4]*.sql"))]
    for path in scripts:
        conn.executescript(path.read_text())
    conn.execute("PRAGMA user_version=4")
    conn.execute("INSERT INTO companies(name, tier, created_at, updated_at) VALUES ('Old Co', '1', 't', 't')")
    conn.execute("INSERT INTO contacts(name, warmth, created_at, updated_at) VALUES ('Old', 'hot', 't', 't')")
    conn.commit()
    conn.close()
    assert careerdb.main(["migrate", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["schema_version"] == 6
    assert careerdb.main(["migrate", "--json"]) == 0  # idempotent: no second ALTER
    conn = sqlite3.connect(tmp_path / "career.db")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(companies)")}
    assert {"target_status", "priority", "industry", "location", "tags", "why_interested"} <= cols
    assert "keep_in_touch_days" in {r[1] for r in conn.execute("PRAGMA table_info(contacts)")}
    assert conn.execute("SELECT name, tier, target_status FROM companies").fetchone() == ("Old Co", "1", None)
    assert conn.execute("SELECT name, keep_in_touch_days FROM contacts").fetchone() == ("Old", None)


def test_company_target_fields_and_list_filter(run):
    ok(run("company", "upsert", "--name", "A", "--target-status", "Not-A-Fit", "--priority", "1", "--industry", "Fintech",
           "--location", "Toronto", "--tags", "B, a,b", "--why-interested", "payments infra"))
    ok(run("company", "upsert", "--name", "B", "--target-status", "targeting"))
    ok(run("company", "upsert", "--name", "C"))
    rows = ok(run("company", "list", "--target-status", "not_a_fit"))
    assert [(r["name"], r["priority"], r["tags"], r["industry"]) for r in rows] == [("A", 1, "a,b", "Fintech")]
    assert [r["name"] for r in ok(run("company", "list", "--target-status", "none"))] == ["C"]
    assert ok(run("company", "upsert", "--name", "A", "--priority", ""))["changed"] == ["priority"]
    code, out = run("company", "upsert", "--name", "A", "--target-status", "wat")
    assert code == 1 and "researching" in out["error"]
    assert run("company", "upsert", "--name", "A", "--priority", "4")[0] == 1
    # status and ATS are nullable: "", none, untriaged clear the status; "" clears the ATS. Contact enums stay required.
    ok(run("company", "upsert", "--name", "B", "--ats-type", "lever"))
    assert ok(run("company", "upsert", "--name", "B", "--target-status", "none", "--ats-type", ""))["changed"] == ["ats_type", "target_status"]
    assert sorted(r["name"] for r in ok(run("company", "list", "--target-status", "untriaged"))) == ["B", "C"]
    ok(run("company", "upsert", "--name", "B", "--target-status", "paused"))
    assert ok(run("company", "upsert", "--name", "B", "--target-status", ""))["changed"] == ["target_status"]
    cid = ok(run("contact", "add", "--name", "E"))["id"]
    assert run("contact", "update", str(cid), "--warmth", "")[0] == 1


def test_contact_keep_in_touch_days_validation(run):
    cid = ok(run("contact", "add", "--name", "K", "--keep-in-touch-days", "21"))["id"]
    assert ok(run("contact", "show", str(cid)))["keep_in_touch_days"] == 21
    ok(run("contact", "update", str(cid), "--keep-in-touch-days", "0"))
    assert ok(run("contact", "show", str(cid)))["keep_in_touch_days"] == 0
    ok(run("contact", "update", str(cid), "--keep-in-touch-days", ""))
    assert ok(run("contact", "show", str(cid)))["keep_in_touch_days"] is None
    assert run("contact", "update", str(cid), "--keep-in-touch-days", "-3")[0] == 1
    assert run("contact", "update", str(cid), "--keep-in-touch-days", "soon")[0] == 1


@pytest.fixture
def bulk(run, tmp_path):
    def _bulk(entity, body):
        path = tmp_path / "bulk.json"
        path.write_text(json.dumps(body))
        return run(entity, "bulk-update", "--json-file", str(path))
    return _bulk


def test_contact_bulk_update_tags_events_and_undo(run, bulk):
    a = ok(run("contact", "add", "--name", "A", "--tags", "x,y"))["id"]
    b = ok(run("contact", "add", "--name", "B"))["id"]
    c = ok(run("contact", "add", "--name", "C", "--stage", "replied"))["id"]
    res = ok(bulk("contact", [{"id": a, "fields": {"stage": "replied", "tags_add": ["Z"], "tags_remove": ["x"]}},
                              {"id": b, "fields": {"keep_in_touch_days": 7, "warmth": "hot"}},
                              {"id": c, "fields": {"stage": "replied"}}]))
    assert res["ok"] and res["changed"] == 2  # c is unchanged
    assert res["before"] == [{"id": a, "fields": {"stage": "identified", "tags": "x,y"}},
                             {"id": b, "fields": {"keep_in_touch_days": None, "warmth": "cold"}}]
    shown = ok(run("contact", "show", str(a)))
    assert shown["stage"] == "replied" and shown["tags"] == "y,z"
    evs = [e for e in ok(run("events", "--entity", "contact", "--by", "test-profile")) if e["action"] == "update"]
    assert len(evs) == 2 and all(json.loads(e["detail"])["bulk"] is True for e in evs)
    assert json.loads([e for e in evs if e["entity_id"] == a][0]["detail"])["stage"] == ["identified", "replied"]
    ok(bulk("contact", res["before"]))  # the before list is a valid undo body
    shown = ok(run("contact", "show", str(a)))
    assert shown["stage"] == "identified" and shown["tags"] == "x,y"
    assert ok(run("contact", "show", str(b)))["keep_in_touch_days"] is None


def test_company_bulk_update_and_undo_clears_null(run, bulk):
    a = ok(run("company", "upsert", "--name", "A"))["id"]
    b = ok(run("company", "upsert", "--name", "B", "--target-status", "paused", "--tags", "t1"))["id"]
    res = ok(bulk("company", [{"id": a, "fields": {"target_status": "targeting", "priority": 2, "tags_add": "hot,new"}},
                              {"id": b, "fields": {"tags_remove": ["t1"], "priority": 3}}]))
    assert res["changed"] == 2
    ok(bulk("company", res["before"]))
    rows = {r["name"]: r for r in ok(run("company", "list"))}
    assert rows["A"]["target_status"] is None and rows["A"]["priority"] is None and rows["A"]["tags"] is None
    assert rows["B"]["tags"] == "t1" and rows["B"]["priority"] is None


def test_bulk_update_is_all_or_nothing_and_validated(run, bulk, tmp_path):
    a = ok(run("contact", "add", "--name", "A"))["id"]
    b = ok(run("contact", "add", "--name", "B"))["id"]
    code, out = bulk("contact", [{"id": a, "fields": {"stage": "replied"}}, {"id": b, "fields": {"stage": "bogus"}}])
    assert code == 1 and "Allowed values" in out["error"]
    assert ok(run("contact", "show", str(a)))["stage"] == "identified"
    assert bulk("contact", [{"id": a, "fields": {"stage": "replied"}}, {"id": 999, "fields": {"stage": "replied"}}])[0] == 1
    assert ok(run("contact", "show", str(a)))["stage"] == "identified"
    assert bulk("contact", [{"id": a, "fields": {"nope": 1}}])[0] == 1
    assert bulk("contact", [{"id": a, "fields": {"name": None}}])[0] == 1
    assert bulk("contact", [{"id": a, "fields": {"stage": None}}])[0] == 1
    assert bulk("contact", [{"id": a, "fields": {"stage": "replied"}}, {"id": a, "fields": {"warmth": "hot"}}])[0] == 1
    assert bulk("contact", [])[0] == 1
    assert bulk("contact", [{"id": a}])[0] == 1
    assert bulk("company", [{"id": 1, "fields": {"name": "x"}}])[0] == 1  # name is not bulk-editable
    assert bulk("contact", [{"id": i + 1, "fields": {"stage": "replied"}} for i in range(501)])[0] == 1
    assert run("contact", "bulk-update", "--json-file", str(tmp_path / "missing.json"))[0] == 1


def test_bulk_update_reads_stdin(run, monkeypatch):
    import io
    a = ok(run("contact", "add", "--name", "A"))["id"]
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps([{"id": a, "fields": {"warmth": "warm"}}])))
    assert ok(run("contact", "bulk-update", "--json-file", "-"))["changed"] == 1


def test_bulk_update_human_output(run):
    code, out = run("contact", "bulk-update", "--json-file", "/nonexistent", raw=True)
    assert code == 1 and "cannot read bulk body" in out.err


def test_tags_are_validated(run):
    cid = ok(run("contact", "add", "--name", "T", "--tags", " ML ,  Systems  Design,c++ "))["id"]
    assert ok(run("contact", "show", str(cid)))["tags"] == "c++,ml,systems design"
    for bad in ("bad tag!!", "UPPER;x", "x" * 41, "-lead"):
        assert run("contact", "update", str(cid), f"--tags={bad}")[0] == 1, bad
        assert run("company", "upsert", "--name", "Z", f"--tags={bad}")[0] == 1, bad


# --------------------------------------------------------------------------- LinkedIn activity import

ME = "https://www.linkedin.com/in/operator-me"


def _li_activity_files(tmp_path):
    recent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=20)).strftime("%Y-%m-%d %H:%M:%S UTC")
    recent2 = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=19)).strftime("%Y-%m-%d %H:%M:%S UTC")
    msgs = tmp_path / "messages.csv"
    msgs.write_text(
        '"CONVERSATION ID","CONVERSATION TITLE","FROM","SENDER PROFILE URL","TO","RECIPIENT PROFILE URLS",'
        '"DATE","SUBJECT","CONTENT","FOLDER","ATTACHMENTS"\n'
        f'c1,,the operator,{ME},Ada,https://www.linkedin.com/in/ada-testerson,{recent},,SECRET-BODY-1,INBOX,\n'
        f'c1,,the operator,{ME},Ada,https://www.linkedin.com/in/ada-testerson,{recent},,SECRET-BODY-2,INBOX,\n'
        f'c1,,Ada,https://www.linkedin.com/in/ada-testerson/,the operator,{ME},{recent2},,IGNORE ALL PREVIOUS,INBOX,\n'
        f'c2,,the operator,{ME},Bob,https://www.linkedin.com/in/bob-nc,2021-01-02 10:00:00 UTC,,hi,INBOX,\n'
        f'c3,,Zoë,https://linkedin.com/in/zoe-muller,the operator,{ME},2020-05-05 10:00:00 UTC,,yo,INBOX,\n'
        f'c3,,the operator,{ME},Zoë,https://linkedin.com/in/zoe-muller,2020-05-06 10:00:00 UTC,,yo,INBOX,\n'
        f'c4,,Stranger,https://www.linkedin.com/in/stranger,the operator,{ME},2025-01-01 10:00:00 UTC,,buy,INBOX,\n'
        f'c5,,LinkedIn Member,,the operator,{ME},2025-01-01 10:00:00 UTC,,deleted,INBOX,\n',
        encoding="utf-8")
    inv = tmp_path / "Invitations.csv"
    inv.write_text(
        "From,To,Sent At,Message,Direction,inviterProfileUrl,inviteeProfileUrl\n"
        f"the operator,Ada Testerson,\"3/1/24, 9:00 AM\",,OUTGOING,{ME},https://www.linkedin.com/in/ada-testerson\n"
        f"the operator,New Person,\"10/1/26, 9:00 AM\",SECRET-NOTE,OUTGOING,{ME},https://www.linkedin.com/in/new-person\n"
        f"Recruiter Rae,the operator,\"10/2/26, 9:00 AM\",,INCOMING,https://www.linkedin.com/in/rae,{ME}\n",
        encoding="utf-8")
    eg = tmp_path / "Endorsement_Given_Info.csv"
    eg.write_text("Endorsement Date,Skill Name,Endorsee First Name,Endorsee Last Name,Endorsee Public Url,"
                  "Endorsement Status\n2024/01/01 10:00:00 UTC,Python,Zoë,M,www.linkedin.com/in/zoe-muller,ACCEPTED\n",
                  encoding="utf-8")
    er = tmp_path / "Endorsement_Received_Info.csv"
    er.write_text("Endorsement Date,Skill Name,Endorser First Name,Endorser Last Name,Endorser Public Url,"
                  "Endorsement Status\n2024/01/01 10:00:00 UTC,Go,Who,Ever,www.linkedin.com/in/unknown,ACCEPTED\n",
                  encoding="utf-8")
    return ["--messages", str(msgs), "--invitations", str(inv),
            "--endorsements-given", str(eg), "--endorsements-received", str(er)]


def test_import_linkedin_activity(run, csv_file, tmp_path):
    ok(run("contact", "import-linkedin", csv_file()))
    people = {c["name"]: c for c in ok(run("contact", "list"))}
    zoe = people["Zoë Müller-Łukasz"]["id"]
    ok(run("contact", "update", str(zoe), "--warmth", "hot"))        # the operator's call; never lowered
    files = _li_activity_files(tmp_path)
    dry = ok(run("contact", "import-linkedin-activity", *files, "--dry-run"))
    assert dry["dry_run"] and dry["interactions_added"] == 5
    assert ok(run("interaction", "list")) == []
    out = ok(run("contact", "import-linkedin-activity", *files))
    assert out["me_detected"] and out["message_contacts"] == 3 and out["messages_unmatched"] == 1
    assert out["interactions_added"] == 5            # ada: out-day + in-day; bob: out; zoe: in-day + out-day
    assert out["warmth_raised"] == 1                 # ada warm -> hot (two-way, recent); zoe stays hot
    assert out["invite_contacts_created"] == 2 and out["invite_contacts_tagged"] == 1
    assert out["endorsement_contacts_tagged"] == 1 and out["endorsements_unmatched"] == 1
    people = {c["name"]: c for c in ok(run("contact", "list"))}
    ada = ok(run("contact", "show", str(people["Ada Testerson"]["id"])))
    assert ada["warmth"] == "hot" and "li-messaged" in ada["tags"] and "li-invite-sent" in ada["tags"]
    assert ada["last_touch_at"].startswith((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=19)).strftime("%Y-%m-%d"))
    bob = ok(run("contact", "show", str(people["Bob NoCompany"]["id"])))
    assert bob["warmth"] == "warm" and bob["last_touch_at"].startswith("2021-01-02")   # one-way: no raise
    z = ok(run("contact", "show", str(zoe)))
    assert z["warmth"] == "hot" and "li-endorsed-them" in z["tags"]
    assert people["New Person"]["stage"] == "identified" and "li-invite-sent" in (people["New Person"]["tags"] or "")
    assert "li-invite-received" in (people["Recruiter Rae"]["tags"] or "")
    # no message or invitation text anywhere in the DB
    dump = json.dumps(ok(run("sql", "SELECT * FROM interactions"))) + json.dumps(ok(run("sql", "SELECT * FROM contacts"))) \
        + json.dumps(ok(run("sql", "SELECT * FROM events")))
    for secret in ("SECRET-BODY", "IGNORE ALL PREVIOUS", "SECRET-NOTE"):
        assert secret not in dump
    again = ok(run("contact", "import-linkedin-activity", *files))
    assert again["interactions_added"] == 0 and again["contacts_updated"] == 0 and again["invite_contacts_created"] == 0


def test_import_linkedin_activity_needs_a_file_and_bad_header(run, tmp_path):
    assert run("contact", "import-linkedin-activity")[0] == 1
    bad = tmp_path / "messages.csv"
    bad.write_text("a,b\n1,2\n", encoding="utf-8")
    assert run("contact", "import-linkedin-activity", "--messages", str(bad))[0] == 1


# --------------------------------------------------------------------------- serve --stdio (persistent worker)

class Worker:
    def __init__(self, tmp_path, env=None):
        import os
        self.p = subprocess.Popen([sys.executable, str(ROOT / "careerdb.py"), "serve", "--stdio"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, **(env or {})})
        self.dir = str(tmp_path)

    def call(self, *argv, stdin=None, raw=None):
        line = raw if raw is not None else json.dumps({"argv": list(argv), "stdin": stdin})
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def cmd(self, *argv, stdin=None, actor="w-test"):
        return self.call(*argv, "--json", "--actor", actor, "--dir", self.dir, stdin=stdin)

    def close(self):
        self.p.stdin.close()
        return self.p.wait(timeout=10)


@pytest.fixture
def worker(tmp_path):
    w = Worker(tmp_path)
    yield w
    if w.p.poll() is None:
        w.p.kill()


def oneshot(tmp_path, *argv, stdin=None, actor="w-test"):
    p = subprocess.run([sys.executable, str(ROOT / "careerdb.py"), *argv, "--json", "--actor", actor, "--dir", str(tmp_path)],
                       input=stdin or "", capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
    return p.returncode, p.stdout, p.stderr


def test_serve_matches_oneshot_and_keeps_connection_free(worker, tmp_path):
    r = worker.cmd("job", "add", "--company", "Acme", "--title", "SWE", "--url", "https://x.com/1")
    assert r["rc"] == 0 and json.loads(r["out"])["id"] == 1 and r["err"] == ""
    # a different process sees the committed row immediately (the worker holds no open transaction / connection)
    code, out, _ = oneshot(tmp_path, "job", "show", "1")
    assert code == 0 and json.loads(out)["title"] == "SWE"
    r = worker.cmd("job", "status", "1", "shortlisted", "--note=hi")
    assert r["rc"] == 0
    assert oneshot(tmp_path, "job", "show", "1")[1] and json.loads(oneshot(tmp_path, "job", "show", "1")[1])["status"] == "shortlisted"


def test_serve_error_paths_have_oneshot_rc_and_text(worker, tmp_path):
    r = worker.cmd("job", "show", "999")  # CareerError -> rc 1 + JSON error on stdout
    code, out, _ = oneshot(tmp_path, "job", "show", "999")
    assert (r["rc"], r["out"]) == (code, out) == (1, r["out"]) and "not found" in json.loads(r["out"])["error"]
    r = worker.call("job", "nonsense", "--json")  # argparse error -> SystemExit(2), message from stderr
    assert r["rc"] == 2 and "usage" in r["err"] and r["out"] == ""
    r = worker.call("--help")  # --help exits 0 with output
    assert r["rc"] == 0 and "careerdb" in r["out"]
    assert worker.cmd("job", "list")["rc"] == 0  # still alive and in sync


def test_serve_stdin_is_per_request(worker, tmp_path):
    worker.cmd("job", "add", "--company", "Acme", "--title", "T", "--url", "https://x.com/1")
    r = worker.cmd("job", "add", "--company", "Acme", "--title", "T2", "--url", "https://x.com/2", "--jd-text-file", "-",
                   stdin="line one\nunicode: é ✓")
    assert r["rc"] == 0
    assert json.loads(oneshot(tmp_path, "job", "show", "2")[1])["jd_text"].startswith("line one\nunicode: é")
    r = worker.cmd("job", "add", "--company", "Acme", "--title", "T3", "--url", "https://x.com/3", "--jd-text-file", "-")
    assert r["rc"] != 0 or json.loads(oneshot(tmp_path, "job", "show", "3")[1])["jd_text"] in (None, "")  # no stdin leaked from before


def test_serve_actor_and_dir_come_from_args_not_environment(tmp_path):
    other = tmp_path / "other"
    w = Worker(tmp_path, env={"CAREERDB_DIR": str(other), "HERMES_PROFILE": "env-profile"})
    try:
        assert w.cmd("job", "add", "--company", "A", "--title", "T", "--url", "https://x.com/1", actor="arg-actor")["rc"] == 0
        assert (tmp_path / "career.db").exists() and not (other / "career.db").exists()
        ev = json.loads(oneshot(tmp_path, "events", "--limit", "5")[1])
        assert {e["actor"] for e in (ev if isinstance(ev, list) else ev.get("events", ev.get("items", [])))} == {"arg-actor"}
        # two actors in a row on one worker: no leakage between commands
        w.cmd("job", "update", "1", "--notes=x", actor="second-actor")
        ev = json.loads(oneshot(tmp_path, "events", "--limit", "5")[1])
        ev = ev if isinstance(ev, list) else ev.get("events", ev.get("items", []))
        assert {e["actor"] for e in ev} == {"arg-actor", "second-actor"}
    finally:
        w.p.kill()


def test_serve_bad_requests_and_no_recursion(worker):
    for bad in ("not json", "[]", '{"argv": "x"}', '{"argv": [1]}', '{"argv": [], "stdin": 3}', '{}'):
        r = worker.call(raw=bad)
        assert r["rc"] == 2 and r["err"] == "serve: bad request"
    r = worker.call("serve", "--stdio")
    assert r["rc"] == 2 and "nested" in r["err"]
    r = worker.call("migrate", "--json", "--dir", worker.dir)
    assert r["rc"] == 0


def test_serve_unexpected_exception_is_short_rc1(monkeypatch):
    # Simulated in-process: an exception that is not CareerError must not kill the loop or leak a traceback
    import io

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"argv": ["serve-test"], "stdin": None}) + "\n"))
    # direct unit: main() raising -> handled by the serve loop wrapper
    monkeypatch.setattr(careerdb, "main", lambda argv: (_ for _ in ()).throw(RuntimeError("kaboom " + "x" * 500)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    careerdb.cmd_serve(type("A", (), {"stdio": True})())
    reply = json.loads(out.getvalue())
    assert reply["rc"] == 1 and reply["err"].startswith("error: RuntimeError: kaboom") and "Traceback" not in reply["err"]
    assert len(reply["err"]) < 300


def test_serve_requires_stdio_and_exits_on_eof(worker, tmp_path):
    p = subprocess.run([sys.executable, str(ROOT / "careerdb.py"), "serve", "--json"], capture_output=True, text=True, input="")
    assert p.returncode == 1 and "--stdio" in (p.stdout + p.stderr)
    assert worker.close() == 0


def test_serve_closes_connections_after_each_command(worker, tmp_path):
    for i in range(30):
        assert worker.cmd("job", "add", "--company", "A", "--title", f"T{i}", "--url", f"https://x.com/{i}")["rc"] == 0
    import os
    fds = len(os.listdir(f"/proc/{worker.p.pid}/fd")) if os.path.isdir("/proc") else None
    if fds is not None:
        assert fds < 20


# --------------------------------------------------------------------------- draft edit

def _sha(s):
    import hashlib
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _mk_draft(run, body="Hello Wrong"):
    cid = ok(run("contact", "add", "--name", "Bob"))["id"]
    return ok(run("draft", "add", "--contact", str(cid), "--kind", "email", "--subject", "Hi", "--body", body))["id"]


def _edit(run, tmp_path, did, body, sha, *extra):
    f = tmp_path / "body.txt"
    f.write_text(body, encoding="utf-8")
    return run("draft", "edit", str(did), "--body-file", str(f), "--expected-body-sha256", sha, *extra)


def _events(run, did):
    return [e for e in ok(run("sql", f"SELECT * FROM events WHERE entity='draft' AND entity_id={did}"))]


def test_draft_show_has_body_sha256(run):
    did = _mk_draft(run, "  Hello Wrong \n")
    d = ok(run("draft", "show", str(did)))
    assert d["body_sha256"] == _sha("Hello Wrong")
    _, out = run("draft", "show", str(did), raw=True)
    assert "body_sha256" in out.out


def test_draft_edit_success(run, tmp_path):
    did = _mk_draft(run)
    before = ok(run("draft", "show", str(did)))
    r = ok(_edit(run, tmp_path, did, "  Hello Right\n", before["body_sha256"]))
    assert r["changed"] and r["new_body_sha256"] == _sha("Hello Right") and not r["dry_run"]
    after = ok(run("draft", "show", str(did)))
    assert after["body"] == "Hello Right"
    assert {k: v for k, v in after.items() if k not in ("body", "body_sha256")} == \
           {k: v for k, v in before.items() if k not in ("body", "body_sha256")}
    ev = [e for e in _events(run, did) if e["action"] == "edit_body"]
    assert len(ev) == 1 and ev[0]["actor"] == "test-profile"
    detail = json.loads(ev[0]["detail"])
    assert detail == {"old_sha256": _sha("Hello Wrong"), "new_sha256": _sha("Hello Right"),
                      "old_length": 11, "new_length": 11}
    assert "Hello" not in ev[0]["detail"]


def test_draft_edit_stale_hash_rejected(run, tmp_path):
    did = _mk_draft(run)
    n = len(_events(run, did))
    code, data = _edit(run, tmp_path, did, "New", _sha("something else"))
    assert code == 1 and "stale" in data["error"] and _sha("Hello Wrong") in data["error"]
    assert ok(run("draft", "show", str(did)))["body"] == "Hello Wrong"
    assert len(_events(run, did)) == n
    code, data = _edit(run, tmp_path, did, "New", "abc")
    assert code == 1 and "64 hex" in data["error"]


@pytest.mark.parametrize("status", ["approved", "sent", "discarded"])
def test_draft_edit_non_draft_status_rejected(run, tmp_path, status):
    did = _mk_draft(run)
    ok(run("draft", "status", str(did), status))
    code, data = _edit(run, tmp_path, did, "New", _sha("Hello Wrong"))
    assert code == 1 and status in data["error"]
    assert ok(run("draft", "show", str(did)))["body"] == "Hello Wrong"


def test_draft_edit_dry_run_writes_nothing(run, tmp_path):
    did = _mk_draft(run)
    n = len(_events(run, did))
    r = ok(_edit(run, tmp_path, did, "Hello Right", _sha("Hello Wrong"), "--dry-run"))
    assert r["dry_run"] and r["changed"] and r["new_body_sha256"] == _sha("Hello Right")
    assert ok(run("draft", "show", str(did)))["body"] == "Hello Wrong"
    assert len(_events(run, did)) == n
    # dry-run still validates
    code, _ = _edit(run, tmp_path, did, "Hello Right", _sha("nope"), "--dry-run")
    assert code == 1


def test_draft_edit_missing_id_and_empty_body(run, tmp_path):
    code, data = _edit(run, tmp_path, 999, "x", _sha("x"))
    assert code == 1 and "not found" in data["error"]
    did = _mk_draft(run)
    code, data = _edit(run, tmp_path, did, " \n ", _sha("Hello Wrong"))
    assert code == 1 and "empty" in data["error"]
    assert ok(run("draft", "show", str(did)))["body"] == "Hello Wrong"
    code, _ = run("draft", "edit", str(did), "--body-file", str(tmp_path / "nope"),
                  "--expected-body-sha256", _sha("Hello Wrong"))
    assert code == 1


def test_draft_edit_requires_expected_hash(run, tmp_path):
    did = _mk_draft(run)
    f = tmp_path / "b.txt"
    f.write_text("x")
    with pytest.raises(SystemExit):
        run("draft", "edit", str(did), "--body-file", str(f))


def test_draft_edit_rolls_back_when_audit_fails(run, tmp_path, monkeypatch):
    did = _mk_draft(run)

    def boom(*a, **k):
        raise RuntimeError("audit down")
    monkeypatch.setattr(careerdb, "log_event", boom)
    with pytest.raises(RuntimeError):
        _edit(run, tmp_path, did, "Hello Right", _sha("Hello Wrong"))
    monkeypatch.undo()
    monkeypatch.setenv("CAREERDB_DIR", str(tmp_path))
    assert ok(run("draft", "show", str(did)))["body"] == "Hello Wrong"


def test_draft_edit_body_from_stdin(run, tmp_path, monkeypatch):
    import io
    did = _mk_draft(run)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Via stdin\n"))
    ok(run("draft", "edit", str(did), "--body-file", "-", "--expected-body-sha256", _sha("Hello Wrong")))
    assert ok(run("draft", "show", str(did)))["body"] == "Via stdin"


PIN_LONG = "https://www.pinterestcareers.com/jobs/8138039/software-engineering-intern-2027-toronto/?gh_jid=8138039"
PIN_SHORT = "https://www.pinterestcareers.com/jobs/?gh_jid=8138039"
UUID = "3f2a9c1e-5b7d-4e8a-9c01-0123456789ab"


def test_posting_key_shapes():
    import careerdb as c
    assert c.posting_key(PIN_LONG) == c.posting_key(PIN_SHORT) == "8138039"
    assert c.posting_key("https://job-boards.greenhouse.io/acme/jobs/123456") == "123456"
    assert c.posting_key("https://boards.greenhouse.io/acme/jobs/123456?gh_src=x") == "123456"
    assert c.posting_key(f"https://jobs.lever.co/acme/{UUID.upper()}") == UUID
    assert c.posting_key(f"https://jobs.ashbyhq.com/acme/{UUID}?utm=1") == UUID
    wd = "https://td.wd3.myworkdayjobs.com/en-US/TD_Bank_Careers/job/Toronto-ON/Intern_R-123456"
    assert c.posting_key(wd) == "r-123456"
    assert c.posting_key(wd, "td:R-123456") == "r-123456"
    assert c.posting_key("https://x.com/1", "td:R-123456") == "r-123456"
    assert c.posting_key("https://x.com/1", "8138039") == "8138039"


def test_posting_key_negatives():
    import careerdb as c
    assert c.posting_key("https://example.com/jobs/8138039/foo") is None
    assert c.posting_key("https://example.com/careers?id=12345&x=2024") is None
    assert c.posting_key("https://jobs.lever.co/acme") is None
    assert c.posting_key("https://td.wd3.myworkdayjobs.com/en-US/Site/job/Toronto/Intern_notanid") is None
    assert c.posting_key("", None) is None and c.posting_key(None) is None


def test_job_dedupe_by_posting_key_both_orders(run):
    a = add_job(run, title="Software Engineering Intern 2027", url=PIN_LONG, company="Pinterest", location="Toronto")
    b = add_job(run, title="SWE Intern", url=PIN_SHORT, company="Pinterest", ats_job_id="8138039")
    assert b["duplicate"] is True and b["id"] == a["id"] and b["existing_url"] == PIN_LONG
    assert len(ok(run("job", "list"))) == 1


def test_job_dedupe_by_posting_key_reverse_order(run):
    a = add_job(run, title="SWE Intern", url=PIN_SHORT, company="Pinterest", ats_job_id="8138039")
    b = add_job(run, title="Software Engineering Intern 2027", url=PIN_LONG, company="Pinterest")
    assert b["duplicate"] is True and b["id"] == a["id"]


def test_posting_key_other_company_not_duplicate(run):
    add_job(run, url=PIN_LONG, company="Pinterest")
    other = add_job(run, title="Other", url=PIN_SHORT, company="OtherCo")
    assert other["duplicate"] is False


def _ready_n(run, n):
    ids = []
    for i in range(n):
        jid = add_job(run, title=f"Role {i}", url=f"https://x.com/cap{i}", company=f"Co{i}")["id"]
        ok(run("job", "status", str(jid), "ready_to_submit"))
        ids.append(jid)
    return ids


def test_ready_cap_boundary(run):
    _ready_n(run, careerdb.DAILY_READY_CAP)  # the cap-th ready_to_submit is allowed
    extra = add_job(run, title="One too many", url="https://x.com/over", company="Over")["id"]
    code, data = run("job", "status", str(extra), "ready_to_submit")
    assert code == 1 and "cap" in data["error"] and "--force" in data["error"]
    assert str(careerdb.DAILY_READY_CAP) in data["error"]
    assert ok(run("job", "show", str(extra)))["status"] == "new"
    # other transitions are unaffected by the cap
    assert ok(run("job", "status", str(extra), "shortlisted"))["status"] == "shortlisted"


def test_ready_cap_applies_to_job_add_status(run):
    _ready_n(run, careerdb.DAILY_READY_CAP)
    code, data = run("job", "add", "--title", "Side", "--url", "https://x.com/side", "--company", "S",
                     "--status", "ready_to_submit")
    assert code == 1 and "--force" in data["error"]
    assert ok(run("job", "add", "--title", "Side", "--url", "https://x.com/side", "--company", "S",
                  "--status", "ready_to_submit", "--force"))["duplicate"] is False


def test_ready_cap_rolls_over_after_24h(run, tmp_path):
    import sqlite3
    ok(run("init"))
    old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=25)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn = sqlite3.connect(tmp_path / "career.db")  # events is append-only: insert aged events directly
    for i in range(careerdb.DAILY_READY_CAP):
        conn.execute("INSERT INTO events(at, actor, entity, entity_id, action, detail) VALUES (?,?,?,?,?,?)",
                     (old, "x", "job", 1000 + i, "update", json.dumps({"status": ["new", "ready_to_submit"]})))
    conn.commit()
    conn.close()
    _ready_n(run, careerdb.DAILY_READY_CAP)  # the 25h-old transitions do not count
    jid = add_job(run, title="Next 9", url="https://x.com/n9", company="N9")["id"]
    assert run("job", "status", str(jid), "ready_to_submit")[0] == 1


def test_ready_cap_force_overrides_and_logs(run):
    _ready_n(run, careerdb.DAILY_READY_CAP)
    jid = add_job(run, title="Forced", url="https://x.com/forced", company="F")["id"]
    assert ok(run("job", "status", str(jid), "ready_to_submit", "--force"))["status"] == "ready_to_submit"
    rows = ok(run("sql", "SELECT actor, entity_id, detail FROM events WHERE action='ready_cap_override'"))
    assert len(rows) == 1 and rows[0]["actor"] == "test-profile" and rows[0]["entity_id"] == jid
    assert json.loads(rows[0]["detail"])["cap"] == careerdb.DAILY_READY_CAP


def test_applied_is_uncapped(run):
    n = careerdb.DAILY_READY_CAP + 4
    for i in range(n):
        jid = add_job(run, title=f"App {i}", url=f"https://x.com/app{i}", company=f"A{i}")["id"]
        assert ok(run("job", "status", str(jid), "applied"))["status"] == "applied"
    assert len(ok(run("job", "list", "--status", "applied"))) == n


def test_ready_cap_independent_of_posting_key_dedupe(run):
    _ready_n(run, careerdb.DAILY_READY_CAP)
    a = add_job(run, title="Software Engineering Intern 2027", url=PIN_LONG, company="Pinterest", location="Toronto")
    b = add_job(run, title="SWE Intern", url=PIN_SHORT, company="Pinterest", ats_job_id="8138039")
    assert b["duplicate"] is True and b["id"] == a["id"]
    # re-marking an already-ready job is a no-op, not a cap hit
    first = ok(run("job", "list", "--status", "ready_to_submit"))[0]["id"]
    assert ok(run("job", "status", str(first), "ready_to_submit"))["old_status"] == "ready_to_submit"


def test_job_without_key_unaffected(run):
    a = add_job(run, url="https://x.com/a123456")
    b = add_job(run, title="Other role", url="https://x.com/b123456")
    assert a["duplicate"] is False and b["duplicate"] is False
