"""The set-based (primary-key probe) domain match in queries.py equals the original correlated `IN (SELECT ... FROM companies)` form."""
from __future__ import annotations

import sqlite3

from careerops import queries as q

OLD_SAME_DOMAIN = "c.company_id IN (SELECT id FROM companies WHERE lower(TRIM(domain)) = lower(TRIM(co.domain)))"
OLD_DOMAIN_MATCH = f"({OLD_SAME_DOMAIN} OR (instr(c.email, '@') > 0 AND lower(substr(c.email, instr(c.email, '@') + 1)) = lower(TRIM(co.domain))))"
OLD_AT = f"(c.company_id = co.id OR (NULLIF(TRIM(co.domain), '') IS NOT NULL AND ({OLD_DOMAIN_MATCH})))"


def _db() -> sqlite3.Connection:
    con = sqlite3.connect(":memory:")
    con.executescript("""
        CREATE TABLE companies(id INTEGER PRIMARY KEY, name TEXT, domain TEXT);
        CREATE TABLE contacts(id INTEGER PRIMARY KEY, company_id INTEGER, email TEXT, warmth TEXT, last_touch_at TEXT);
    """)
    doms = [None, "", "  ", "a.example.com", "A.Example.com ", "b.example.com", "c.example.com", None, "b.example.com", "Ünï.example.com"]
    con.executemany("INSERT INTO companies(name,domain) VALUES (?,?)", [(f"co{i}", d) for i, d in enumerate(doms)])
    emails = [None, "", "x@a.example.com", "x@A.EXAMPLE.com", "x@b.example.com", "noat", "y@c.example.com", "z@other.com", "w@ÜNÏ.example.com"]
    n = 0
    for cid in [None, *range(1, len(doms) + 1)]:
        for e in emails:
            n += 1
            con.execute("INSERT INTO contacts(company_id,email,warmth,last_touch_at) VALUES (?,?,?,?)",
                        (cid, e, ("hot", "warm", "cold")[n % 3], None if n % 4 == 0 else f"2026-01-{n % 28 + 1:02d}"))
    return con


def _agg(con, direct_dom_sql: str) -> list[tuple]:
    return con.execute(
        f"SELECT co.id, (SELECT COUNT(*) FROM contacts c WHERE {direct_dom_sql}), "
        f"(SELECT COUNT(*) FROM contacts c WHERE {direct_dom_sql} AND c.warmth IN ('warm','hot')), "
        f"(SELECT MAX(c.last_touch_at) FROM contacts c WHERE {direct_dom_sql}) FROM companies co ORDER BY co.id").fetchall()


def test_at_company_rule_matches_original():
    con = _db()
    assert _agg(con, q.CONTACT_AT_COMPANY_SQL) == _agg(con, OLD_AT)
    assert any(r[1] > 9 for r in _agg(con, OLD_AT))   # the domain rule really contributes


def test_split_parts_match_original_aggregates():
    con = _db()
    new = con.execute(f"SELECT co.id, {q.at_company_count()}, {q.at_company_max('c.last_touch_at')} FROM companies co ORDER BY co.id").fetchall()
    old = con.execute(f"SELECT co.id, (SELECT COUNT(*) FROM contacts c WHERE {OLD_AT}), (SELECT MAX(c.last_touch_at) FROM contacts c WHERE {OLD_AT}) "
                      "FROM companies co ORDER BY co.id").fetchall()
    assert new == old


def test_enrich_people_query_matches_original():
    con = _db()
    sel = "SELECT co.id, c.id FROM companies co JOIN contacts c ON c.company_id IS NOT co.id AND {} WHERE {} ORDER BY 1, 2"
    new = con.execute(sel.format(q.CONTACT_DOMAIN_MATCH_SQL, q.CO_HAS_DOMAIN)).fetchall()
    old = con.execute(sel.format(OLD_DOMAIN_MATCH, q.CO_HAS_DOMAIN)).fetchall()
    assert new == old and new
