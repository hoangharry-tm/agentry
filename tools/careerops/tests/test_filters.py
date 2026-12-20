"""Filter engine (wave 8, W2): every operator, glob escaping, inline syntax, hostile input, legacy URLs, saved views."""
from __future__ import annotations

import sqlite3
from urllib.parse import parse_qsl

import pytest

from careerops import filters as F
from careerops.filters import Field, Spec, canonical_query, chips, describe, parse, to_sql

from .conftest import make_settings

TODAY = "2026-06-15"


# ----------------------------------------------------------------------------- a tiny world to run the SQL against

@pytest.fixture
def world():
    db = sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE u (id INTEGER PRIMARY KEY, kind TEXT);
      INSERT INTO u VALUES (1,'target'),(2,'skip');
      CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT, stage TEXT, tags TEXT, score INTEGER, due TEXT, seen TEXT,
                      email TEXT, season TEXT, u_id INTEGER);
    """)
    rows = [
        (1, "Alpha Corp", "new", "ml,python", 90, "2026-06-10", "2026-06-14T10:00:00Z", "a@x.io", "S27", 1),
        (2, "Beta_100%", "replied", "ml", 70, "2026-06-20", "2026-05-01T09:00:00Z", None, "S27", 1),
        (3, "gamma\\path", "contacted", "", None, None, None, "", "F27", 2),
        (4, "Delta", None, "Infra, python", 50, "2026-06-15", "2026-06-15T00:00:00Z", "d@x.io", None, None),
        (5, "O'Brien; DROP TABLE t;--", "new", "ML,x", 10, "2026-07-30", "2026-06-01T00:00:00Z", None, "S27", 2),
    ]
    db.executemany("INSERT INTO t VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    return db


STAGES = [("new", "New"), ("replied", "Replied"), ("contacted", "Contacted")]
SPEC = Spec("t", "/t", (
    Field("stage", "Stage", "t.stage", "enum", STAGES, strict=True),
    Field("season", "Season", "t.season", "enum"),
    Field("u", "Company", "t.u_id", "enum", (("1", "Alpha Co"), ("2", "Beta Co")), coerce="int"),
    Field("tags", "Tags", "t.tags", "tags", aliases=("tag",)),
    Field("name", "Name", "t.name", "text", aliases=("n",)),
    Field("score", "Score", "t.score", "number"),
    Field("due", "Due", "t.due", "date", date_only=True, future=True),
    Field("seen", "Seen", "t.seen", "date", aliases=("touched",)),
    Field("has_email", "Has email", "(t.email IS NOT NULL AND t.email!='')", "bool"),
    Field("u.kind", "Company kind", "u.kind", "relation", inner="enum", options=(("target", "Target"), ("skip", "Skip"))),
), text=("t.name",), from_sql="t LEFT JOIN u ON u.id=t.u_id")


def ids(world, params, spec=SPEC, today=TODAY) -> list[int]:
    where, p = to_sql(parse(params, spec), spec, today=today)
    return [r[0] for r in world.execute(f"SELECT t.id FROM t LEFT JOIN u ON u.id=t.u_id WHERE {where} ORDER BY t.id", p)]


# ----------------------------------------------------------------------------- every operator

def test_enum_ops(world):
    assert ids(world, {"stage": "new"}) == [1, 5]
    assert ids(world, {"stage": ["new", "replied"]}) == [1, 2, 5]
    assert ids(world, {"stage": "new,replied"}) == [1, 2, 5]                       # comma lists too
    assert ids(world, {"stage": "new", "stage.op": "none"}) == [2, 3, 4]            # none includes NULL
    assert ids(world, {"stage.op": "empty"}) == [4]
    assert ids(world, {"stage.op": "not_empty"}) == [1, 2, 3, 5]
    assert ids(world, {"season": "F27"}) == [3]                                    # non-strict enum, any value
    assert ids(world, {"season": "S*"}) == [1, 2, 5]                               # glob on a plain enum -> LIKE
    assert ids(world, {"u": "1"}) == [1, 2] and ids(world, {"u": "Beta Co"}) == [3, 5]   # id or label
    assert ids(world, {"u": "al*"}) == [1, 2]                                       # glob over option labels
    assert ids(world, {"u": "zzz*"}) == []                                          # matches nothing -> no rows, not all rows


def test_enum_strict_drops_unknown_values(world):
    assert parse({"stage": "bogus"}, SPEC).conds == ()
    assert ids(world, {"stage": ["bogus", "replied"]}) == [2]
    assert ids(world, {"stage": "NEW"}) == [1, 5]                                   # case-insensitive label


def test_tags_ops(world):
    assert ids(world, {"tags": "ml"}) == [1, 2, 5]                                  # case-insensitive, whole tag
    assert ids(world, {"tags": "ml,infra"}) == [1, 2, 4, 5]                         # any
    assert ids(world, {"tags": "ml,python", "tags.op": "all"}) == [1]
    assert ids(world, {"tags": "ml", "tags.op": "none"}) == [3, 4]
    assert ids(world, {"tags.op": "empty"}) == [3]
    assert ids(world, {"tags.op": "not_empty"}) == [1, 2, 4, 5]
    assert ids(world, {"tag": "infra"}) == [4]                                      # alias + "a, b" stored with a space
    assert ids(world, {"tags": "pyth*"}) == [1, 4]                                  # glob inside a tag
    assert ids(world, {"tags": "m"}) == []                                          # never a substring of a tag


def test_text_ops(world):
    assert ids(world, {"name": "alpha"}) == [1]                                     # contains (default), case-insensitive
    assert ids(world, {"name": "corp", "name.op": "not_contains"}) == [2, 3, 4, 5]
    assert ids(world, {"name": "delta", "name.op": "is"}) == [4]
    assert ids(world, {"name": "Del", "name.op": "is"}) == []
    assert ids(world, {"name": "Beta", "name.op": "starts"}) == [2]
    assert ids(world, {"name": "ta_", "name.op": "starts"}) == []
    assert ids(world, {"name": "Alpha*", "name.op": "matches"}) == [1]
    assert ids(world, {"name": "?elta"}) == [4]                                     # wildcard with no op -> matches (anchored)
    assert ids(world, {"name": "elta"}) == [4]                                      # no wildcard -> contains
    assert ids(world, {"name": "elt*"}) == []                                       # matches is anchored to the whole value
    assert ids(world, {"name": "x", "name.op": "empty"}) == []
    assert ids(world, {"name.op": "not_empty"}) == [1, 2, 3, 4, 5]
    assert parse({"name": "a*"}, SPEC).conds[0].op == "matches"
    assert parse({"name": "a*", "name.op": "contains"}, SPEC).conds[0].op == "contains"   # an explicit op wins
    assert ids(world, {"n": ["alpha", "delta"]}) == [1, 4]                          # alias, OR across values


def test_like_escaping_percent_underscore_backslash(world):
    assert ids(world, {"name": "100%"}) == [2]                                      # % is literal
    assert ids(world, {"name": "%"}) == [2]
    assert ids(world, {"name": "_"}) == [2]                                         # _ is literal, not "any char"
    assert ids(world, {"name": "\\"}) == [3]                                        # backslash is literal
    assert ids(world, {"name": "z\\"}) == []
    assert ids(world, {"name": "Beta_100*", "name.op": "matches"}) == [2]
    assert ids(world, {"name": "Beta?100%", "name.op": "matches"}) == [2]           # ? = one char, % stays literal
    assert F.glob_to_like("a*b?c%d_e\\f") == "a%b_c\\%d\\_e\\\\f"
    assert F.glob_to_like("a***b") == "a%b"                                         # runs collapse


def test_date_ops(world):
    assert ids(world, {"due": "2026-06-15", "due.op": "on"}) == [4]
    assert ids(world, {"due": "2026-06-15", "due.op": "before"}) == [1]
    assert ids(world, {"due": "2026-06-15", "due.op": "after"}) == [2, 5]
    assert ids(world, {"due": "2026-06-10", "due.op": "between", "due.to": "2026-06-20"}) == [1, 2, 4]
    assert ids(world, {"due": "2026-06-20", "due.op": "between", "due.to": "2026-06-10"}) == [1, 2, 4]   # order-insensitive
    assert ids(world, {"due": "3", "due.op": "next"}) == [4]
    assert ids(world, {"due": "7", "due.op": "next"}) == [2, 4]
    assert ids(world, {"due": "10", "due.op": "last"}) == [1, 4]
    assert ids(world, {"due.op": "overdue"}) == [1]
    assert ids(world, {"due.op": "empty"}) == [3]
    assert ids(world, {"due.op": "not_empty"}) == [1, 2, 4, 5]
    assert ids(world, {"due": "tomorrow", "due.op": "before"}) == [1, 4]            # relative tokens resolve at query time
    assert ids(world, {"due": "+5d", "due.op": "on"}) == [2]
    # timestamps compare by their day
    assert ids(world, {"seen": "2026-06-14", "seen.op": "on"}) == [1]
    assert ids(world, {"touched": "30", "touched.op": "last"}) == [1, 4, 5]
    assert ids(world, {"seen.op": "empty"}) == [3]
    assert parse({"due": "not-a-date", "due.op": "on"}, SPEC).conds == ()          # garbage dates are dropped
    assert parse({"due": "2026-13-45"}, SPEC).conds == ()
    assert parse({"due": "2026-06-10", "due.op": "between"}, SPEC).conds[0].op == "on"   # no end -> single bound


def test_number_ops(world):
    assert ids(world, {"score": "70"}) == [2]
    assert ids(world, {"score": "70", "score.op": "gte"}) == [1, 2]
    assert ids(world, {"score": "50", "score.op": "lte"}) == [4, 5]
    assert ids(world, {"score": "50", "score.op": "between", "score.to": "70"}) == [2, 4]
    assert ids(world, {"score.op": "empty"}) == [3]
    assert ids(world, {"score.op": "not_empty"}) == [1, 2, 4, 5]
    assert parse({"score": "abc"}, SPEC).conds == () and parse({"score": "1e9999"}, SPEC).conds == ()
    assert parse({"score": "99999999999999999999"}, SPEC).conds == ()


def test_bool_and_relation(world):
    assert ids(world, {"has_email": "1"}) == [1, 4]
    assert ids(world, {"has_email": "0"}) == [2, 3, 5]
    assert ids(world, {"has_email": "yes"}) == [1, 4]
    assert ids(world, {"u.kind": "target"}) == [1, 2]
    assert ids(world, {"u.kind": "target", "u.kind.op": "none"}) == [3, 4, 5]       # relation uses the inner kind's ops


def test_free_text_and_combination(world):
    assert ids(world, {"q": "alpha"}) == [1]
    assert ids(world, {"q": "beta 100"}) == [2]                                     # every word must match
    assert ids(world, {"q": "stage:new ml*"}) == []                                 # stage AND name matches ml*
    assert ids(world, {"q": "stage:new", "tags": "python"}) == [1]                  # inline + URL AND together
    assert ids(world, {}) == [1, 2, 3, 4, 5]


# ----------------------------------------------------------------------------- inline syntax

def conds(q, spec=SPEC):
    st = parse({"q": q}, spec)
    return {c.field.key: (c.op, c.values) for c in st.conds}, st.text


def test_inline_enum_tags_text():
    assert conds("stage:replied,new") == ({"stage": ("any", ("replied", "new"))}, "")
    assert conds("-stage:new") == ({"stage": ("none", ("new",))}, "")
    assert conds("stage:replied stage:new")[0]["stage"] == ("any", ("replied", "new"))     # same field merges
    assert conds("tag:ml,infra -tag:x")[0]["tags"] == ("none", ("x",))
    assert conds('name:"two words"') == ({"name": ("contains", ("two words",))}, "")
    assert conds("name:Al*")[0]["name"] == ("matches", ("Al*",))
    assert conds("-name:corp")[0]["name"] == ("not_contains", ("corp",))
    assert conds("stage:empty")[0]["stage"] == ("empty", ())
    assert conds("-stage:empty")[0]["stage"] == ("not_empty", ())
    assert conds("has_email:yes")[0]["has_email"] == ("is", ("1",))
    assert conds("-has_email:yes")[0]["has_email"] == ("is", ("0",))
    assert conds("STAGE:New")[0]["stage"] == ("any", ("new",))                      # keys and labels are case-insensitive


def test_inline_numbers_and_dates():
    assert conds("score:>=70")[0]["score"] == ("gte", ("70",))
    assert conds("score:>70")[0]["score"] == ("gte", ("71",))
    assert conds("score:<=70")[0]["score"] == ("lte", ("70",))
    assert conds("score:<70")[0]["score"] == ("lte", ("69",))
    assert conds("score:50..70")[0]["score"] == ("between", ("50", "70"))
    assert conds("score:5")[0]["score"] == ("eq", ("5",))
    assert conds("due:overdue")[0]["due"] == ("overdue", ())
    assert conds("due:empty")[0]["due"] == ("empty", ())
    assert conds("due:<2026-12-01")[0]["due"] == ("before", ("2026-12-01",))
    assert conds("due:<=2026-12-01")[0]["due"] == ("before", ("2026-12-02",))
    assert conds("due:>2026-12-01")[0]["due"] == ("after", ("2026-12-01",))
    assert conds("due:>=2026-12-01")[0]["due"] == ("after", ("2026-11-30",))
    assert conds("due:2026-12-01")[0]["due"] == ("on", ("2026-12-01",))
    assert conds("due:2026-01-01..2026-02-01")[0]["due"] == ("between", ("2026-01-01", "2026-02-01"))
    assert conds("due:<7d")[0]["due"] == ("next", ("7",))                           # future field: within the next 7 days
    assert conds("due:>7d")[0]["due"] == ("after", ("+7d",))
    assert conds("touched:<30d")[0]["seen"] == ("last", ("30",))                    # alias; past field: touched within 30 days
    assert conds("touched:>30d")[0]["seen"] == ("before", ("-30d",))                # not touched for 30 days
    assert conds("due:today")[0]["due"] == ("on", ("today",))


def test_inline_text_fallbacks():
    assert conds("hello world") == ({}, "hello world")
    assert conds("nokey:value") == ({}, "nokey:value")                              # unknown key -> free text
    assert conds("stage:") == ({}, "")                                              # half-typed token is ignored
    assert conds('"exact phrase" stage:new') == ({"stage": ("any", ("new",))}, "exact phrase")
    assert conds("score:abc") == ({}, "score:abc")                                  # invalid value -> text, not an error
    assert conds("-score:5") == ({}, "-score:5")                                    # negation not defined for numbers
    assert conds("https://example.com") == ({}, "https://example.com")


def test_inline_overrides_url_param_for_same_field():
    st = parse({"stage": "new", "q": "stage:replied"}, SPEC)
    assert [(c.op, c.values) for c in st.conds] == [("any", ("replied",))]


def test_inline_company_names_resolve_via_options():
    spec = SPEC.bind(u=[(1, "Stripe"), (2, "Shopify"), (3, "Ramp")])
    st = parse({"q": "u:stripe"}, spec)
    assert st.conds[0].values == ("1",)
    st = parse({"q": "u:s*"}, spec)
    where, params = to_sql(st, spec)
    assert sorted(params) == [1, 2]


# ----------------------------------------------------------------------------- limits and hostile input

def test_limits():
    st = parse({"stage": [f"v{i}" for i in range(50)], "season": [f"s{i}" for i in range(50)]}, SPEC)
    assert len(st.cond("season").values) == F.MAX_VALUES
    long = "x" * 5000
    st = parse({"season": long, "name": long}, SPEC)
    assert len(st.cond("season").values[0]) == F.MAX_LEN and len(st.cond("name").values[0]) == F.MAX_LEN
    st = parse({"q": "w " * 5000}, SPEC)
    assert len(st.q) <= F.MAX_Q and len(st.text) <= F.MAX_Q
    where, params = to_sql(parse({"q": " ".join(f"w{i}" for i in range(500))}, SPEC), SPEC)
    assert len(params) <= 12                                                        # at most 12 free-text words


HOSTILE = ["'", "\"", "'; DROP TABLE t;--", "' OR '1'='1", "\\", "%", "_", "\x00", "a" * 400, "1 UNION SELECT 1", "*" * 300,
           "‮", "`; PRAGMA writable_schema=1;--", "{{7*7}}", "<script>alert(1)</script>"]


@pytest.mark.parametrize("bad", HOSTILE)
def test_hostile_values_are_only_ever_bound_parameters(world, bad):
    n = world.execute("SELECT COUNT(*) FROM t").fetchone()[0]
    for key in ("stage", "season", "u", "tags", "name", "score", "due", "seen", "has_email", "u.kind", "q"):
        for op in (None, *F.OPS["text"], *F.OPS["date"], *F.OPS["number"], "'; DROP TABLE t;--", "__proto__"):
            params = {key: bad, "q": f"{key}:{bad}"} if key != "q" else {"q": bad}
            if op:
                params[f"{key}.op"] = op
                params[f"{key}.to"] = bad
            where, p = to_sql(parse(params, SPEC), SPEC, today=TODAY)
            assert (len(bad) < 4 or bad not in where) and "DROP" not in where   # values never reach the SQL text
            world.execute(f"SELECT t.id FROM t LEFT JOIN u ON u.id=t.u_id WHERE {where}", p).fetchall()
    assert world.execute("SELECT COUNT(*) FROM t").fetchone()[0] == n   # the table is intact


def test_unknown_keys_and_ops_are_ignored(world):
    assert parse({"nonsense": "1", "1=1": "x", "stage.bogus": "new", "t.id": "1"}, SPEC).conds == ()
    assert parse({"stage": "new", "stage.op": "bogus"}, SPEC).conds[0].op == "any"        # bad op -> the default
    assert parse({"score": "5", "score.op": "contains"}, SPEC).conds[0].op == "eq"        # op from another kind -> default
    assert ids(world, {"stage": "new", "stage.op": "1; DROP TABLE t"}) == [1, 5]


def test_sql_comes_from_the_spec_not_the_state(world):
    forged = F.Field("stage", "Stage", "1=1) OR (1=1", "enum")
    st = F.FilterState((F.Cond(forged, "any", ("new",)),))
    where, _ = to_sql(st, SPEC)                       # the field is re-resolved by key in the spec being queried
    assert "1=1" not in where and "t.stage" in where


# ----------------------------------------------------------------------------- display, serialisation

def test_chips_wording_and_remove_links():
    st = parse({"stage": ["new", "replied"], "tags": "ml", "score": "70", "score.op": "gte", "view": "table", "page": "3",
                "q": "alpha name:corp"}, SPEC)
    cs = {c["key"]: c for c in chips(st, SPEC, "/t", {"stage": ["new", "replied"], "tags": "ml", "view": "table", "page": "3", "q": "alpha name:corp"})}
    assert (cs["stage"]["op_label"], cs["stage"]["values_label"]) == ("is any of", "New, Replied")
    assert cs["tags"]["op_label"] == "has" and cs["score"]["op_label"] == "at least"
    assert cs["name"]["inline"] and cs["name"]["src"] == "name:corp" and cs["q"]["words"] == ["alpha"]
    href = cs["stage"]["remove_href"]
    assert href.startswith("/t?") and "stage=" not in href and "page=" not in href and "view=table" in href
    assert "tags=ml" in href and "name=corp" in href                # inline tokens are normalised to explicit params
    assert dict(parse_qsl(cs["q"]["remove_href"].split("?")[1])).get("q") is None


def test_operator_wording_by_cardinality():
    def phrase(params):
        return chips(parse(params, SPEC), SPEC, "/t", params)[0]["op_label"]
    assert phrase({"stage": "new"}) == "is" and phrase({"stage": "new,replied"}) == "is any of"
    assert phrase({"stage": "new", "stage.op": "none"}) == "is not"
    assert phrase({"stage": "new,replied", "stage.op": "none"}) == "is none of"
    assert phrase({"tags": "ml,x", "tags.op": "all"}) == "has all of" and phrase({"tags": "ml,x"}) == "has any of"
    assert phrase({"tags": "ml", "tags.op": "none"}) == "doesn't have"
    assert phrase({"due": "7", "due.op": "next"}) == "in the next"
    assert phrase({"due.op": "overdue"}) == "is overdue"


def test_describe():
    assert describe(parse({"stage": "new", "score": "5", "score.op": "gte", "q": "zed"}, SPEC)) == \
        "stage is New · score at least 5 · matching “zed”"
    assert describe(parse({}, SPEC)) == ""


def test_canonical_roundtrip_is_stable():
    raw = {"stage": ["new", "replied"], "stage.op": "none", "due": "2026-01-01", "due.op": "between", "due.to": "2026-02-01",
           "score": "5", "score.op": "gte", "tags": "ml", "q": "hello name:corp", "view": "table", "evil": "x", "sort": "fit"}
    a = canonical_query(parse(raw, SPEC), SPEC, raw)
    b = canonical_query(parse(a, SPEC), SPEC, a)
    assert a == b
    assert "evil" not in a and "hello" in a and "name=corp" in a
    s1, s2 = parse(raw, SPEC), parse(a, SPEC)
    assert [(c.field.key, c.op, c.values) for c in s1.conds] == [(c.field.key, c.op, c.values) for c in s2.conds]
    spec = Spec("t", "/t", SPEC.fields, persist=("view", "sort"))
    assert canonical_query(parse(raw, spec), spec, raw).endswith("view=table&sort=fit")


def test_persist_params_are_whitelisted_by_shape():
    spec = Spec("t", "/t", SPEC.fields, persist=("view",))
    assert "view" not in canonical_query(parse({}, spec), spec, {"view": "'; DROP"})
    assert canonical_query(parse({}, spec), spec, {"view": "table"}) == "view=table"


async def test_facets_count_with_other_filters(app, world):
    spec = F.JOB_SPEC
    st = parse({"remote": "remote"}, spec)
    c = await F.facets(app.state.repo, spec, st, ["remote", "status"])
    assert sum(c["remote"].values()) == 25                      # a field never filters its own counts
    assert sum(c["status"].values()) == c["remote"]["remote"]   # ... but every other filter applies
    assert await F.facets(app.state.repo, spec, st, ["nope"]) == {"nope": {}}


# ----------------------------------------------------------------------------- the real pages

async def test_old_job_urls_still_work(client):
    all_rows = (await client.get("/jobs?view=table")).text
    r = await client.get("/jobs?view=table&min_fit=80&status=shortlisted")
    assert r.status_code == 200 and "Fit score at least 80" in r.text and "Status is shortlisted" in r.text
    assert r.text.count("data-row") < all_rows.count("data-row")
    r = await client.get("/jobs?view=table&deadline_before=2026-12-01&company=1&remote=remote&season=Summer+2027&source=greenhouse")
    assert r.status_code == 200
    assert "Deadline on or before 2026-12-01" in r.text and "Remote is remote" in r.text


async def test_repeated_and_inline_params_on_jobs(client):
    r = await client.get("/jobs?view=table&status=shortlisted&status=applied")
    assert "Status is any of" in r.text
    r = await client.get("/jobs?view=table&q=fit%3A%3E%3D85+-status%3Aapplied+stripe*")
    assert r.status_code == 200 and "Fit score at least 85" in r.text and "Status is not applied" in r.text
    assert 'data-chip-src="fit:&gt;=85"' in r.text
    assert "<co-multiselect" in r.text and 'name="status.op"' in r.text


@pytest.mark.parametrize("qs", [
    "status=%27%20OR%201%3D1--", "season=%27%3B%20DROP%20TABLE%20jobs%3B--", "q=%27%3B%20DROP%20TABLE%20jobs%3B--",
    "fit.op=%3B&fit=5", "company=%25", "company=abc", "title=%25&title.op=starts", "deadline=garbage&deadline.op=between",
    "q=" + "a%25" * 3000, "status=" + ",".join(["x"] * 500), "sort=%27%3B--&dir=%27", "page=-5", "view=table&" + "&".join(f"k{i}=v" for i in range(300)),
])
async def test_hostile_urls_never_500(client, qs):
    for path in ("/jobs?view=table&", "/jobs?", "/activity?"):
        r = await client.get(path + qs)
        assert r.status_code == 200, (path, qs)
    again = await client.get("/jobs?view=table")
    assert again.status_code == 200 and again.text.count("data-row") >= 20      # the data is still there


async def test_sql_fragment_values_match_nothing(client):
    r = await client.get("/jobs?view=table&season=x%27%20OR%20%271%27%3D%271")
    assert "No jobs match" in r.text
    r = await client.get("/jobs?view=table&title=%25")                          # a literal percent sign, not "everything"
    assert "No jobs match" in r.text


async def test_jobs_board_ignores_status_filter(client):
    r = await client.get("/jobs?status=applied")
    assert r.status_code == 200 and 'class="col' in r.text                      # the board is by status; the filter is table-only


async def test_activity_filters(client):
    all_ = await client.get("/activity")
    r = await client.get("/activity?source=kanban")
    assert r.status_code == 200 and 'class="src s-kanban"' in r.text and 'class="src s-careerdb"' not in r.text
    r = await client.get("/activity?source=careerdb&actor=career-scout&entity=job")
    assert 'class="src s-careerdb"' in r.text and 'class="src s-kanban"' not in r.text and "Actor is career-scout" in r.text
    assert r.text.count("<li data-row") < all_.text.count("<li data-row")
    r = await client.get("/activity?since=2999-01-01")
    assert "Nothing yet" in r.text and "Date on or after 2999-01-01" in r.text
    r = await client.get("/activity?q=actor%3Acareer-scout+-entity%3Ajob")
    assert r.status_code == 200 and "Entity is not job" in r.text


async def test_multiselect_markup_is_a_real_form_control(client):
    html = (await client.get("/jobs?view=table&company=1")).text
    assert 'class="pop ms-panel" popover' in html and 'type="checkbox" name="company" value="1" checked' in html
    assert 'popovertarget="ms-company"' in html and 'id="ms-company"' in html
    assert 'hx-trigger="submit, co-apply"' in html
    assert "style=" not in html
    assert 'data-counts=' in html


# ----------------------------------------------------------------------------- saved views

@pytest.fixture
def settings(env):
    return make_settings(env, state_dir=env / "state")


async def test_saved_view_roundtrip_and_canonicalisation(client, app):
    r = await client.post("/views", data={"page": "jobs", "name": "  Strong   ones ", "query":
                                           "q=fit%3A%3E%3D80+hello&evil=1&status=applied&sort=fit&view=table&page=4"})
    assert r.status_code == 200 and 'id="view-bar"' in r.text and "Saved view" in r.text
    [v] = app.state.state.views("jobs")
    assert v["name"] == "Strong ones"
    assert "evil" not in v["query"] and "page=" not in v["query"] and "fit=80" in v["query"] and "fit.op=gte" in v["query"]
    assert "q=hello" in v["query"] and "view=table" in v["query"] and "sort=fit" in v["query"]
    # the saved link opens the page with exactly those filters, and shows as the active view
    page = await client.get("/jobs?" + v["query"])
    assert "Delete view" in page.text and 'aria-current="page">Strong ones' in page.text
    assert 'data-saved-views=' in page.text
    # same name again replaces the query instead of duplicating
    await client.post("/views", data={"page": "jobs", "name": "strong ones", "query": "status=new"})
    assert len(app.state.state.views("jobs")) == 1 and app.state.state.views("jobs")[0]["query"] == "status=new"
    d = await client.post(f"/views/{v['id']}/delete", data={"query": ""})
    assert d.status_code == 200 and "Deleted view" in d.text and app.state.state.views("jobs") == []


async def test_saved_view_validation(client, app):
    for form in ({"page": "nope", "name": "x", "query": ""}, {"page": "jobs", "name": "   ", "query": ""}):
        r = await client.post("/views", data=form)
        assert r.status_code == 422 and r.headers.get("hx-reswap") == "none"
    long = "n" * 200
    await client.post("/views", data={"page": "jobs", "name": long, "query": "status=new"})
    assert len(app.state.state.views("jobs")[0]["name"]) == 40
    r = await client.post("/views/9999/delete", data={})
    assert r.status_code == 404


async def test_saved_view_limit_per_page(client, app):
    for i in range(50):
        assert app.state.state.add_view("jobs", f"v{i}", "status=new")
    r = await client.post("/views", data={"page": "jobs", "name": "one too many", "query": "status=new"})
    assert r.status_code == 422


async def test_views_require_csrf(client):
    r = await client.post("/views", data={"page": "jobs", "name": "x", "query": ""}, csrf=False)
    assert r.status_code == 403
    r = await client.post("/views/1/delete", data={}, csrf=False)
    assert r.status_code == 403


async def test_pages_work_when_state_dir_is_unusable(env, tmp_path):
    from httpx import ASGITransport, AsyncClient

    from careerops.app import create_app
    blocker = tmp_path / "file"
    blocker.write_text("x")
    s = make_settings(env, state_dir=blocker / "sub")        # cannot be created
    application = create_app(s)
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="https://testserver") as http:
            r = await http.get("/jobs?view=table&status=new", headers={"Tailscale-User-Login": "operator@example.com"})
            assert r.status_code == 200 and "Save view" in r.text
        assert application.state.state.ok is False and application.state.state.views("jobs") == []
