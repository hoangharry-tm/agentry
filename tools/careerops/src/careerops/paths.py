"""Warm paths, mutual connections, suggested links and duplicate detection (batch queries, no N+1).

the operator -> I -> T: `I` is someone the operator has a real relationship with (warmth warm/hot, or strength >= 35) and `T` is the
person (or a person at the company) he wants to reach. The hop I -> T is a recorded contact_link.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from .db import Repo
from .queries import CONTACT_AT_COMPANY_SQL
from .relationship import strengths

EDGE_WEIGHT = {"referred_by": 80, "introduced_by": 80, "reports_to": 80, "former_colleague": 60, "classmate": 60, "knows": 50}
# Phrase for "T <phrase> I" (T is the stored a side for directional kinds) and the reverse ("I <phrase> T").
PHRASE_A = {"introduced_by": "was introduced by", "referred_by": "was referred by", "reports_to": "reports to",
            "knows": "knows", "former_colleague": "is a former colleague of", "classmate": "is a classmate of"}
PHRASE_B = {**PHRASE_A, "introduced_by": "introduced", "referred_by": "referred", "reports_to": "manages"}
WARM_STRENGTH = 35
WARMTH_RANK = {"hot": 0, "warm": 1}


def _qs(n: int) -> str:
    return ",".join("?" * n)


def is_warm(warmth: str | None, s: int) -> bool:
    return warmth in ("warm", "hot") or s >= WARM_STRENGTH


def _person(r: dict, s: int, prefix: str = "") -> dict:
    return {"id": r[f"{prefix}id"], "name": r[f"{prefix}name"], "company": r.get(f"{prefix}company"), "title": r.get(f"{prefix}title"),
            "strength": s, "warmth": r[f"{prefix}warmth"]}


async def _links_of(repo: Repo, ids: list[int]) -> list[dict]:
    """Every link touching one of `ids`, with both endpoints' details. One query."""
    if not ids:
        return []
    m = _qs(len(ids))
    try:
        return await repo.career(
            "SELECT l.kind, l.a_id, l.b_id, ca.name a_name, ca.warmth a_warmth, ca.title a_title, coa.name a_company, "
            "cb.name b_name, cb.warmth b_warmth, cb.title b_title, cob.name b_company FROM contact_links l "
            "JOIN contacts ca ON ca.id=l.a_id JOIN contacts cb ON cb.id=l.b_id "
            "LEFT JOIN companies coa ON coa.id=ca.company_id LEFT JOIN companies cob ON cob.id=cb.company_id "
            f"WHERE l.a_id IN ({m}) OR l.b_id IN ({m})", [*ids, *ids])
    except Exception:  # noqa: BLE001 - table absent on a pre-migration database
        return []


def _side(r: dict, t_id: int) -> tuple[dict, str]:
    """(the endpoint that is not t_id as a person row, phrase 'T <phrase> I')."""
    t_is_a = r["a_id"] == t_id
    o = "b" if t_is_a else "a"
    row = {"id": r[f"{o}_id"], "name": r[f"{o}_name"], "warmth": r[f"{o}_warmth"], "title": r[f"{o}_title"], "company": r[f"{o}_company"]}
    return row, (PHRASE_A if t_is_a else PHRASE_B)[r["kind"]]


async def warm_paths_to_contact(repo: Repo, cid: int, limit: int = 5) -> list[dict]:
    """2-hop paths the operator -> I -> cid, best first. [{"via": {id,name,company,strength,warmth}, "kind", "phrase", "score"}]."""
    links = await _links_of(repo, [cid])
    links = [r for r in links if cid in (r["a_id"], r["b_id"])]
    cands = {}
    for r in links:
        row, phrase = _side(r, cid)
        cands.setdefault(row["id"], []).append((row, r["kind"], phrase))
    st = await strengths(repo, list(cands))
    out = []
    for iid, options in cands.items():
        if not is_warm(options[0][0]["warmth"], st[iid]):
            continue
        row, kind, phrase = max(options, key=lambda o: EDGE_WEIGHT[o[1]])
        out.append({"via": {"id": iid, "name": row["name"], "company": row["company"], "strength": st[iid],
                            "warmth": row["warmth"]},
                    "kind": kind, "phrase": phrase, "score": min(st[iid], EDGE_WEIGHT[kind])})
    out.sort(key=lambda p: (-p["score"], -p["via"]["strength"], p["via"]["name"].lower()))
    return out[:limit]


async def warm_paths_to_company(repo: Repo, company_id: int, limit: int = 5) -> list[dict]:
    """Direct contacts at the company plus 2-hop paths through a warm contact linked to one of them.
    [{"type": "direct"|"two_hop", "target": {id,name,title,warmth,strength}, "via": {..}|None, "kind", "phrase", "score", "warm"}],
    best (highest score, direct first on ties) first."""
    people = await repo.career(
        "SELECT c.id, c.name, c.title, c.warmth, c.stage, c.company_id, co.name company FROM contacts c "
        f"JOIN companies co ON co.id=? WHERE {CONTACT_AT_COMPANY_SQL}", [company_id])
    if not people:
        return []
    ids = [p["id"] for p in people]
    links = await _links_of(repo, ids)
    target_ids = set(ids)
    inter_ids = {r["a_id"] if r["b_id"] in target_ids else r["b_id"] for r in links} - target_ids
    st = await strengths(repo, [*ids, *inter_ids])
    out = [{"type": "direct", "target": _person(p, st[p["id"]]), "via": None, "kind": "direct",
            "phrase": "works there", "score": st[p["id"]], "warm": is_warm(p["warmth"], st[p["id"]])} for p in people]
    by_id = {p["id"]: p for p in people}
    best: dict[tuple[int, int], dict] = {}
    for r in links:
        for t_id in (r["a_id"], r["b_id"]):
            if t_id not in target_ids:
                continue
            row, phrase = _side(r, t_id)
            iid = row["id"]
            if iid in target_ids or not is_warm(row["warmth"], st.get(iid, 10)):
                continue  # intermediaries must be outside the company; people inside are already direct paths
            score = min(st[iid], EDGE_WEIGHT[r["kind"]])
            entry = {"type": "two_hop", "target": _person(by_id[t_id], st[t_id]),
                     "via": {"id": iid, "name": row["name"], "company": row["company"], "strength": st[iid],
                             "warmth": row["warmth"]},
                     "kind": r["kind"], "phrase": phrase, "score": score, "warm": True}
            if (iid, t_id) not in best or score > best[(iid, t_id)]["score"]:
                best[(iid, t_id)] = entry
    out += best.values()
    out.sort(key=lambda p: (-p["score"], p["type"] != "direct", p["target"]["name"].lower()))
    return out[:limit]


async def mutuals(repo: Repo, a: int, b: int) -> list[dict]:
    """Contacts linked to both a and b: [{id, name, company, warmth, kinds: [kind_with_a, kind_with_b]}]."""
    if a == b:
        return []
    links = await _links_of(repo, [a, b])
    nbrs: dict[int, dict[int, tuple[dict, str]]] = {a: {}, b: {}}
    for r in links:
        for me in (a, b):
            if me in (r["a_id"], r["b_id"]):
                row, _ = _side(r, me)
                if row["id"] not in (a, b):
                    nbrs[me][row["id"]] = (row, r["kind"])
    out = [{"id": i, "name": nbrs[a][i][0]["name"], "company": nbrs[a][i][0]["company"], "warmth": nbrs[a][i][0]["warmth"],
            "kinds": [nbrs[a][i][1], nbrs[b][i][1]]} for i in nbrs[a].keys() & nbrs[b].keys()]
    out.sort(key=lambda m: (WARMTH_RANK.get(m["warmth"], 2), m["name"].lower()))
    return out


async def suggested_links(repo: Repo, cid: int, limit: int = 5) -> list[dict]:
    """Same current company or same school, not linked yet (any kind):
    [{id, name, company, warmth, reason: 'same company'|'same school'|'same company and school', kind: suggested link kind}]."""
    me = await repo.career_one("SELECT id, name, company_id, school FROM contacts WHERE id=?", [cid])
    if not me:
        return []
    school = (me["school"] or "").strip().lower()
    if not me["company_id"] and not school:
        return []
    rows = await repo.career(
        "SELECT c.id, c.name, c.warmth, co.name company, "
        "(c.company_id IS NOT NULL AND c.company_id IS ?) same_co, "
        "(? != '' AND lower(TRIM(COALESCE(c.school,''))) = ?) same_school FROM contacts c "
        "LEFT JOIN companies co ON co.id=c.company_id WHERE c.id != ? AND "
        "((c.company_id IS NOT NULL AND c.company_id IS ?) OR (? != '' AND lower(TRIM(COALESCE(c.school,''))) = ?)) "
        "AND NOT (c.company_id IS ? AND lower(TRIM(c.name)) = lower(TRIM(?))) "
        "AND NOT EXISTS (SELECT 1 FROM contact_links l WHERE (l.a_id=? AND l.b_id=c.id) OR (l.b_id=? AND l.a_id=c.id)) "
        "ORDER BY (same_co + same_school) DESC, CASE c.warmth WHEN 'hot' THEN 0 WHEN 'warm' THEN 1 ELSE 2 END, c.name COLLATE NOCASE LIMIT ?",
        [me["company_id"], school, school, cid, me["company_id"], school, school, me["company_id"], me["name"], cid, cid, limit])
    out = []
    for r in rows:
        both = r["same_co"] and r["same_school"]
        out.append({"id": r["id"], "name": r["name"], "company": r["company"], "warmth": r["warmth"],
                    "reason": "same company and school" if both else "same company" if r["same_co"] else "same school",
                    "kind": "classmate" if r["same_school"] and not r["same_co"] else "knows"})
    return out


def linkedin_key(raw: str | None) -> str | None:
    """Same matching key careerdb uses: https, lowercase, no www., query, fragment or trailing slash."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if not re.match(r"[a-z][a-z0-9+.-]*://", raw, re.I):
        raw = "https://" + raw.lstrip("/")
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if not host:
        return None
    host = host.removeprefix("www.")
    return f"https://{host}{parts.path.rstrip('/')}".lower()


async def duplicates(repo: Repo, cid: int) -> list[dict]:
    """Other contacts with the same email, LinkedIn URL, or (name, company):
    [{id, name, company, email, reason: 'same email'|'same LinkedIn'|'same name and company'}]."""
    me: dict[str, Any] | None = await repo.career_one("SELECT id, name, email, linkedin_url, company_id FROM contacts WHERE id=?", [cid])
    if not me:
        return []
    email = (me["email"] or "").strip().lower()
    key = linkedin_key(me["linkedin_url"])
    slug = key.rsplit("/", 1)[-1] if key else ""
    rows = await repo.career(
        "SELECT c.id, c.name, c.email, c.linkedin_url, c.company_id, co.name company FROM contacts c "
        "LEFT JOIN companies co ON co.id=c.company_id WHERE c.id != ? AND ("
        "(? != '' AND lower(TRIM(c.email)) = ?) OR (? != '' AND lower(c.linkedin_url) LIKE '%' || ? || '%') OR "
        "(c.company_id IS NOT NULL AND c.company_id IS ? AND lower(TRIM(c.name)) = lower(TRIM(?)))) ORDER BY c.id",
        [cid, email, email, slug, slug, me["company_id"], me["name"]])
    out = []
    for r in rows:
        if email and (r["email"] or "").strip().lower() == email:
            reason = "same email"
        elif key and linkedin_key(r["linkedin_url"]) == key:
            reason = "same LinkedIn"
        elif me["company_id"] and r["company_id"] == me["company_id"] and r["name"].strip().lower() == me["name"].strip().lower():
            reason = "same name and company"
        else:
            continue
        out.append({"id": r["id"], "name": r["name"], "company": r["company"], "email": r["email"], "reason": reason})
    return out
