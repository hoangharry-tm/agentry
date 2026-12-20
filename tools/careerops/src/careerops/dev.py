"""Dev entrypoint and demo-data seeding. `careerops-dev` refuses to run unless CAREEROPS_DEV=1."""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_BIN = str(Path(__file__).resolve().parents[3] / "careerdb" / "careerdb")

COMPANIES = [("Stripe", "greenhouse", "stripe", "1"), ("Datadog", "greenhouse", "datadog", "1"),
             ("Shopify", "lever", "shopify", "1"), ("Cloudflare", "greenhouse", "cloudflare", "2"),
             ("Ramp", "ashby", "ramp", "2"), ("Wealthsimple", "lever", "wealthsimple", "3")]
JOBS = [  # company, title, status, fit, remote, deadline offset days
    ("Stripe", "Software Engineer Intern", "new", 82, "remote", 20), ("Stripe", "ML Infra Intern", "shortlisted", 91, "hybrid", 5),
    ("Datadog", "Backend Intern", "package_ready", 78, "onsite", 9), ("Datadog", "SRE Intern", "new", 64, "hybrid", 30),
    ("Shopify", "Platform Intern", "awaiting_approval", 88, "remote", 3), ("Shopify", "Data Intern", "applied", 73, "remote", None),
    ("Cloudflare", "Systems Intern", "interviewing", 85, "hybrid", None), ("Cloudflare", "Security Intern", "new", 71, "remote", 14),
    ("Ramp", "Full Stack Intern", "offer", 90, "onsite", None), ("Ramp", "Data Science Intern", "skipped", 40, "onsite", None),
    ("Wealthsimple", "Android Intern", "closed", 55, "hybrid", None), ("Wealthsimple", "Backend Intern", "new", 76, "hybrid", 11),
    ("Stripe", "Security Intern", "rejected", 69, "remote", None), ("Datadog", "Frontend Intern", "needs_manual", 66, "hybrid", 6),
    ("Shopify", "Dev Infra Intern", "shortlisted", 83, "remote", 8),
    # 16+ : added for the intelligence demo (stuck jobs, deadline risks, offers, rejections)
    ("Stripe", "Payments Platform Intern", "new", 92, "remote", None), ("Datadog", "Observability Intern", "apply", 84, "hybrid", 4),
    ("Shopify", "Storefront Intern", "package_ready", 81, "remote", 6), ("Cloudflare", "Networking Intern", "awaiting_approval", 79, "hybrid", 12),
    ("Ramp", "Backend Intern", "applied", 77, "onsite", None), ("Wealthsimple", "Data Platform Intern", "applied", 74, "hybrid", None),
    ("Stripe", "Fraud ML Intern", "interviewing", 87, "remote", None), ("Datadog", "Security Intern", "rejected", 62, "hybrid", None),
    ("Shopify", "ML Intern", "shortlisted", 86, "remote", 2), ("Ramp", "Infra Intern", "needs_manual", 70, "onsite", 10),
]
PACKAGE_STATUSES = {"package_ready", "awaiting_approval", "applied", "interviewing", "offer", "rejected"}
PEOPLE = [  # name, company, type, stage, warmth, school, tags, next-action offset days (None = none)
    ("Ada Lovelace", "Stripe", "alumni", "contacted", "warm", "Queen's", "ml,alumni", -2),
    ("Grace Hopper", "Stripe", "recruiter", "replied", "hot", None, "recruiter", 0),
    ("Alan Turing", "Datadog", "engineer", "identified", "cold", "Queen's", "infra", 3),
    ("Linus Tor", "Datadog", "hiring_manager", "call_booked", "hot", None, "manager", 1),
    ("Margaret Hamilton", "Shopify", "alumni", "call_done", "warm", "Queen's", "alumni,ml", -5),
    ("Dennis Ritchie", "Shopify", "engineer", "referral_asked", "warm", None, "systems", 2),
    ("Barbara Liskov", "Cloudflare", "professor", "referred", "hot", "MIT", "academic", None),
    ("Ken Thompson", "Cloudflare", "engineer", "contacted", "cold", None, "systems", -1),
    ("Radia Perlman", "Cloudflare", "hr", "identified", "cold", None, "hr", 5),
    ("Tim Berners", "Ramp", "hiring_manager", "replied", "warm", None, "manager", 0),
    ("Katherine Johnson", "Ramp", "alumni", "dormant", "cold", "Queen's", "alumni", None),
    ("Donald Knuth", "Wealthsimple", "professor", "contacted", "cold", "Stanford", "academic", -7),
    ("Frances Allen", "Wealthsimple", "recruiter", "call_booked", "warm", None, "recruiter", 4),
    ("Edsger Dijkstra", "Stripe", "engineer", "identified", "cold", None, "infra", None),
    ("Hedy Lamarr", "Datadog", "alumni", "contacted", "warm", "Queen's", "alumni", 0),
    ("Claude Shannon", "Ramp", "engineer", "referral_asked", "hot", "MIT", "ml", 1),
    ("John Backus", "Shopify", "recruiter", "contacted", "cold", None, "recruiter", -3),
    ("Annie Easley", "Stripe", "alumni", "call_done", "warm", "Queen's", "alumni", 6),
    ("Vint Cerf", "Cloudflare", "hiring_manager", "identified", "cold", None, "manager", 9),
    ("Sophie Wilson", "Datadog", "engineer", "dormant", "cold", None, "infra", None),
    # 21+ : added for the intelligence demo
    ("Joan Clarke", "Stripe", "recruiter", "contacted", "warm", None, "recruiter", -1),
    ("Niklaus Wirth", "Cloudflare", "professor", "contacted", "cold", "ETH", "academic", None),
    ("Barbara Mc", "Shopify", "hiring_manager", "referral_asked", "hot", None, "manager", -2),
    ("Guido Van", "Ramp", "engineer", "call_done", "warm", "Queen's", "alumni,infra", 3),
    ("Lynn Conway", "Datadog", "alumni", "replied", "warm", "Queen's", "alumni", 1),
    ("Bjarne S", "Wealthsimple", "engineer", "contacted", "cold", None, "systems", None),
    ("Shafi Goldwasser", "Stripe", "professor", "identified", "cold", "MIT", "academic,security", 4),
    ("Ruth Teitelbaum", "Cloudflare", "recruiter", "call_booked", "hot", None, "recruiter", 2),
    ("Jean Sammet", "Ramp", "hr", "contacted", "warm", None, "hr", -4),
    ("Yukihiro M", "Shopify", "engineer", "replied", "hot", None, "infra", 0),
]


def run_cli(bin_: str, dir_: Path, *args: str, actor: str = "demo-seed") -> dict:
    p = subprocess.run([bin_, *args, "--json", "--actor", actor, "--dir", str(dir_)], capture_output=True, text=True,
                       timeout=60, check=False, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    out = json.loads(p.stdout) if p.stdout.strip() else {}
    if p.returncode != 0:
        raise RuntimeError(f"careerdb {args[:2]} failed: {out or p.stderr}")
    return out


def seed_career(dir_: Path, bin_: str = DEFAULT_BIN, history: bool = True) -> None:
    today = dt.date.today()
    day = lambda n: (today + dt.timedelta(days=n)).isoformat()  # noqa: E731
    run_cli(bin_, dir_, "init")
    for name, ats, slug, tier in COMPANIES:
        run_cli(bin_, dir_, "company", "upsert", f"--name={name}", f"--ats-type={ats}", f"--ats-slug={slug}",
                f"--tier={tier}", f"--careers-url=https://{slug}.example.com/careers", actor="career-scout")
    for i, (co, title, status, fit, remote, dl) in enumerate(JOBS, start=1):
        args = ["job", "add", f"--company={co}", f"--title={title}", f"--url=https://{co.lower()}.example.com/jobs/{i}",
                "--location=Toronto, ON", f"--remote={remote}", "--source=greenhouse-api", f"--ats-job-id={i}",
                f"--fit-score={fit}", f"--fit-reason=Matches Python/Go and infra interests ({fit})",
                f"--status={status}", "--requirements=Strong CS fundamentals; Python or Go; coursework in systems."]
        if dl is not None:
            args.append(f"--deadline={day(dl)}")
        if status in PACKAGE_STATUSES:
            args.append(f"--package-path=/home/hermes/shared/career/packages/job-{i}")
        run_cli(bin_, dir_, *args, actor="career-scout")
    for name, co, typ, stage, warmth, school, tags, na in PEOPLE:
        args = ["contact", "add", f"--name={name}", f"--company={co}", f"--type={typ}", f"--stage={stage}",
                f"--warmth={warmth}", f"--tags={tags}", f"--title={typ.replace('_', ' ').title()} at {co}",
                f"--email={name.split()[0].lower()}@{co.lower()}.example.com",
                "--source-url=https://example.com/team", "--how-found=team page"]
        if school:
            args.append(f"--school={school}")
        if na is not None:
            args += [f"--next-action=Follow up with {name.split()[0]}", f"--next-action-date={day(na)}"]
        run_cli(bin_, dir_, *args, actor="career-network")
    contacted = [i for i, p in enumerate(PEOPLE, start=1) if p[3] != "identified"]
    for n, cid in enumerate(contacted[:12]):
        run_cli(bin_, dir_, "interaction", "add", f"--contact={cid}", "--channel=" + ["email", "linkedin", "call"][n % 3],
                "--direction=" + ("in" if n % 3 == 1 else "out"), f"--summary=Demo interaction {n + 1}",
                f"--at={day(-(n % 20))}", actor="career-network")
    for cid, kind in ((1, "email"), (2, "email"), (4, "linkedin"), (15, "thank_you"), (21, "email"), (25, "linkedin")):
        run_cli(bin_, dir_, "draft", "add", f"--contact={cid}", f"--kind={kind}", f"--subject=Draft for contact {cid}",
                "--body=Hi,\n\nI wanted to follow up on my note about the Summer 2027 internship.\n\nThanks!", actor="career-network")
    for jid, cid in ((2, 1), (5, 6), (7, 7), (9, 10)):
        run_cli(bin_, dir_, "job", "link", str(jid), str(cid), "--relation=referrer", actor="career-network")
    seed_graph(dir_, bin_)
    seed_wave8(dir_, bin_)
    if history:
        seed_history(dir_)


# ----------------------------------------------------------------------------- connection-graph demo data
# (contact id -> contact id) relationships; ids follow PEOPLE order. Directional kinds read "A <kind> B".
CONTACT_LINKS = [
    # chain 1: me -> Ada -> Hedy -> Linus (Datadog hiring manager)
    (15, 1, "introduced_by"), (4, 15, "introduced_by"), (25, 15, "knows"), (20, 4, "reports_to"), (3, 25, "classmate"),
    # chain 2: me -> Barbara L -> Ruth -> Vint (Cloudflare hiring manager)
    (28, 7, "introduced_by"), (19, 28, "introduced_by"), (7, 22, "former_colleague"), (22, 9, "knows"),
    (9, 28, "reports_to"), (8, 28, "knows"),
    # chain 3: me -> Margaret -> Dennis -> Barbara Mc (Shopify hiring manager)
    (6, 5, "introduced_by"), (23, 6, "referred_by"), (5, 18, "classmate"), (30, 5, "knows"), (30, 6, "former_colleague"),
    (17, 23, "reports_to"),
    # chain 4: me -> Guido -> Claude -> Tim (Ramp hiring manager); cross-company ties
    (16, 24, "knows"), (10, 16, "introduced_by"), (24, 18, "former_colleague"), (11, 24, "former_colleague"),
    (29, 10, "reports_to"), (16, 27, "classmate"), (11, 1, "classmate"),
    # Stripe cluster and Wealthsimple
    (21, 2, "reports_to"), (14, 1, "former_colleague"), (14, 18, "knows"), (18, 1, "former_colleague"),
    (12, 13, "knows"), (13, 2, "knows"), (26, 12, "introduced_by"), (12, 27, "knows"),
]
JOB_CONTACTS = [  # job id, contact id, relation (existing four referrer links are added in seed_career)
    (3, 4, "hiring_manager"), (4, 15, "peer"), (1, 2, "recruiter"), (8, 19, "hiring_manager"), (7, 28, "recruiter"),
    (9, 29, "recruiter"), (5, 23, "hiring_manager"), (6, 30, "peer"), (12, 13, "recruiter"), (21, 26, "peer"),
    (20, 10, "hiring_manager"), (25, 16, "referrer"), (22, 18, "peer"), (15, 5, "referrer"), (17, 4, "hiring_manager"),
    (24, 6, "referrer"),
]
JOB_INTERACTIONS = {1: 2, 2: 1, 4: 3, 6: 5, 7: 7, 10: 9, 13: 12, 16: 25, 23: 5, 28: 19, 30: 24, 5: 15}  # contact -> job


def seed_graph(dir_: Path, bin_: str = DEFAULT_BIN) -> None:
    """Graph demo data through the CLI: contact links, mixed job_contacts, job-tagged interactions, an orphan
    contact (no company, no links) and a company with nothing attached."""
    for jid, cid, rel in JOB_CONTACTS:
        run_cli(bin_, dir_, "job", "link", str(jid), str(cid), f"--relation={rel}", actor="career-network")
    for a, b, kind in CONTACT_LINKS:
        run_cli(bin_, dir_, "contact", "link", str(a), str(b), f"--kind={kind}", "--source=demo seed", actor="career-network")
    for cid, jid in JOB_INTERACTIONS.items():
        run_cli(bin_, dir_, "interaction", "add", f"--contact={cid}", f"--job={jid}", "--channel=email", "--direction=out",
                f"--summary=Discussed job {jid}", actor="career-network")
    run_cli(bin_, dir_, "contact", "add", "--name=Orphan Olive", "--type=other", "--source-url=https://example.com/o",
            "--how-found=conference badge", actor="career-network")
    run_cli(bin_, dir_, "company", "upsert", "--name=Lonely Labs", actor="career-scout")


# ----------------------------------------------------------------------------- wave 8: targets, cadence, richer ties
COMPANY_TARGETS = {  # name -> target_status, priority, industry, location, tags, why_interested (None = untriaged / unset)
    "Stripe": ("targeting", 1, "Fintech", "Toronto, ON", "payments,infra,tier-1", "Payments infra; strong Queen's alumni network"),
    "Datadog": ("applying", 1, "Developer tools", "New York, NY", "observability,infra", "Large-scale systems and SRE internship"),
    "Shopify": ("applying", 2, "E-commerce", "Ottawa, ON", "commerce,ruby,canada", "Platform team; Canadian, easy to relocate"),
    "Cloudflare": ("interviewing", 1, "Network & security", "Remote", "security,systems,edge", "Systems and security work"),
    "Ramp": ("interviewing", 2, "Fintech", "New York, NY", "fintech,startup", "Fast-moving startup; offer in hand"),
    "Wealthsimple": ("researching", 3, "Fintech", "Toronto, ON", "fintech,canada", None),
}
EXTRA_COMPANIES = [  # name, target_status, priority, industry, location, tags, why
    ("Quiet Quarry", "paused", 3, "Logistics", "Montreal, QC", "logistics", "Interesting but no summer roles posted"),
    ("Bad Fit Inc", "not_a_fit", None, "Consulting", "Calgary, AB", "consulting", "Onsite only, no engineering internships"),
]
CADENCE_OVERRIDES = {2: 7, 4: 7, 7: 90, 11: 0, 5: 10, 27: 21, 15: 21}  # contact id -> keep_in_touch_days
EXTRA_LINKS = [  # more triangles so mutuals and suggestions show
    (1, 25, "knows"), (4, 25, "former_colleague"), (2, 6, "knows"), (3, 15, "classmate"), (24, 25, "classmate"),
]
# (contact id, days ago, channel, direction, summary) added after the timeline rebuild (dev only)
RICH_INTERACTIONS = [
    (1, 3, "call", "out", "Coffee chat about the Stripe infra team"), (1, 9, "linkedin", "in", "Ada replied with team intros"),
    (1, 16, "email", "out", "Sent thank-you note"), (1, 31, "coffee_chat", "out", "Campus coffee chat"),
    (1, 52, "email", "in", "Ada shared the referral process"), (1, 70, "linkedin", "out", "First outreach"),
    (15, 5, "call", "out", "Call about Datadog observability"), (15, 12, "email", "in", "Hedy forwarded my resume"),
    (15, 24, "linkedin", "out", "Follow-up message"), (15, 41, "email", "out", "Intro note"),
    (25, 7, "email", "in", "Lynn answered questions about the SRE loop"), (25, 14, "email", "out", "Asked about the loop"),
    (28, 4, "call", "out", "Call with Barbara L's contact"), (28, 20, "email", "in", "Replied: happy to help"),
    (6, 11, "event", "out", "Met at the Shopify campus night"), (6, 26, "email", "in", "Dennis sent a reading list"),
    (2, 6, "email", "in", "Grace confirmed the application window"), (2, 13, "email", "out", "Checked in on timing"),
    (5, 47, "linkedin", "out", "Asked for a warm intro"),   # no reply: weak outbound; contact 5 is overdue
    (12, 38, "email", "out", "Intro message, no reply"), (21, 33, "email", "out", "Outreach, no reply"),
    (24, 8, "coffee_chat", "out", "Virtual coffee chat"), (24, 21, "email", "in", "Guido replied"),
]


OVERDUE_LAST_TOUCH = {10: 40, 13: 45, 18: 62, 21: 33, 12: 70, 30: 20, 16: 15}  # contact id -> days since last touch (cadence overdue)


def seed_wave8(dir_: Path, bin_: str = DEFAULT_BIN) -> None:
    """Company targeting fields, keep-in-touch cadences, a duplicate pair and extra links, all through the CLI."""
    for name, (status, prio, industry, loc, tags, why) in COMPANY_TARGETS.items():
        args = ["company", "upsert", f"--name={name}", f"--target-status={status}", f"--priority={prio}",
                f"--industry={industry}", f"--location={loc}", f"--tags={tags}"]
        if why:
            args.append(f"--why-interested={why}")
        run_cli(bin_, dir_, *args, actor="career-scout")
    for name, status, prio, industry, loc, tags, why in EXTRA_COMPANIES:
        args = ["company", "upsert", f"--name={name}", f"--target-status={status}", f"--industry={industry}",
                f"--location={loc}", f"--tags={tags}", f"--why-interested={why}"]
        if prio:
            args.append(f"--priority={prio}")
        run_cli(bin_, dir_, *args, actor="career-scout")
    run_cli(bin_, dir_, "company", "upsert", "--name=Lonely Labs", "--industry=Robotics", actor="career-scout")  # untriaged
    for cid, days in CADENCE_OVERRIDES.items():
        run_cli(bin_, dir_, "contact", "update", str(cid), f"--keep-in-touch-days={days}", actor="operator-dashboard")
    for a, b, kind in EXTRA_LINKS:
        run_cli(bin_, dir_, "contact", "link", str(a), str(b), f"--kind={kind}", "--source=demo seed", actor="career-network")
    # Duplicate pair: the same person added again (added at another company, then moved: update does not dedupe)
    dup = run_cli(bin_, dir_, "contact", "add", "--name=Ada Lovelace", "--company=Shopify", "--type=alumni",
                  "--source-url=https://example.com/alumni", "--how-found=alumni directory", actor="career-network")["id"]
    run_cli(bin_, dir_, "contact", "update", str(dup), "--company=Stripe", actor="career-network")


def seed_demo_gaps(dir_: Path, bin_: str = DEFAULT_BIN) -> None:
    """Demo server only (tests keep the stable seed): data for the companies gap views.
    A target with only a cold contact ("No warm contact") and one with an open job and nobody known."""
    run_cli(bin_, dir_, "company", "upsert", "--name=Northwind Robotics", "--target-status=targeting", "--priority=2",
            "--industry=Robotics", "--location=Waterloo, ON", "--tags=hardware,ml", actor="career-scout")
    run_cli(bin_, dir_, "contact", "add", "--name=Pat Northwind", "--company=Northwind Robotics", "--type=recruiter",
            "--warmth=cold", actor="career-network")
    run_cli(bin_, dir_, "company", "upsert", "--name=Lighthouse AI", "--target-status=applying", "--priority=1",
            "--industry=AI infrastructure", "--location=Toronto, ON", "--tags=ml,infra", actor="career-scout")
    run_cli(bin_, dir_, "job", "add", "--company=Lighthouse AI", "--title=ML Platform Intern",
            "--url=https://example.com/lighthouse/ml-platform", "--fit-score=84", actor="career-scout")


def _backdate_relationships(con, now, ago) -> None:
    """Dev only: richer interaction history for the strength / cadence / warm-path demo; last touch follows it."""
    ins = "INSERT INTO interactions(contact_id, at, channel, direction, summary, outcome) VALUES (?,?,?,?,?,?)"
    for cid, days, channel, direction, summary in RICH_INTERACTIONS:
        con.execute(ins, (cid, _fmt(ago(days)), channel, direction, summary, None))
    for cid, days in OVERDUE_LAST_TOUCH.items():  # shift the whole history back so the newest touch is `days` old
        newest = con.execute("SELECT MAX(at) FROM interactions WHERE contact_id=?", (cid,)).fetchone()[0]
        if newest:
            shift = days - (now - dt.datetime.fromisoformat(newest.replace("Z", "+00:00"))).total_seconds() / 86400
            con.execute("UPDATE interactions SET at=strftime('%Y-%m-%dT%H:%M:%SZ', at, ?) WHERE contact_id=?",
                        (f"-{max(shift, 0):.3f} days", cid))
    con.execute("UPDATE contacts SET last_touch_at=(SELECT MAX(at) FROM interactions i WHERE i.contact_id=contacts.id) "
                "WHERE id IN (SELECT DISTINCT contact_id FROM interactions)")


def _backdate_graph(con, rng, ago) -> None:
    """Dev-only: job-tagged interactions (the history step rebuilt interactions without job ids) and link ages."""
    for cid, jid in JOB_INTERACTIONS.items():
        con.execute("UPDATE interactions SET job_id=? WHERE id=(SELECT MAX(id) FROM interactions WHERE contact_id=?)",
                    (jid, cid))
    for (lid,) in con.execute("SELECT id FROM contact_links ORDER BY id").fetchall():
        con.execute("UPDATE contact_links SET created_at=? WHERE id=?", (_fmt(ago(rng.uniform(1, 40))), lid))


# ----------------------------------------------------------------------------- DEV-ONLY backdated history
# The careerdb CLI stamps events and row timestamps with "now", so a freshly seeded DB has no history and every
# intelligence metric (funnel, velocity, weekly deltas, going-cold) would look empty. For the throwaway DEV
# database ONLY we therefore rewrite timestamps directly with sqlite3 (briefly dropping the append-only triggers
# on `events`, then restoring them). This must never be pointed at a real career.db: it is called solely from
# seed_career() on the temp directory that careerops-dev / the test fixtures create.

JOB_PATH = ["new", "shortlisted", "apply", "package_ready", "awaiting_approval", "applied", "interviewing", "offer"]
JOB_DWELL = {"new": 2.0, "shortlisted": 3.0, "apply": 2.0, "package_ready": 3.0, "awaiting_approval": 2.0,
             "applied": 8.0, "interviewing": 6.0, "offer": 2.0}
JOB_ACTOR = {"shortlisted": "career-scout", "apply": "career-exec", "package_ready": "career-apps",
             "awaiting_approval": "career-apps", "applied": "career-apps", "interviewing": "career-exec",
             "offer": "career-exec", "rejected": "career-exec", "closed": "career-exec", "skipped": "career-scout",
             "needs_manual": "career-apps"}
CONTACT_PATH = ["identified", "contacted", "replied", "call_booked", "call_done", "referral_asked", "referred"]
CONTACT_DWELL = {"identified": 2.0, "contacted": 4.0, "replied": 3.0, "call_booked": 4.0, "call_done": 4.0,
                 "referral_asked": 5.0, "referred": 3.0}
# job id -> days since the job entered its CURRENT status (stuck jobs), or hours for fresh news
JOB_STUCK_DAYS = {3: 12, 15: 11, 6: 24, 2: 9, 17: 5, 25: 9, 14: 10, 13: 20, 11: 30, 10: 18}
JOB_FRESH_HOURS = {9: 5, 7: 9, 16: 2, 22: 20, 5: 36, 23: 70, 19: 50}
CONTACT_FRESH_HOURS = {2: 6, 10: 30, 30: 3, 4: 40}
NO_INTERACTIONS = {22, 3, 9, 14, 19, 27}  # contact ids that were never touched (22 is contacted-stage with no log)


def _fmt(d: dt.datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_history(dir_: Path, seed: int = 7) -> None:
    import random

    rng = random.Random(seed)
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    ago = lambda days=0.0, hours=0.0: now - dt.timedelta(days=days, hours=hours)  # noqa: E731
    con = sqlite3.connect(dir_ / "career.db")
    con.execute("PRAGMA busy_timeout=5000")
    triggers = con.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name='events'").fetchall()
    for name, _ in triggers:
        con.execute(f"DROP TRIGGER {name}")
    try:
        _backdate_jobs(con, rng, now, ago)
        _backdate_contacts(con, rng, now, ago)
        _backdate_graph(con, rng, ago)
        _backdate_relationships(con, now, ago)
        for d in con.execute("SELECT id FROM drafts").fetchall():
            con.execute("UPDATE drafts SET created_at=? WHERE id=?", (_fmt(ago(rng.uniform(0.2, 4))), d[0]))
        cut = _fmt(now - dt.timedelta(minutes=15))
        for (eid,) in con.execute("SELECT id FROM events WHERE at>=?", (cut,)).fetchall():  # everything not handled above
            con.execute("UPDATE events SET at=? WHERE id=?", (_fmt(ago(rng.uniform(1, 45))), eid))
        con.execute("UPDATE companies SET created_at=?, updated_at=?", (_fmt(ago(55)), _fmt(ago(55))))
        con.commit()
    finally:
        for _, sql in triggers:
            con.execute(sql)
        con.commit()
        con.close()


def _backdate_jobs(con, rng, now, ago) -> None:
    for jid, status in con.execute("SELECT id, status FROM jobs ORDER BY id").fetchall():
        exits = {"rejected": JOB_PATH[:6] + ["rejected"], "closed": JOB_PATH[:2] + ["closed"], "skipped": ["new", "skipped"],
                 "needs_manual": JOB_PATH[:3] + ["needs_manual"]}
        path = exits.get(status) or JOB_PATH[: JOB_PATH.index(status) + 1]
        if jid in JOB_FRESH_HOURS:
            last = ago(hours=JOB_FRESH_HOURS[jid])
        elif jid in JOB_STUCK_DAYS:
            last = ago(days=JOB_STUCK_DAYS[jid])
        else:
            last = ago(days=rng.uniform(0.6, 9))
        times, t = [], last
        for st in reversed(path):
            times.append(t)
            t = t - dt.timedelta(days=JOB_DWELL.get(st, 3.0) * rng.uniform(0.5, 1.6))
        times.reverse()
        created = times[0]
        con.execute("UPDATE events SET at=?, detail=json_set(detail, '$.status', 'new') WHERE entity='job' AND "
                    "action='create' AND entity_id=?", (_fmt(created), jid))
        for (prev, st), at in zip(zip(path, path[1:], strict=False), times[1:], strict=False):
            con.execute("INSERT INTO events(at, actor, entity, entity_id, action, detail) VALUES (?,?,?,?,?,?)",
                        (_fmt(at), JOB_ACTOR.get(st, "career-exec"), "job", jid, "update", json.dumps({"status": [prev, st]})))
        applied = _fmt(times[path.index("applied")]) if "applied" in path else None
        con.execute("UPDATE jobs SET created_at=?, updated_at=?, applied_at=COALESCE(?, applied_at) WHERE id=?",
                    (_fmt(created), _fmt(times[-1]), applied, jid))


def _backdate_contacts(con, rng, now, ago) -> None:
    con.execute("DELETE FROM interactions")  # replaced below by timeline-consistent history
    con.execute("DELETE FROM events WHERE entity='interaction' OR (entity='contact' AND action='update')")
    ins_event = "INSERT INTO events(at, actor, entity, entity_id, action, detail) VALUES (?,?,?,?,?,?)"
    ins_int = ("INSERT INTO interactions(contact_id, at, channel, direction, summary, outcome) VALUES (?,?,?,?,?,?)")
    for cid, stage in con.execute("SELECT id, stage FROM contacts ORDER BY id").fetchall():
        path = ["identified", "contacted", "dormant"] if stage == "dormant" else CONTACT_PATH[: CONTACT_PATH.index(stage) + 1]
        cold = stage in ("contacted", "replied", "call_booked", "call_done", "referral_asked") and cid % 3 == 0
        if cid in CONTACT_FRESH_HOURS:
            last = ago(hours=CONTACT_FRESH_HOURS[cid])
        elif cold:
            last = ago(days=rng.uniform(12, 28))
        else:
            last = ago(days=rng.uniform(0.4, 8))
        if cid == 22:  # contacted stage, never touched: shows up as "never" in going-cold
            last = ago(days=15)
        times, t = [], last
        for st in reversed(path):
            times.append(t)
            t = t - dt.timedelta(days=CONTACT_DWELL.get(st, 3.0) * rng.uniform(0.5, 1.5))
        times.reverse()
        created = times[0] - dt.timedelta(days=rng.uniform(0.2, 2))
        con.execute("UPDATE events SET at=?, detail=json_set(detail, '$.stage', 'identified') WHERE entity='contact' "
                    "AND action='create' AND entity_id=?", (_fmt(created), cid))
        touches = []
        for (prev, st), at in zip(zip(path, path[1:], strict=False), times[1:], strict=False):
            con.execute(ins_event, (_fmt(at), "career-network", "contact", cid, "update", json.dumps({"stage": [prev, st]})))
            ch = rng.choice(["email", "linkedin"])
            if st == "contacted":
                touches.append((at, ch, "out", "Sent intro message"))
            elif st == "replied":
                touches.append((at, ch, "in", "Replied: happy to chat"))
            elif st == "call_booked":
                touches.append((at, "email", "out", "Proposed times for a call"))
            elif st == "call_done":
                touches.append((at, "call", "out", "Call held; notes saved"))
            elif st == "referral_asked":
                touches.append((at, "email", "out", "Asked for a referral"))
            elif st == "referred":
                touches.append((at, "email", "in", "Referral submitted"))
        if stage == "contacted" and not cold and touches and (now - touches[0][0]).days >= 3:
            touches.append((touches[0][0] + dt.timedelta(days=2.5), touches[0][1], "out", "Follow-up nudge"))
        if cid in NO_INTERACTIONS or cid == 22:
            touches = []
        for at, ch, direction, summary in touches:
            iid = con.execute(ins_int, (cid, _fmt(at), ch, direction, summary, None)).lastrowid
            con.execute(ins_event, (_fmt(at), "career-network", "interaction", iid, "create",
                                    json.dumps({"contact_id": cid, "channel": ch, "direction": direction})))
        lt = _fmt(max(t_[0] for t_ in touches)) if touches else None
        con.execute("UPDATE contacts SET created_at=?, updated_at=?, last_touch_at=? WHERE id=?",
                    (_fmt(created), _fmt(times[-1]), lt, cid))


def make_kanban(path: Path, *, extra: bool = False, history: bool = False) -> None:
    """Fixture Hermes kanban.db subset in DELETE journal mode (like the production snapshot)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    now = int(time.time())
    c = sqlite3.connect(tmp)
    c.executescript("""
    CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT, assignee TEXT, status TEXT NOT NULL,
      priority INTEGER DEFAULT 0, created_by TEXT, created_at INTEGER NOT NULL, started_at INTEGER, completed_at INTEGER,
      result TEXT, current_run_id INTEGER, block_kind TEXT, last_failure_error TEXT, consecutive_failures INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE task_links (parent_id TEXT NOT NULL, child_id TEXT NOT NULL, PRIMARY KEY (parent_id, child_id));
    CREATE TABLE task_comments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, author TEXT NOT NULL, body TEXT NOT NULL, created_at INTEGER NOT NULL);
    CREATE TABLE task_events (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, run_id INTEGER, kind TEXT NOT NULL, payload TEXT, created_at INTEGER NOT NULL);
    CREATE TABLE task_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, profile TEXT, status TEXT NOT NULL,
      started_at INTEGER NOT NULL, ended_at INTEGER, outcome TEXT, summary TEXT, error TEXT);
    CREATE TABLE task_attachments (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, filename TEXT NOT NULL, stored_path TEXT NOT NULL, content_type TEXT, size INTEGER NOT NULL DEFAULT 0, uploaded_by TEXT, created_at INTEGER NOT NULL);
    """)
    rows = [("t1", "Scan Greenhouse boards", "Poll the tier-1 boards", "career-scout", "running", now - 7200, now - 240, None, 1, None, None),
            ("t2", "Draft intro to Ada", "Warm intro via alumni", "career-network", "todo", now - 3600, None, None, None, None, None),
            ("t3", "Tailor resume for Shopify", "Needs the portfolio link", "career-apps", "blocked", now - 90000, now - 80000, None, None, "human", "Waiting for portfolio URL"),
            ("t4", "Weekly portfolio review", "Review repos", "career-portfolio", "done", now - 5000, now - 4000, now - 600, None, None, None),
            ("t5", "Prep Cloudflare system design", "Mock questions", "career-interview", "todo", now - 1000, None, None, None, None, None),
            ("t6", "Plan the week", "Exec planning", "career-exec", "running", now - 900, now - 300, None, 2, None, None)]
    for r in rows:
        c.execute("INSERT INTO tasks (id,title,body,assignee,status,created_at,started_at,completed_at,current_run_id,block_kind,last_failure_error) VALUES (?,?,?,?,?,?,?,?,?,?,?)", r)
    c.execute("INSERT INTO task_runs (task_id,profile,status,started_at) VALUES ('t1','career-scout','running',?)", (now - 240,))
    c.execute("INSERT INTO task_runs (task_id,profile,status,started_at) VALUES ('t6','career-exec','running',?)", (now - 300,))
    c.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,summary) VALUES ('t4','career-portfolio','done',?,?,'completed','Reviewed 3 repos')", (now - 4000, now - 600))
    c.execute("INSERT INTO task_comments (task_id,author,body,created_at) VALUES ('t3','career-apps','Blocked: need a portfolio URL from the operator',?)", (now - 70000,))
    c.execute("INSERT INTO task_comments (task_id,author,body,created_at) VALUES ('t1','career-scout','Found 4 new postings so far',?)", (now - 100,))
    c.execute("INSERT INTO task_attachments (task_id,filename,stored_path,content_type,size,uploaded_by,created_at) VALUES ('t4','review.md','/x/review.md','text/markdown',1234,'career-portfolio',?)", (now - 600,))
    c.execute("INSERT INTO task_links VALUES ('t6','t2')")
    for tid, kind in (("t1", "created"), ("t1", "claimed"), ("t3", "blocked"), ("t4", "completed")):
        c.execute("INSERT INTO task_events (task_id,kind,created_at) VALUES (?,?,?)", (tid, kind, now - 500))
    if extra:
        c.execute("INSERT INTO task_events (task_id,kind,created_at) VALUES ('t2','promoted',?)", (now,))
    if history:
        _kanban_history(c, now)
    c.commit()
    c.close()
    os.replace(tmp, path)


LANE_TASKS = {  # profile -> (done count, title templates)
    "career-scout": (12, ["Scan {co} careers board", "Refresh {co} postings", "Score new {co} roles for fit"]),
    "career-network": (9, ["Draft intro to {p}", "Log reply from {p}", "Find alumni at {co}"]),
    "career-apps": (8, ["Tailor resume for {co}", "Build application package for {co}", "Proofread {co} cover letter"]),
    "career-portfolio": (4, ["Review repo: {repo}", "Polish README for {repo}"]),
    "career-interview": (3, ["Prep {co} system design", "Mock behavioral round: {co}"]),
    "career-exec": (7, ["Plan the week", "Triage approvals", "Daily digest", "Rebalance priorities"]),
}


def _kanban_history(c: sqlite3.Connection, now: int) -> None:
    """DEV ONLY: two weeks of done/failed/blocked/queued cards across all six lanes (ids h1..)."""
    import random

    rng = random.Random(11)
    cos = [x[0] for x in COMPANIES]
    ppl = [p[0].split()[0] for p in PEOPLE]
    repos = ["hermes-infra", "careerdb", "kv-store", "ray-tracer"]
    n = 0

    def task(profile, title, status, created, started=None, completed=None, block=None, err=None, fails=0):
        nonlocal n
        n += 1
        tid = f"h{n}"
        c.execute("INSERT INTO tasks (id,title,body,assignee,status,created_at,started_at,completed_at,block_kind,"
                  "last_failure_error,consecutive_failures,created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (tid, title, "Demo card", profile, status, created, started, completed, block, err, fails, "career-exec"))
        return tid

    def run(tid, profile, status, started, ended, error=None):
        c.execute("INSERT INTO task_runs (task_id,profile,status,started_at,ended_at,outcome,summary,error) "
                  "VALUES (?,?,?,?,?,?,?,?)", (tid, profile, status, started, ended,
                                               "completed" if status == "done" else status, "Demo run", error))

    for profile, (cnt, tpls) in LANE_TASKS.items():
        for k in range(cnt):
            age_days = rng.uniform(0.2, 6.8) if k % 3 else rng.uniform(7.2, 13.5)  # ~2/3 this week, 1/3 last week
            done = int(now - age_days * 86400)
            title = rng.choice(tpls).format(co=rng.choice(cos), p=rng.choice(ppl), repo=rng.choice(repos))
            tid = task(profile, title, "done", done - 5400, done - 3600, done)
            run(tid, profile, "done", done - 3600, done)
            if profile == "career-scout" and k in (2, 5, 8):  # a failed attempt before the successful one
                run(tid, profile, "failed", done - 9000, done - 8400, "HTTP 429 rate limited by board API")
    # failed runs elsewhere + stuck / blocked / queued cards (these drive "stuck items" and signals)
    t = task("career-apps", "Tailor resume for Cloudflare", "todo", now - 3 * 86400, fails=2, err="LLM quota exhausted")
    run(t, "career-apps", "failed", now - 2 * 86400, now - 2 * 86400 + 300, "LLM quota exhausted")
    t = task("career-network", "Draft intro to Ruth", "todo", now - 5 * 86400)
    t = task("career-network", "Send follow-up to Joan", "blocked", now - 8 * 3600, now - 7 * 3600, None, "human",
             "Need the operator to confirm tone")
    c.execute("INSERT INTO task_events (task_id,kind,created_at) VALUES (?,?,?)", (t, "blocked", now - 3 * 3600))
    t = task("career-apps", "Package for Shopify ML Intern", "blocked", now - 3 * 86400, now - 2 * 86400, None, "human",
             "Need transcript upload")
    c.execute("INSERT INTO task_events (task_id,kind,created_at) VALUES (?,?,?)", (t, "blocked", now - 2 * 86400))
    t = task("career-portfolio", "Rebuild portfolio site", "running", now - 10 * 3600, now - 9 * 3600)
    run(t, "career-portfolio", "running", now - 9 * 3600, None)
    t = task("career-interview", "Prep Stripe Fraud ML interview", "todo", now - 4 * 86400)
    t = task("career-scout", "Scan Ramp careers board", "todo", now - 2 * 3600)
    run(t, "career-scout", "failed", now - 90 * 60, now - 85 * 60, "Connection reset by peer")


def make_hermes_home(home: Path) -> None:
    for prof in ("career-exec", "career-scout", "career-network", "career-apps"):
        d = home / "profiles" / prof / "cron"
        d.mkdir(parents=True, exist_ok=True)
        (d / "jobs.json").write_text(json.dumps({"jobs": [
            {"id": f"{prof}-1", "name": f"{prof} daily", "schedule_display": "every day 07:00", "enabled": True,
             "last_run_at": int(time.time()) - 3600, "last_status": "ok" if prof != "career-scout" else "error",
             "last_error": None if prof != "career-scout" else "rate limited", "next_run_at": int(time.time()) + 3600,
             "failure_streak": 0 if prof != "career-scout" else 2, "paused_at": None}], "updated_at": 0}))
    st = home / "company" / "state"
    st.mkdir(parents=True, exist_ok=True)
    (st / "quota-governor.json").write_text('{"level": 1, "pinned": null}')


def seed_scale(dir_: Path, n: int, seed: int = 11) -> None:
    """Dev-only perf data: bulk-insert n synthetic contacts and n//2 companies straight into the TEMP career.db
    (one transaction; the CLI is far too slow per row). Called only from main() when CAREEROPS_DEV_SCALE is set."""
    import random

    rng = random.Random(seed)
    all_domains = os.environ.get("CAREEROPS_DEV_SCALE_DOMAINS") == "all"   # perf variant: every company has a domain, some emails match one
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    first = ["Aiko", "Bruno", "Chidi", "Dara", "Elena", "Farid", "Greta", "Hiro", "Ines", "Jamal", "Keiko", "Luca", "Mei",
             "Nadia", "Omar", "Priya", "Quinn", "Rosa", "Sven", "Tariq", "Uma", "Viktor", "Wen", "Ximena", "Yusuf", "Zoe"]
    last = ["Okafor", "Lindqvist", "Tanaka", "Moreau", "Haddad", "Kowalski", "Singh", "Alvarez", "Nguyen", "Bergstrom",
            "Papadopoulos", "Oyelaran", "Fitzgerald", "Yamamoto", "Castellanos", "Abdelrahman-Featherstonehaugh"]
    titles = ["Software Engineer", "Senior Staff Machine Learning Engineer", "Engineering Manager", "Technical Recruiter",
              "University Recruiting Lead", "Professor of Computer Science", "Director of Platform Infrastructure",
              "Site Reliability Engineer", "Founder and CEO", "Principal Security Researcher, Applied Cryptography Group"]
    types = ["alumni", "recruiter", "engineer", "hiring_manager", "professor", "hr", "other"]
    stages = ["identified"] * 4 + ["contacted"] * 3 + ["replied", "call_booked", "call_done", "referral_asked", "referred", "dormant"]
    warmths = ["cold"] * 3 + ["warm"] * 2 + ["hot"]
    tagpool = ["alumni", "ml", "infra", "recruiter", "manager", "academic", "security", "systems", "linkedin-import", "queens"]
    words = ["Acme", "Vertex", "Northwind", "Lumen", "Orbital", "Quanta", "Helix", "Brightpath", "Stonebridge", "Nimbus", "Cobalt"]
    sufx = ["Labs", "Systems", "Robotics", "Analytics", "Health", "Capital", "Cloud", "Security", "Networks", "AI"]
    fmt = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    con = sqlite3.connect(dir_ / "career.db")
    try:
        with con:
            ids = []
            for i in range(max(n // 2, 1)):
                name = f"{rng.choice(words)} {rng.choice(sufx)} {i}"
                t = fmt(now - dt.timedelta(days=rng.uniform(0, 300)))
                cur = con.execute(
                    "INSERT INTO companies(name,domain,tier,notes,created_at,updated_at,target_status,priority,industry,location,tags) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (name, f"co{i}.example.com" if (all_domains or i % 10 == 0) else None, rng.choice("123"), "Synthetic perf-seed company. " * rng.choice([1, 1, 8]), t, t,
                     rng.choice([None, None, "researching", "targeting", "applying", "paused"]), rng.choice([None, 1, 2, 3]),
                     rng.choice(["Fintech", "Developer tools", "Health", "Security", "Infrastructure"]),
                     rng.choice(["Toronto", "Waterloo", "Remote", "San Francisco, CA"]), ",".join(rng.sample(tagpool, 2))))
                ids.append(cur.lastrowid)
            for i in range(n):
                nm = f"{rng.choice(first)} {rng.choice(last)}"
                t = fmt(now - dt.timedelta(days=rng.uniform(0, 400)))
                touch = fmt(now - dt.timedelta(days=rng.uniform(0, 120))) if rng.random() < 0.6 else None
                nad = (now + dt.timedelta(days=rng.randint(-10, 20))).strftime("%Y-%m-%d") if rng.random() < 0.3 else None
                con.execute(
                    "INSERT INTO contacts(name,title,company_id,team,type,school,location,email,linkedin_url,how_found,warmth,stage,"
                    "last_touch_at,next_action,next_action_date,tags,notes,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (nm, rng.choice(titles), rng.choice(ids) if rng.random() < 0.9 else None, rng.choice([None, "Platform", "Growth"]),
                     rng.choice(types), rng.choice([None, "Queen's", "Waterloo", "MIT"]), rng.choice(["Toronto", "Kingston, ON", None]),
                     (f"p{i}@co{rng.randrange(len(ids))}.example.com" if all_domains and rng.random() < 0.2 else f"p{i}@example.com") if rng.random() < 0.3 else None, f"https://www.linkedin.com/in/perf-{i}", "linkedin-import", rng.choice(warmths),
                     rng.choice(stages), touch, rng.choice(["Follow up on intro", "Send thank-you note", None]), nad,
                     ",".join(rng.sample(tagpool, rng.randint(0, 3))), "Synthetic note. " * rng.choice([1, 2, 20]), t, t))
    finally:
        con.close()


def main() -> None:
    if os.environ.get("CAREEROPS_DEV") != "1":
        sys.exit("careerops-dev refuses to run unless CAREEROPS_DEV=1 (it disables the Tailscale login check).")
    import uvicorn

    host, port = "127.0.0.1", int(os.environ.get("CAREEROPS_DEV_PORT", "8787"))
    root = Path(tempfile.mkdtemp(prefix="careerops-dev-"))
    os.environ["CAREEROPS_CAREERDB_DIR"] = str(root / "db")
    os.environ["CAREEROPS_KANBAN_DB"] = str(root / "kanban.db")
    os.environ["CAREEROPS_HERMES_HOME"] = str(root / "home")
    os.environ.setdefault("CAREEROPS_CAREERDB_BIN", DEFAULT_BIN)
    os.environ["CAREEROPS_ALLOWED_HOSTS"] = f"localhost,127.0.0.1"  # noqa: F541
    os.environ.setdefault("CAREEROPS_ALLOWED_LOGINS", os.environ.get("CAREEROPS_DEV_LOGIN", "dev@example.com"))
    seed_career(root / "db", os.environ["CAREEROPS_CAREERDB_BIN"])
    seed_demo_gaps(root / "db", os.environ["CAREEROPS_CAREERDB_BIN"])
    if os.environ.get("CAREEROPS_DEV_SCALE"):
        seed_scale(root / "db", int(os.environ["CAREEROPS_DEV_SCALE"]))
    make_kanban(root / "kanban.db", history=True)
    make_hermes_home(root / "home")
    print(f"careerops-dev: demo data in {root}\n  http://{host}:{port}/", flush=True)
    from .app import create_app
    from .settings import Settings
    uvicorn.run(create_app(Settings()), host=host, port=port, loop="uvloop", http="httptools", log_level="info")
