import json, os, sqlite3, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import token_report as tr

SCHEMA_S = "CREATE TABLE sessions(id TEXT, source TEXT, model TEXT, profile_name TEXT, started_at REAL, api_call_count INT, input_tokens INT, cache_read_tokens INT, cache_write_tokens INT, output_tokens INT)"
SCHEMA_M = "CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, _compressed_summary INT)"


def mkdb(path, now):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    c = sqlite3.connect(path)
    c.execute(SCHEMA_S); c.execute(SCHEMA_M)
    c.execute("INSERT INTO sessions VALUES('a','discord','m1','p',?,10,1000,9000,0,500)", (now - 3600,))
    c.execute("INSERT INTO sessions VALUES('old','discord','m1','p',?,99,1,1,0,1)", (now - 30 * 86400,))
    call = json.dumps([{"id": "c1", "function": {"name": "skill_view", "arguments": json.dumps({"name": "foo", "file_path": "x.md"})}}])
    c.execute("INSERT INTO messages(session_id,role,tool_calls) VALUES('a','assistant',?)", (call,))
    c.execute("INSERT INTO messages(session_id,role,content,tool_call_id,tool_name) VALUES('a','tool',?, 'c1','skill_view')", ("z" * 200,))
    c.execute("INSERT INTO messages(session_id,role,content,tool_call_id,tool_name) VALUES('a','tool','q','c2','terminal')")
    c.execute("INSERT INTO messages(session_id,role,content,_compressed_summary) VALUES('a','user','s',1)")
    c.commit(); c.close()


def test_collect_and_render(tmp_path):
    now = time.time()
    mkdb(str(tmp_path / "state.db"), now)
    mkdb(str(tmp_path / "profiles" / "career-exec" / "state.db"), now)
    d = tr.collect(str(tmp_path), 7, now)
    assert len(d["rows"]) == 1 or len(d["rows"]) == 2
    r = d["rows"][0]
    assert r["sessions"] >= 1 and r["input_total"] == 10000 * r["sessions"]
    assert r["cache_hit_pct"] == 90.0 and r["tokens_per_call"] == 1000
    assert d["skills"][0]["target"] == "foo/x.md" and d["skills"][0]["chars"] == 400
    assert {t["tool"] for t in d["tools"]} == {"skill_view", "terminal"}
    assert d["compressions"] == 2
    md = tr.markdown(d)
    assert len(md) <= 1900 and "skill_view" in md


def test_truncation_and_empty(tmp_path):
    assert "0 sessions" in tr.markdown(tr.collect(str(tmp_path), 7))
    d = dict(days=7, compressions=0, skills=[], tools=[], rows=[
        dict(profile=f"p{i}", source="discord", sessions=1, api_calls=1, input_total=1000 + i, tokens_per_call=1, cache_hit_pct=1.0, output=1, models={"m": 1}) for i in range(100)])
    assert len(tr.markdown(d)) <= 1900


def test_readonly(tmp_path):
    now = time.time()
    p = str(tmp_path / "state.db"); mkdb(p, now)
    before = open(p, "rb").read()
    tr.collect(str(tmp_path), 7, now)
    assert open(p, "rb").read() == before
