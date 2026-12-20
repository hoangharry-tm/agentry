import email, email.policy, json, os, sys
from pathlib import Path
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import mailbox_ingest as m

FX = Path(__file__).parent / "fixtures"
CFG = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text())


def load(name):
    return email.message_from_bytes((FX / f"{name}.eml").read_bytes(), policy=email.policy.default)


class FakeImap:
    def __init__(self, names, uidvalidity=7):
        self.msgs = {i + 1: (FX / f"{n}.eml").read_bytes() for i, n in enumerate(names)}
        self.uv = uidvalidity
        self.calls = []

    def select(self, box, readonly=False):
        self.calls.append(("select", box, readonly))
        return "OK", [b"1"]

    def response(self, name):
        return name, [str(self.uv).encode()]

    def uid(self, cmd, *a):
        self.calls.append((cmd, *a))
        if cmd == "SEARCH":
            return "OK", [" ".join(map(str, self.msgs)).encode()]
        if cmd == "FETCH":
            assert "BODY.PEEK" in a[1]
            return "OK", [(b"1 (UID 1 BODY[] {1}", self.msgs[int(a[0])]), b")"]
        raise AssertionError(cmd)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "STATE_DIR", tmp_path / "ingest")
    monkeypatch.setattr(m, "STATE_FILE", tmp_path / "ingest" / "state.json")
    monkeypatch.setattr(m, "INBOX_DIR", tmp_path / "inbox")
    monkeypatch.setattr(m, "VERIFY_FILE", tmp_path / "inbox" / "verification.jsonl")
    added = []
    monkeypatch.setattr(m, "add_job", lambda j: added.append(j) or True)
    return added


def test_linkedin_parse_and_scope():
    jobs = m.linkedin_jobs(m.body_parts(load("linkedin_alert"))[0])
    assert [j["id"] for j in jobs] == ["3900000001", "3900000002", "3900000003", "3900000004"]
    j = jobs[0]
    assert j["url"] == "https://www.linkedin.com/jobs/view/3900000001/"
    assert (j["title"], j["company"], j["location"]) == ("Software Engineer Intern (Summer 2027)", "Acme Robotics", "Waterloo, ON")
    kept = [j["id"] for j in jobs if m.in_scope(j, CFG["scope"])]
    assert kept == ["3900000001", "3900000002"]  # US location and non-intern dropped


def test_poll_ingests_alert_once(env):
    state = {}
    s = m.poll(FakeImap(["linkedin_alert"]), CFG, state)
    assert s["jobs_added"] == 2 and len(env) == 2
    assert state["last_uid"] == 1
    s = m.poll(FakeImap(["linkedin_alert"]), CFG, state)  # same UID again: skipped
    assert s["jobs_added"] == 0 and len(env) == 2


def test_readonly_select(env):
    f = FakeImap(["linkedin_alert"])
    m.poll(f, CFG, {})
    assert ("select", "INBOX", True) in f.calls


def test_spoofed_and_missing_authres_rejected(env):
    s = m.poll(FakeImap(["linkedin_spoofed", "linkedin_no_authres"]), CFG, {})
    assert s["jobs_added"] == 0 and env == []


def test_forged_lower_authres_ignored():
    msg = load("linkedin_spoofed")
    del msg["Authentication-Results"]
    msg["Authentication-Results"] = "mx.google.com; dkim=fail header.i=@evil.example"
    msg["Authentication-Results"] = "evil; dkim=pass header.i=@linkedin.com"
    assert m.dkim_pass_domains(msg) == set()


def test_workday_code(env):
    s = m.poll(FakeImap(["workday_code"]), CFG, {})
    rows = [json.loads(l) for l in m.VERIFY_FILE.read_text().splitlines()]
    assert s["verif"] == 1 and len(rows) == 1
    r = rows[0]
    assert set(r) == {"received_at", "sender_domain", "kind", "value", "subject_snippet"}
    assert (r["kind"], r["value"], r["sender_domain"]) == ("code", "482913", "myworkday.com")
    assert oct(m.VERIFY_FILE.stat().st_mode & 0o777) == "0o600"
    assert oct(m.VERIFY_FILE.parent.stat().st_mode & 0o777) == "0o700"


def test_greenhouse_link_https_allowlisted_only(env):
    m.poll(FakeImap(["greenhouse_link"]), CFG, {})
    rows = [json.loads(l) for l in m.VERIFY_FILE.read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["kind"] == "link"
    assert rows[0]["value"] == "https://my.greenhouse.io/users/confirm?token=abc123"


def test_marketing_and_nonverification_ignored(env):
    s = m.poll(FakeImap(["marketing", "ats_marketing"]), CFG, {})
    assert s["verif"] == 0 and env == [] and not m.VERIFY_FILE.exists()


def test_prune_24h(env):
    m.INBOX_DIR.mkdir(mode=0o700)
    old = {"received_at": "2020-01-01T00:00:00Z", "sender_domain": "x", "kind": "code", "value": "111111", "subject_snippet": ""}
    m.VERIFY_FILE.write_text(json.dumps(old) + "\n")
    m.poll(FakeImap(["workday_code"]), CFG, {})
    rows = [json.loads(l) for l in m.VERIFY_FILE.read_text().splitlines()]
    assert [r["value"] for r in rows] == ["482913"]


def test_uidvalidity_reset(env):
    state = {"uidvalidity": 1, "last_uid": 99}
    m.poll(FakeImap(["linkedin_alert"], uidvalidity=2), CFG, state)
    assert state["uidvalidity"] == 2 and state["last_uid"] == 1


def test_careerdb_failure_does_not_advance(env, monkeypatch):
    monkeypatch.setattr(m, "add_job", lambda j: False)
    state = {}
    s = m.poll(FakeImap(["linkedin_alert"]), CFG, state)
    assert "careerdb" in s["errors"] and state.get("last_uid", 0) == 0


def test_sanitize():
    assert m.clean("a\x00b‮c\n\td" + "x" * 500, 10) == "a b c dxxx"
    assert len(m.clean("y" * 500, 80)) == 80


def test_no_password_in_output(env, monkeypatch, capsys):
    monkeypatch.setenv("JOBMAIL_IMAP_USER", "u@gmail.com")
    monkeypatch.setenv("JOBMAIL_IMAP_APP_PASSWORD", "SECRETPW123456")
    def boom(*a, **k):
        raise m.imaplib.IMAP4.error("LOGIN failed SECRETPW123456")
    monkeypatch.setattr(m.imaplib, "IMAP4_SSL", boom)
    assert m.main() == 0
    out = capsys.readouterr()
    assert "SECRETPW" not in out.out + out.err and "login" in out.out.lower()


def test_env_file_reader(tmp_path):
    f = tmp_path / ".env"
    f.write_text("OTHER=zzz\nJOBMAIL_IMAP_USER=a@gmail.com\nJOBMAIL_IMAP_APP_PASSWORD='abcd efgh ijkl mnop'\n")
    assert m.read_env_file(f) == {"JOBMAIL_IMAP_USER": "a@gmail.com", "JOBMAIL_IMAP_APP_PASSWORD": "abcdefghijklmnop"}
