"""Warm paths, mutuals, suggestions, duplicates on the seeded demo database."""
from __future__ import annotations

import pytest

from careerops import paths
from careerops.db import Repo


@pytest.fixture
async def repo(settings):
    r = Repo(settings)
    yield r
    await r.close()


async def test_warm_paths_to_contact_ranked_and_shaped(repo):
    got = await paths.warm_paths_to_contact(repo, 4)  # Linus (Datadog): introduced by Hedy, former colleague of Lynn
    assert [p["via"]["name"] for p in got][:2] == ["Hedy Lamarr", "Lynn Conway"]
    top = got[0]
    assert set(top) == {"via", "kind", "phrase", "score"}
    assert set(top["via"]) == {"id", "name", "company", "strength", "warmth"}
    assert top["kind"] == "introduced_by" and top["phrase"] == "was introduced by" and top["score"] == min(top["via"]["strength"], 80)
    assert [p["score"] for p in got] == sorted((p["score"] for p in got), reverse=True)
    assert got[1]["kind"] == "former_colleague" and got[1]["score"] <= 60


async def test_warm_paths_phrase_follows_direction(repo):
    # seeded link (28 introduced_by 7): Ruth was introduced by Barbara L
    to_ruth = await paths.warm_paths_to_contact(repo, 28)
    assert next(p for p in to_ruth if p["via"]["name"] == "Barbara Liskov")["phrase"] == "was introduced by"
    to_barbara = await paths.warm_paths_to_contact(repo, 7)
    assert next(p for p in to_barbara if p["via"]["name"] == "Ruth Teitelbaum")["phrase"] == "introduced"


async def test_warm_paths_exclude_cold_weak_intermediaries_and_respect_limit(repo):
    assert await paths.warm_paths_to_contact(repo, 31) == []  # no links at all
    assert len(await paths.warm_paths_to_contact(repo, 4, limit=1)) == 1
    via = {p["via"]["id"] for p in await paths.warm_paths_to_contact(repo, 25)}
    assert 3 not in via or (await repo.career_scalar("SELECT warmth FROM contacts WHERE id=3")) != "cold"


async def test_warm_paths_to_company_direct_and_two_hop(repo):
    got = await paths.warm_paths_to_company(repo, 1, limit=10)  # Stripe
    direct = [p for p in got if p["type"] == "direct"]
    hops = [p for p in got if p["type"] == "two_hop"]
    assert direct and hops
    assert direct[0]["target"]["name"] == "Ada Lovelace" and direct[0]["via"] is None and direct[0]["score"] == direct[0]["target"]["strength"]
    assert all(h["via"]["name"] == "Hedy Lamarr" or h["via"]["id"] != h["target"]["id"] for h in hops)
    assert hops[0]["target"]["name"] in {"Ada Lovelace", "Grace Hopper", "Joan Clarke", "Annie Easley"}
    assert [p["score"] for p in got] == sorted((p["score"] for p in got), reverse=True)
    for p in got:
        assert {"type", "target", "via", "kind", "phrase", "score", "warm"} <= set(p)
    assert all(h["via"]["id"] not in {d["target"]["id"] for d in direct} for h in hops)  # intermediaries live outside
    assert len(await paths.warm_paths_to_company(repo, 1, limit=2)) == 2
    assert await paths.warm_paths_to_company(repo, 7) == []  # Lonely Labs: nobody


async def test_mutuals(repo):
    got = await paths.mutuals(repo, 1, 4)
    assert {m["name"] for m in got} == {"Hedy Lamarr", "Lynn Conway"}
    assert all(set(m) == {"id", "name", "company", "warmth", "kinds"} and len(m["kinds"]) == 2 for m in got)
    assert {m["id"] for m in await paths.mutuals(repo, 15, 25)} >= {1, 4}
    assert await paths.mutuals(repo, 1, 1) == []
    assert await paths.mutuals(repo, 1, 31) == []


async def test_suggested_links_exclude_linked_and_self(repo):
    got = await paths.suggested_links(repo, 1, limit=10)
    ids = {s["id"] for s in got}
    assert 1 not in ids and 32 not in ids  # not self, and the duplicate is not suggested as a "connection"
    linked = {r["other"] for r in await repo.career(
        "SELECT CASE WHEN a_id=1 THEN b_id ELSE a_id END other FROM contact_links WHERE a_id=1 OR b_id=1")}
    assert not ids & linked
    assert {s["reason"] for s in got} <= {"same company", "same school", "same company and school"}
    assert next(s for s in got if s["name"] == "Grace Hopper")["kind"] == "knows"
    assert any(s["reason"] == "same school" and s["kind"] == "classmate" for s in got)
    assert len(await paths.suggested_links(repo, 1, limit=2)) == 2
    assert await paths.suggested_links(repo, 31) == []  # Orphan Olive has no company or school
    assert await paths.suggested_links(repo, 9999) == []


async def test_duplicates_name_company_email_and_linkedin(repo):
    got = await paths.duplicates(repo, 1)
    assert [(d["id"], d["reason"]) for d in got] == [(32, "same name and company")]
    assert [d["id"] for d in await paths.duplicates(repo, 32)] == [1]
    assert await paths.duplicates(repo, 2) == []
    assert await paths.duplicates(repo, 9999) == []


async def test_duplicates_email_and_linkedin_keys(settings, repo):
    import sqlite3
    c = sqlite3.connect(settings.career_db_path)
    c.execute("UPDATE contacts SET email='Same@X.test', linkedin_url='http://www.LinkedIn.com/in/Bob/?utm=1' WHERE id=3")
    c.execute("UPDATE contacts SET email=' same@x.test ' WHERE id=9")
    c.execute("UPDATE contacts SET linkedin_url='https://linkedin.com/in/bob' WHERE id=14")
    c.commit()
    c.close()
    by = {d["id"]: d["reason"] for d in await paths.duplicates(repo, 3)}
    assert by == {9: "same email", 14: "same LinkedIn"}
    assert paths.linkedin_key("linkedin.com/in/Bob/") == "https://linkedin.com/in/bob"
    assert paths.linkedin_key("") is None
