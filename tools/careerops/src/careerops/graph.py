"""Relationship graph over career.db: companies, jobs, contacts and a "me" root.

Read-only. The whole (small) edge set is loaded once per request into in-memory adjacency lists and the ego
subgraph / warm paths are computed in Python (no recursive SQL, no N+1). Companies act as hubs: contacts of
one company are linked through the company node, never pairwise. Only the weak same-school inference is
pairwise, and it is capped.

Node ids look like "contact:12", "job:3", "company:7" and "me". No email, phone or note bodies are exposed.
"""
from __future__ import annotations

import datetime as dt
import heapq
import re
from dataclasses import dataclass, field
from typing import Any

from . import queries as q

FOCUS_RE = re.compile(r"^(?:me|(?:contact|job|company):[0-9]{1,9})$")
TYPES = ("company", "job", "contact")
MAX_HOPS = 2
MAX_LIMIT = 200
DEFAULT_LIMIT = 80
PATH_MAX_DEPTH = 4
SCHOOL_GROUP_MAX = 8  # pairwise same-school edges only for groups up to this size, ring-chained above

LINK_KINDS = ("introduced_by", "knows", "former_colleague", "referred_by", "reports_to", "classmate")
DIRECTIONAL = ("introduced_by", "referred_by", "reports_to")
KIND_LABEL = {
    "works_at": "works at", "posted_by": "posted by", "job_contact": "linked to job", "discussed": "discussed job",
    "interacted": "in touch", "introduced_by": "introduced by", "knows": "knows", "former_colleague": "former colleague",
    "referred_by": "referred by", "reports_to": "reports to", "classmate": "classmate", "same_school": "same school",
}
KIND_BASE = {"introduced_by": 0.9, "referred_by": 0.9, "reports_to": 0.7, "former_colleague": 0.6, "knows": 0.6,
             "classmate": 0.5, "works_at": 0.4, "posted_by": 0.5, "job_contact": 0.8, "same_school": 0.2}
WARMTH_W = {"hot": 0.5, "warm": 0.3, "cold": 0.1}
STAGE_W = {"identified": 0.0, "contacted": 0.05, "replied": 0.15, "call_booked": 0.2, "call_done": 0.25,
           "referral_asked": 0.3, "referred": 0.35, "dormant": 0.0}


def parse_focus(raw: str | None) -> str | None:
    """Validated focus id, or None when malformed. Empty/missing means "me"."""
    if raw is None or raw == "":
        return "me"
    return raw if FOCUS_RE.match(raw) else None


def clamp(value: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


@dataclass
class Graph:
    nodes: dict[str, dict] = field(default_factory=dict)
    edges: list[dict] = field(default_factory=list)
    adj: dict[str, list[dict]] = field(default_factory=dict)

    def add_edge(self, source: str, target: str, kind: str, strength: float, *, inferred: bool = False,
                 label: str | None = None) -> None:
        if source == target or source not in self.nodes or target not in self.nodes:
            return
        e = {"id": f"e{len(self.edges) + 1}", "source": source, "target": target, "kind": kind,
             "label": label or KIND_LABEL.get(kind, kind.replace("_", " ")), "inferred": inferred,
             "strength": round(max(0.05, min(1.0, strength)), 2)}
        self.edges.append(e)
        self.adj.setdefault(source, []).append(e)
        self.adj.setdefault(target, []).append(e)

    def other(self, e: dict, nid: str) -> str:
        return e["target"] if e["source"] == nid else e["source"]


# ----------------------------------------------------------------------------------------------------- loading


def _recency(ts: Any, now: dt.datetime) -> float:
    """1.0 for today decaying to ~0.25 over ~90 days; 0.25 when never touched."""
    d = q.parse_ts(ts)
    if d is None:
        return 0.25
    days = max(0.0, (now - d).total_seconds() / 86400)
    return max(0.25, 1.0 - days / 120.0)


def _date(ts: Any) -> str | None:
    d = q.parse_ts(ts)
    return d.date().isoformat() if d else None


async def _has_table(repo, name: str) -> bool:
    return bool(await repo.career("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", [name]))


async def load(repo) -> Graph:
    """Build the full graph. Tolerates career.db without contact_links (pre-migration)."""
    now = q.utcnow()
    companies = await repo.career("SELECT id, name, tier FROM companies")
    jobs = await repo.career("SELECT id, company_id, title, status, fit_score FROM jobs")
    contacts = await repo.career(
        "SELECT id, name, title, company_id, stage, warmth, last_touch_at, school, next_action_date FROM contacts")
    job_contacts = await repo.career("SELECT job_id, contact_id, relation FROM job_contacts")
    inter = await repo.career(
        "SELECT contact_id, job_id, COUNT(*) AS n, MAX(at) AS last_at, "
        "SUM(CASE WHEN direction='in' THEN 1 ELSE 0 END) AS n_in FROM interactions GROUP BY contact_id, job_id")
    links = await repo.career("SELECT a_id, b_id, kind, note FROM contact_links") \
        if await _has_table(repo, "contact_links") else []

    g = Graph()
    g.nodes["me"] = {"id": "me", "type": "me", "label": "You", "sub": None, "stage": None, "warmth": None,
                     "href": "/", "last_touch": None, "due": False}
    cname = {c["id"]: c["name"] for c in companies}
    today = q.today()
    for c in companies:
        g.nodes[f"company:{c['id']}"] = {"id": f"company:{c['id']}", "type": "company", "label": c["name"],
                                         "sub": f"tier {c['tier']}" if c["tier"] else None, "stage": None,
                                         "warmth": None, "href": f"/companies/{c['id']}", "last_touch": None,
                                         "due": False}
    for j in jobs:
        g.nodes[f"job:{j['id']}"] = {"id": f"job:{j['id']}", "type": "job", "label": j["title"],
                                     "sub": cname.get(j["company_id"]), "stage": j["status"], "warmth": None,
                                     "href": f"/jobs/{j['id']}", "last_touch": None, "due": False}
    for c in contacts:
        sub = " · ".join(x for x in (c["title"], cname.get(c["company_id"])) if x) or None
        nd = c["next_action_date"]
        g.nodes[f"contact:{c['id']}"] = {
            "id": f"contact:{c['id']}", "type": "contact", "label": c["name"], "sub": sub, "stage": c["stage"],
            "warmth": c["warmth"], "href": f"/contacts/{c['id']}", "last_touch": _date(c["last_touch_at"]),
            "due": bool(nd and str(nd)[:10] <= today and c["stage"] != "dormant")}

    for j in jobs:
        g.add_edge(f"job:{j['id']}", f"company:{j['company_id']}", "posted_by", KIND_BASE["posted_by"])
    for c in contacts:
        if c["company_id"]:
            g.add_edge(f"contact:{c['id']}", f"company:{c['company_id']}", "works_at", KIND_BASE["works_at"])
    for jc in job_contacts:
        rel = (jc["relation"] or "").strip()
        g.add_edge(f"contact:{jc['contact_id']}", f"job:{jc['job_id']}", "job_contact", KIND_BASE["job_contact"],
                   label=rel.replace("_", " ") if rel else None)

    # interactions: me <-> contact (strength from count, recency, warmth, stage) and contact <-> job
    per_contact: dict[int, dict] = {}
    for r in inter:
        agg = per_contact.setdefault(r["contact_id"], {"n": 0, "last": None, "n_in": 0})
        agg["n"] += r["n"]
        agg["n_in"] += r["n_in"] or 0
        if r["last_at"] and (agg["last"] is None or str(r["last_at"]) > str(agg["last"])):
            agg["last"] = r["last_at"]
        if r["job_id"]:
            g.add_edge(f"contact:{r['contact_id']}", f"job:{r['job_id']}", "discussed",
                       0.4 + min(0.4, 0.1 * r["n"]) * _recency(r["last_at"], now))
    for c in contacts:
        agg = per_contact.get(c["id"])
        if not agg and c["stage"] in ("identified", "dormant"):
            continue  # no relationship with "me" yet
        n, n_in = (agg["n"], agg["n_in"]) if agg else (0, 0)
        last = (agg["last"] if agg else None) or c["last_touch_at"]
        s = (WARMTH_W.get(c["warmth"], 0.1) + STAGE_W.get(c["stage"], 0.0) + min(0.25, 0.05 * n)
             + (0.1 if n_in else 0.0)) * (0.5 + 0.5 * _recency(last, now))
        g.add_edge("me", f"contact:{c['id']}", "interacted", s)

    ids = {c["id"] for c in contacts}
    for ln in links:
        if ln["a_id"] in ids and ln["b_id"] in ids:
            g.add_edge(f"contact:{ln['a_id']}", f"contact:{ln['b_id']}", ln["kind"], KIND_BASE.get(ln["kind"], 0.5))

    # weak inferred same-school ties, skipping pairs that already have an explicit contact-contact link
    explicit = {frozenset((e["source"], e["target"])) for e in g.edges if e["source"].startswith("contact")
                and e["target"].startswith("contact")}
    schools: dict[str, list[int]] = {}
    for c in contacts:
        key = re.sub(r"[^a-z0-9]+", " ", (c["school"] or "").lower()).strip()
        if key:
            schools.setdefault(key, []).append(c["id"])
    for members in schools.values():
        members.sort()
        if len(members) < 2:
            continue
        if len(members) <= SCHOOL_GROUP_MAX:
            pairs = [(a, b) for i, a in enumerate(members) for b in members[i + 1:]]
        else:
            pairs = list(zip(members, members[1:] + members[:1], strict=True))
        for a, b in pairs:
            if frozenset((f"contact:{a}", f"contact:{b}")) not in explicit:
                g.add_edge(f"contact:{a}", f"contact:{b}", "same_school", KIND_BASE["same_school"], inferred=True)
    return g


# ----------------------------------------------------------------------------------------------------- ego


def _passes(node: dict, types: set[str], stage: str | None, warmth: str | None, since: dt.date | None) -> bool:
    t = node["type"]
    if t == "me":
        return True
    if t not in types:
        return False
    if t == "contact":
        if stage and node["stage"] != stage:
            return False
        if warmth and node["warmth"] != warmth:
            return False
        if since and (not node["last_touch"] or node["last_touch"] < since.isoformat()):
            return False
    return True


def ego(g: Graph, focus: str, hops: int = 1, *, types: set[str] | None = None, stage: str | None = None,
        warmth: str | None = None, since_days: int | None = None, limit: int = DEFAULT_LIMIT) -> dict | None:
    """Ego subgraph around `focus` (None if the focus node doesn't exist).

    BFS over undirected edges up to `hops` (1..2). "me" is only expanded when it is the focus (otherwise it is a
    leaf), so a contact's 2-hop view doesn't explode through every other contact. Beyond `limit` nodes the
    weakest/farthest are dropped and `truncated` is set.
    """
    if focus not in g.nodes:
        return None
    hops = clamp(hops, 1, MAX_HOPS, 1)
    limit = clamp(limit, 1, MAX_LIMIT, DEFAULT_LIMIT)
    types = {t for t in (types or set(TYPES)) if t in TYPES} or set(TYPES)
    since = (q.utcnow() - dt.timedelta(days=since_days)).date() if since_days else None

    dist = {focus: 0}
    best: dict[str, float] = {focus: 1.0}
    frontier = [focus]
    for depth in range(1, hops + 1):
        nxt: list[str] = []
        for nid in frontier:
            if nid == "me" and focus != "me":
                continue
            for e in g.adj.get(nid, ()):
                m = g.other(e, nid)
                if m not in dist and _passes(g.nodes[m], types, stage, warmth, since):
                    dist[m] = depth
                    nxt.append(m)
                if m in dist and dist[m] == depth:
                    best[m] = max(best.get(m, 0.0), e["strength"])
        frontier = nxt

    order = sorted(dist, key=lambda n: (dist[n], -best.get(n, 0.0), g.nodes[n]["type"], g.nodes[n]["label"].lower(), n))
    truncated = len(order) > limit
    keep = set(order[:limit])
    if focus not in keep:
        keep.add(focus)
    nodes = [{**g.nodes[n], "hop": dist[n]} for n in order if n in keep]
    edges = [e for e in g.edges if e["source"] in keep and e["target"] in keep]
    # drop edges between two hop-2 nodes: they only add clutter at ego scale
    edges = [e for e in edges if not (dist[e["source"]] == hops == dist[e["target"]] and hops == 2)]
    return {"focus": focus, "hops": hops, "truncated": truncated, "nodes": nodes, "edges": edges}


# ----------------------------------------------------------------------------------------------------- paths


def warm_path(g: Graph, target: str, *, max_depth: int = PATH_MAX_DEPTH, k: int = 5) -> list[dict] | None:
    """Best paths from "me" to `target` (None if it doesn't exist).

    Best-first search on the product of edge strengths (each <= 1, so extending a path never raises its score:
    paths come out in score order). Intermediates are contacts or company hubs; jobs and "me" are never
    passed through. A company hop is a same-company tie, so it is penalised.
    """
    if target not in g.nodes or target == "me":
        return None if target not in g.nodes else []
    heap: list[tuple[float, int, list[str], list[dict]]] = [(-1.0, 0, ["me"], [])]
    out: list[dict] = []
    seen_routes: set[tuple[str, ...]] = set()
    counter, pops = 0, 0
    while heap and len(out) < k and pops < 20000:
        neg, _, path, es = heapq.heappop(heap)
        pops += 1
        cur = path[-1]
        if cur == target:
            route = tuple(path)
            if route not in seen_routes:
                seen_routes.add(route)
                out.append(_path_view(g, path, es, -neg))
            continue
        if len(es) >= max_depth:
            continue
        if cur != "me" and g.nodes[cur]["type"] == "job":
            continue
        for e in g.adj.get(cur, ()):
            m = g.other(e, cur)
            if m in path or m == "me":
                continue
            mt = g.nodes[m]["type"]
            if m != target and mt == "job":
                continue
            if cur == "me" and mt != "contact":
                continue
            s = e["strength"] * (0.6 if mt == "company" and m != target or g.nodes[cur]["type"] == "company" else 1.0)
            counter += 1
            heapq.heappush(heap, (neg * s, counter, [*path, m], [*es, e]))
    return out


def _path_view(g: Graph, path: list[str], es: list[dict], score: float) -> dict:
    return {"nodes": [{k: g.nodes[n][k] for k in ("id", "type", "label", "sub", "stage", "warmth", "href")}
                      for n in path],
            "edges": [{"kind": e["kind"], "label": e["label"], "inferred": e["inferred"], "strength": e["strength"]}
                      for e in es],
            "hops": len(es), "score": round(score, 3)}
