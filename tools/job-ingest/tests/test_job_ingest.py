import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(ROOT))
import job_ingest as ji  # noqa: E402

CAREERDB = ROOT.parent / "careerdb" / "careerdb.py"


def load(name):
    return json.loads((FIX / name).read_text())


@pytest.fixture(autouse=True)
def reset_flags():
    ji.INCLUDE_EARLY_2027 = False
    yield
    ji.INCLUDE_EARLY_2027 = False


# ---- helpers
def test_clean_strips_control_and_caps():
    assert ji.clean("a\x00b\x1b[31m\nc‮d", 50) == "a b [31m c d"
    assert len(ji.clean("x" * 999, 10)) == 10


def test_strip_html_double_escaped_and_scripts():
    out = ji.strip_html("&lt;p&gt;Hi&nbsp;&lt;b&gt;there&lt;/b&gt;&lt;/p&gt;<script>evil()</script>")
    assert out == "Hi there" and "evil" not in out


def test_iso_date_variants():
    assert ji.iso_date(1774873240) == "2026-03-30"
    assert ji.iso_date(1790000000000) == "2026-09-21"
    assert ji.iso_date("2026-11-20T10:00:00Z") == "2026-11-20"
    assert ji.iso_date("Nov 17, 2026") == "2026-11-17"
    assert ji.iso_date("garbage") is None


def test_safe_url_rejects_non_http():
    assert ji.safe_url("javascript:alert(1)") is None
    assert ji.safe_url("https://a.com/x y") == "https://a.com/x%20y"


@pytest.mark.parametrize("loc,ok", [
    ("Toronto, ON, Canada", True), ("Remote in Canada", True), ("Vancouver, Canada", True),
    ("Montreal, QC / Toronto, ON", True), ("Waterloo, IA", False), ("Vancouver, WA", False),
    ("San Francisco, CA", False), ("Remote in USA", False), ("London, United Kingdom", False)])
def test_is_canadian_location(loc, ok):
    assert ji.is_canadian_location(loc) is ok


@pytest.mark.parametrize("title,ok", [
    ("Software Engineer Intern (Summer 2027)", True), ("Machine Learning Co-op", True),
    ("Data Science Internship", True), ("Senior Software Engineer", False),
    ("Hardware Engineering Intern", False), ("Marketing Intern", False), ("Sales Intern - Software", False),
    ("Staff Software Engineer - Database Engine Internals", False), ("PhD Research Intern, AI", False),
    ("Product Design Intern", False), ("Electrical Engineering Co-op", False)])
def test_title_in_scope(title, ok):
    assert ji.title_in_scope(title) is ok


def test_terms_filter():
    assert ji.terms_ok(["N/A"])[0] and ji.terms_ok([])[0]
    assert ji.terms_ok(["Summer 2026", "Fall 2027", "Summer 2027"]) == (True, "Summer 2027, Fall 2027")
    assert not ji.terms_ok(["Summer 2026"])[0]
    assert not ji.terms_ok(["Summer 2028"])[0]
    assert not ji.terms_ok(["Winter 2027"])[0]
    ji.INCLUDE_EARLY_2027 = True
    assert ji.terms_ok(["Winter 2027"])[0]


# ---- simplify
def test_parse_simplify_fixture():
    out = ji.parse_simplify(load("simplify.json"))
    assert out, "expected some Canadian software/AI rows"
    for c in out:
        assert c["source"] == "simplify" and c["url"].startswith("http")
        assert ji._simplify_ca_location(c["location"]) or "Canada" in c["location"] or ", " in c["location"]
    titles = " | ".join(c["title"] for c in out)
    assert "Analog" not in titles          # hardware category + 2026 term
    assert "Palo Alto" not in " ".join(c.get("location", "") for c in out)
    assert not any("Waterloo, IA" in c.get("location", "") for c in out)   # US trap
    assert not any(c["title"] == "CAE GenAI Engineer" for c in out)        # inactive
    assert not any("Co-op - 4" in c["title"] for c in out)                 # Winter-2027-only dropped
    seasons = {c.get("season") for c in out}
    assert "Summer 2027" in seasons and None in seasons                     # N/A rows keep no season


def test_parse_simplify_rejects_non_list():
    with pytest.raises(ji.FetchError):
        ji.parse_simplify({"oops": 1})


# ---- canada-list
def test_parse_canada_list_fixture():
    out = ji.parse_canada_list((FIX / "canada-list.md").read_text())
    by = {(c["company"], c["title"]): c for c in out}
    assert ("Birdseye Security Solutions", "AI Systems Intern") in by            # arrow row inherits company
    assert by[("Angel Host", "AI Product Engineer Intern Co-op")]["url"] == "https://angelhost.bamboohr.com/careers/123/"
    assert not any("shields.io" in c["url"] for c in out)                        # badge image is not the apply link
    assert not any(c["company"] == "Zurich Insurance" for c in out)              # Closed
    assert not any("Quantitative Analyst" in c["title"] for c in out)            # excluded discipline
    assert not any("Winter 2027" in c["title"] for c in out)                     # early term dropped
    shop = by[("Shopify", "Software Engineer Intern (Summer 2027)")]
    assert shop["season"] == "Summer 2027" and shop["posted_at"] == "2026-11-16"


def test_parse_canada_list_html_table():
    html_tbl = ('<table><tr><th>Company</th><th>Role</th><th>Location</th><th>Apply</th><th>Date</th></tr>'
                '<tr><td>Acme</td><td>Software Developer Intern</td><td>Toronto, ON</td>'
                '<td><a href="https://acme.example/jobs/1">Apply</a></td><td>Nov 1, 2026</td></tr></table>')
    out = ji.parse_canada_list(html_tbl)
    assert len(out) == 1 and out[0]["company"] == "Acme" and out[0]["posted_at"] == "2026-11-01"


# ---- ATS adapters
def fake_fetch(monkeypatch, mapping):
    def _fetch(url, data=None):
        for key, val in mapping.items():
            if key in url:
                return val
        raise ji.FetchError("no fixture for " + url)
    monkeypatch.setattr(ji, "fetch_json", _fetch)
    monkeypatch.setattr(ji.time, "sleep", lambda *_: None)


def test_greenhouse(monkeypatch):
    fake_fetch(monkeypatch, {"greenhouse": load("greenhouse.json")})
    out, seen = ji.ats_greenhouse({"name": "Databricks", "slug": "databricks"})
    assert seen == 4 and len(out) == 1
    c = out[0]
    assert c["title"] == "Software Engineering Intern (2027)" and c["source"] == "greenhouse"
    assert c["ats_job_id"].isdigit() and "Vancouver" in c["location"]
    assert "<" not in c.get("requirements", "") and len(c.get("requirements", "")) <= 1500


def test_ashby(monkeypatch):
    fake_fetch(monkeypatch, {"ashbyhq": load("ashby.json")})
    out, seen = ji.ats_ashby({"name": "Cohere", "slug": "cohere"})
    assert [c["title"] for c in out] == ["Software Engineer Intern (Summer 2027)"]   # Winter 2027 ones dropped
    assert out[0]["ats_job_id"] == "edited-sample" and "Canada" in out[0]["location"]


def test_lever(monkeypatch):
    fake_fetch(monkeypatch, {"lever.co": load("lever.json")})
    out, seen = ji.ats_lever({"name": "Spotify", "slug": "spotify"})
    assert seen == 3 and [c["title"] for c in out] == ["Backend Engineer Intern (Summer 2027)"]
    assert out[0]["remote"] == "hybrid" and out[0]["posted_at"] == "2026-09-21"


def test_workday_list_and_detail(monkeypatch):
    posts = load("workday_list.json")

    def _fetch(url, data=None):
        if url.endswith("/jobs"):
            return posts if data["offset"] == 0 else {"total": 0, "jobPostings": []}
        assert "Data-Engineer-Intern_R_9002" in url
        return load("workday_detail.json")
    monkeypatch.setattr(ji, "fetch_json", _fetch)
    monkeypatch.setattr(ji.time, "sleep", lambda *_: None)
    out, seen = ji.ats_workday({"name": "TD", "tenant": "td", "wd": "wd3", "site": "TD_Bank_Careers"})
    by = {c["title"]: c for c in out}
    assert set(by) == {"2027 Summer Internship - Software Developer", "Data Engineer Intern"}
    sw = by["2027 Summer Internship - Software Developer"]
    assert sw["url"] == "https://td.wd3.myworkdayjobs.com/en-US/TD_Bank_Careers/job/Toronto-Ontario/Software-Developer-Intern_R_9001"
    assert sw["ats_job_id"] == "td:R_9001"
    de = by["Data Engineer Intern"]
    assert "Calgary" in de["location"] and "alert" not in de["requirements"] and "pipelines" in de["requirements"]


# ---- end-to-end with a real careerdb in a temp dir
def run_cli(tmp_path, *argv):
    env = {"PATH": "/usr/bin:/bin", "CAREERDB_BIN": f"{sys.executable} {CAREERDB}"}
    return subprocess.run([sys.executable, str(ROOT / "job_ingest.py"), "--db", str(tmp_path / "db"),
                           "--state-dir", str(tmp_path / "state"), *argv],
                          capture_output=True, text=True, env=env, timeout=120)


def careerdb_json(tmp_path, *argv):
    r = subprocess.run([sys.executable, str(CAREERDB), *argv, "--json", "--dir", str(tmp_path / "db")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_end_to_end_fixture_files(tmp_path):
    args = ["--source", "simplify", "--source", "canada-list",
            "--simplify-file", str(FIX / "simplify.json"), "--canada-file", str(FIX / "canada-list.md")]
    r = run_cli(tmp_path, "--dry-run", *args)
    assert r.returncode == 0 and r.stdout == "" and "would_add=" in r.stderr
    assert not (tmp_path / "db").exists() and not (tmp_path / "state").exists()   # dry-run writes nothing

    r = run_cli(tmp_path, *args)
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
    jobs = careerdb_json(tmp_path, "job", "list", "--limit", "500")
    assert len(jobs) > 5
    assert {j["status"] for j in jobs} == {"new"} and all(j["fit_score"] is None for j in jobs)
    job = careerdb_json(tmp_path, "job", "show", str(jobs[0]["id"]))
    assert job.get("source") in ("simplify", "canada-list")
    assert (tmp_path / "state" / "state.json").exists()

    r2 = run_cli(tmp_path, *args)       # second run: everything is a duplicate
    assert r2.returncode == 0 and "new=0" in r2.stderr
    assert len(careerdb_json(tmp_path, "job", "list", "--limit", "500")) == len(jobs)


def test_ats_company_metadata_written(tmp_path, monkeypatch):
    fake_fetch(monkeypatch, {"greenhouse": load("greenhouse.json")})
    monkeypatch.setenv("CAREERDB_BIN", f"{sys.executable} {CAREERDB}")
    wl = tmp_path / "wl.json"
    wl.write_text(json.dumps({"companies": [{"name": "Databricks", "ats": "greenhouse", "slug": "databricks",
                                             "careers_url": "https://job-boards.greenhouse.io/databricks"}]}))
    rc = ji.main(["--source", "greenhouse", "--db", str(tmp_path / "db"), "--state-dir", str(tmp_path / "st"),
                  "--watchlist", str(wl)])
    assert rc == 0
    cos = careerdb_json(tmp_path, "company", "list")
    co = [c for c in cos if c["name"] == "Databricks"][0]
    assert co["ats_type"] == "greenhouse" and co["ats_slug"] == "databricks"
    jobs = careerdb_json(tmp_path, "job", "list")
    assert len(jobs) == 1


def test_source_failure_reports_on_stdout(tmp_path, capsys):
    rc = ji.main(["--source", "simplify", "--simplify-file", str(tmp_path / "missing.json"), "--dry-run"])
    assert rc == 1
    assert "needs attention" in capsys.readouterr().out


# ---- bot challenges (Cloudflare `cf-mitigated: challenge` from a datacenter IP) are "blocked", not failures
def test_http_raises_bot_challenge(monkeypatch):
    monkeypatch.setenv("JOB_INGEST_FETCHER", "curl")
    monkeypatch.setattr(ji, "_curl", lambda *a: (429, {"cf-mitigated": "challenge"}, b"<html>"))
    with pytest.raises(ji.BotChallenge):
        ji.http("https://x.wd5.myworkdayjobs.com/wday/cxs/x/y/jobs")
    monkeypatch.setattr(ji, "_curl", lambda *a: (429, {}, b""))
    with pytest.raises(ji.FetchError):     # a plain 429 is still a real failure
        ji.http("https://x.wd5.myworkdayjobs.com/wday/cxs/x/y/jobs")


def test_gather_counts_challenges_as_blocked_not_failed(tmp_path, monkeypatch):
    watch = [{"name": n, "ats": "workday", "tenant": n.lower(), "wd": "wd1", "site": "S"} for n in ("A", "B", "C")]

    def _adapter(entry):
        if entry["name"] == "C":
            return [], 4
        raise ji.BotChallenge("challenge")
    monkeypatch.setitem(ji.ADAPTERS, "workday", _adapter)
    monkeypatch.setattr(ji.time, "sleep", lambda *_: None)

    class Args:
        company, delay = None, 0
    _, stats, problems = ji.gather("workday", Args(), ji.State(tmp_path), watch)
    assert stats == {"companies": 3, "failed": 0, "jobs_seen": 4, "blocked": 2} and problems == []


# ---- export / import (Workday fetched on the Mac, validated + written on the server)
def _wd_watch(tmp_path):
    wl = tmp_path / "wl.json"
    wl.write_text(json.dumps({"companies": [{"name": "TD", "ats": "workday", "tenant": "td", "wd": "wd3",
                                             "site": "TD_Bank_Careers", "careers_url": "https://td.wd3.myworkdayjobs.com/TD_Bank_Careers"}]}))
    return wl


def _good(**over):
    c = {"company": "TD", "title": "Software Intern", "url": "https://td.wd3.myworkdayjobs.com/en-US/S/job/x_R_1",
         "location": "Toronto, ON, Canada", "source": "workday", "ats_job_id": "td:R_1", "posted_at": "2026-11-01",
         "company_meta": {"ats_type": "workday", "ats_slug": "td.wd3/S"}}
    c.update(over)
    return c


def _doc(cands, **over):
    d = {"format": ji.EXPORT_FORMAT, "generated_at": "2026-12-06T00:00:00+00:00",
         "sources": {"workday": {"companies": 1, "failed": 0, "jobs_seen": 5}}, "problems": [], "candidates": cands}
    d.update(over)
    return d


def _import(tmp_path, doc, *extra, raw=None):
    f = tmp_path / "in.json"
    f.write_text(raw if raw is not None else json.dumps(doc))
    return run_cli(tmp_path, "--import-candidates", str(f), *extra)


def test_export_shape_and_no_writes(tmp_path, monkeypatch, capsys):
    posts = load("workday_list.json")
    monkeypatch.setattr(ji, "fetch_json", lambda url, data=None: (
        posts if data and data["offset"] == 0 else {"total": 0, "jobPostings": []} if data else load("workday_detail.json")))
    monkeypatch.setattr(ji.time, "sleep", lambda *_: None)
    monkeypatch.setattr(ji, "find_careerdb", lambda: pytest.fail("export must not touch careerdb"))
    rc = ji.main(["--source", "workday", "--export-candidates", "-", "--watchlist", str(_wd_watch(tmp_path)),
                  "--state-dir", str(tmp_path / "st")])
    cap = capsys.readouterr()
    assert rc == 0
    doc = json.loads(cap.out)
    assert doc["format"] == "job-ingest-candidates/v1" and doc["generated_at"].endswith("+00:00")
    assert doc["sources"]["workday"]["companies"] == 1 and doc["problems"] == []
    assert len(doc["candidates"]) == 2
    assert all(c["company_meta"]["ats_type"] == "workday" and c["source"] == "workday" for c in doc["candidates"])
    assert not (tmp_path / "st").exists() and not (tmp_path / "db").exists()


def test_export_to_file_and_all_sources_failed(tmp_path):
    out = tmp_path / "out.json"
    rc = ji.main(["--source", "simplify", "--simplify-file", str(tmp_path / "missing.json"),
                  "--export-candidates", str(out)])
    assert rc == 1 and json.loads(out.read_text())["problems"]
    assert (out.stat().st_mode & 0o777) == 0o600


def test_import_round_trip_and_dedup(tmp_path):
    doc = _doc([_good(), _good(), _good(title="Data Intern", url="https://td.wd3.myworkdayjobs.com/en-US/S/job/y_R_2")])
    r = _import(tmp_path, doc)
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
    assert "workday(import):" in r.stderr and "new=2" in r.stderr
    assert len(careerdb_json(tmp_path, "job", "list")) == 2
    co = next(c for c in careerdb_json(tmp_path, "company", "list") if c["name"] == "TD")
    assert co["ats_type"] == "workday" and co["ats_slug"] == "td.wd3/S"
    assert "workday(import)" in json.loads((tmp_path / "state" / "state.json").read_text())["runs"]
    r2 = _import(tmp_path, doc)
    assert r2.returncode == 0 and "new=0" in r2.stderr and "dup=2" in r2.stderr


def test_import_from_stdin(tmp_path):
    env = {"PATH": "/usr/bin:/bin", "CAREERDB_BIN": f"{sys.executable} {CAREERDB}"}
    r = subprocess.run([sys.executable, str(ROOT / "job_ingest.py"), "--db", str(tmp_path / "db"),
                        "--state-dir", str(tmp_path / "state"), "--import-candidates", "-"],
                       input=json.dumps(_doc([_good()])), capture_output=True, text=True, env=env, timeout=120, check=False)
    assert r.returncode == 0 and r.stdout == "" and "new=1" in r.stderr
    assert len(careerdb_json(tmp_path, "job", "list")) == 1


@pytest.mark.parametrize("doc,raw,msg", [
    (_doc([_good()], format="job-ingest-candidates/v2"), None, "unsupported format"),
    (_doc([_good()], sources={"simplify": {}}), None, "source not allowed"),
    (_doc([_good()] * 1001), None, "more than"),
    (None, "x" * (2 * 1024 * 1024 + 10), "larger than"),
    (None, "not json{", "not valid"),
    (None, "[1,2]", "unsupported format"),
])
def test_import_rejects(tmp_path, doc, raw, msg):
    r = _import(tmp_path, doc, raw=raw)
    assert r.returncode == 1 and "needs attention" in r.stdout and msg in r.stdout
    assert not (tmp_path / "db").exists()


def test_import_sanitizes_malicious_candidates(tmp_path):
    evil = [
        _good(url="javascript:alert(1)", title="js url"),
        _good(title="T" * 10000, url="https://a.example/long", evil_field="x", id=5, status="offer",
              location="L\x00oc\x1b[31m" + "y" * 5000, remote="rm -rf", posted_at="garbage",
              company_meta={"ats_type": "nope", "ats_slug": "s" * 9999, "careers_url": "javascript:x",
                            "name": "pwn", "--status=offer": "x", "notes": "x"}),
        _good(source="simplify", url="https://a.example/other-src", title="wrong source"),
        _good(company_meta="oops", url="https://a.example/meta-str", title="meta str"),
        "not a dict", None, {"title": 5},
        _good(title="x", url="https://a.example/ok", company=["list"]),
    ]
    r = _import(tmp_path, _doc(evil))
    assert r.returncode == 0 and r.stdout == "", r.stdout + r.stderr
    jobs = careerdb_json(tmp_path, "job", "list", "--limit", "50")
    assert sorted(j["url"] for j in jobs) == ["https://a.example/long", "https://a.example/meta-str"]
    long_job = careerdb_json(tmp_path, "job", "show", str(next(j for j in jobs if j["url"].endswith("long"))["id"]))
    assert len(long_job["title"]) == 200 and len(long_job["location"]) <= 200 and long_job["status"] == "new"
    assert "\x00" not in long_job["location"]
    assert not any(c["name"] == "pwn" for c in careerdb_json(tmp_path, "company", "list"))


def test_sanitize_meta_whitelist():
    assert ji.sanitize_meta({"ats_type": "lever", "ats_slug": "a", "careers_url": "https://x.io/c", "other": 1}) == \
        {"ats_type": "lever", "ats_slug": "a", "careers_url": "https://x.io/c"}
    assert ji.sanitize_meta({"ats_type": "simplify", "careers_url": "ftp://x"}) is None
    assert ji.sanitize_meta(["x"]) is None
    assert len(ji.sanitize_meta({"ats_slug": "s" * 999})["ats_slug"]) == 200


def test_import_flags_mostly_failed_source(tmp_path):
    doc = _doc([], sources={"workday": {"companies": 4, "failed": 3, "jobs_seen": 0}},
               problems=["workday/TD: boom", "workday/RBC: boom"])
    r = _import(tmp_path, doc)
    assert r.returncode == 1 and "3/4" in r.stdout
