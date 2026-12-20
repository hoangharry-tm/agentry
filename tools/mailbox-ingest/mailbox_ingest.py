#!/usr/bin/env python3
"""No-LLM IMAP poller for the dedicated job-mail Gmail account (stdlib only).

Runs on the host as user `hermes` from a no-agent cron job. Read-only IMAP (BODY.PEEK, EXAMINE).
Two parsers: LinkedIn job-alert mails -> `careerdb job add`; ATS verification mails -> verification.jsonl.
All mail content is untrusted: never rendered or followed, control chars stripped, lengths capped, no full
bodies stored. Never prints the password. Prints only actionable alerts (empty stdout = silent tick).
"""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import email.utils
import fcntl
import hashlib
import imaplib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("MAILBOX_CONFIG", HERE / "config.json"))
BASE = Path(os.environ.get("MAILBOX_BASE", "/home/hermes/shared/career"))
STATE_DIR = BASE / "ingest"
STATE_FILE = STATE_DIR / "mailbox-state.json"
INBOX_DIR = BASE / "inbox"
VERIFY_FILE = INBOX_DIR / "verification.jsonl"
IMAP_HOST = os.environ.get("JOBMAIL_IMAP_HOST", "imap.gmail.com")
IMAP_PORT = 993
MAX_MSG_BYTES = 2 * 1024 * 1024
LOOKBACK_DAYS = 7
KEEP = dt.timedelta(hours=24)
ALERT_THROTTLE = dt.timedelta(hours=6)
FAIL_ALERT_AFTER = 5  # consecutive failed runs before a transient error alerts

_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩﻿]")


def clean(s, n: int) -> str:
    s = _CTRL.sub(" ", str(s or ""))
    return re.sub(r"\s+", " ", s).strip()[:n]


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text())


# --------------------------------------------------------------------------- domains / authenticity

def domain_of(addr: str) -> str:
    _, a = email.utils.parseaddr(addr or "")
    return a.rsplit("@", 1)[-1].lower().strip(".") if "@" in a else ""


def match_entry(domain: str, entries) -> str | None:
    domain = (domain or "").lower().strip(".")
    for e in entries:
        e = e.lower()
        if domain == e or domain.endswith("." + e):
            return e
    return None


def dkim_pass_domains(msg) -> set[str]:
    """Domains with dkim=pass in the TOPMOST Authentication-Results header, which must be added by Google's
    receiving server (lower ones can be forged by the sender). Returns empty set otherwise."""
    headers = msg.get_all("Authentication-Results") or []
    if not headers:
        return set()
    top = " ".join(str(headers[0]).split())
    if not re.match(r"(?i)mx\.google\.com\s*;", top):
        return set()
    out = set()
    for clause in top.split(";"):
        if not re.match(r"(?i)\s*dkim=pass\b", clause):
            continue
        for m in re.finditer(r"(?i)header\.(?:d|i)=@?([A-Za-z0-9.\-]+)", clause):
            out.add(m.group(1).lower().strip("."))
    return out


def authentic(msg, entries) -> tuple[str | None, str]:
    """(allowlist entry, from_domain) if From matches an entry and a DKIM-pass domain matches the same entry."""
    fd = domain_of(str(msg.get("From", "")))
    entry = match_entry(fd, entries)
    if not entry:
        return None, fd
    if any(match_entry(d, [entry]) for d in dkim_pass_domains(msg)):
        return entry, fd
    return None, fd


# --------------------------------------------------------------------------- body extraction

class _Html(HTMLParser):
    """Collects visible text chunks and anchors in document order. Never fetches or renders anything."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.events: list[tuple[str, str, str]] = []  # ("text", chunk, "") | ("a", href, text)
        self._skip = 0
        self._href = None
        self._atext: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._atext = []

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            self.events.append(("a", self._href, clean(" ".join(self._atext), 200)))
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        t = clean(data, 400)
        if not t:
            return
        if self._href is not None:
            self._atext.append(t)
        else:
            self.events.append(("text", t, ""))


def body_parts(msg) -> tuple[str, str]:
    """(html, plain) text of the first text/html and text/plain parts; capped, never rendered."""
    html = plain = ""
    for part in msg.walk():
        ct = part.get_content_type()
        if ct not in ("text/html", "text/plain"):
            continue
        try:
            text = part.get_content()
        except Exception:
            continue
        if ct == "text/html" and not html:
            html = text[:600_000]
        elif ct == "text/plain" and not plain:
            plain = text[:200_000]
    return html, plain


# --------------------------------------------------------------------------- LinkedIn alerts

JOB_ID = re.compile(r"/(?:comm/)?jobs/view/(?:[^/?#]*?-)?(\d{6,15})(?:[/?#]|$)")
GENERIC = re.compile(r"(?i)^(view job|view jobs?|apply|easy apply|see all jobs|see more jobs|apply now|"
                     r"be an early applicant|actively (recruiting|hiring)|new|promoted|"
                     r"\d+ (school alumni|connections?).*|.*applicants?.*|\$.*|view all.*)$")


def linkedin_jobs(html: str) -> list[dict]:
    p = _Html()
    p.feed(html)
    jobs: dict[str, dict] = {}
    order: list[str] = []
    cur = None
    for kind, a, b in p.events:
        if kind == "a":
            sp = urlsplit(a)
            m = JOB_ID.search(sp.path) if sp.scheme == "https" and (sp.hostname or "").lower().endswith("linkedin.com") else None
            if m:
                jid = m.group(1)
                if jid not in jobs:
                    jobs[jid] = {"id": jid, "title": "", "chunks": []}
                    order.append(jid)
                cur = jobs[jid]
                if b and not cur["title"] and not GENERIC.match(b):
                    cur["title"] = b
        elif cur is not None and cur["title"] and len(cur["chunks"]) < 4 and not GENERIC.match(a):
            cur["chunks"].append(a)
    out = []
    for jid in order:
        j = jobs[jid]
        if not j["title"]:
            continue
        company = location = ""
        chunks = j["chunks"]
        joined = next((c for c in chunks if " · " in c), None)
        if joined:
            company, _, location = joined.partition(" · ")
        elif len(chunks) >= 2:
            company, location = chunks[0], chunks[1]
        elif len(chunks) == 1:
            company = chunks[0]
        company, location = clean(company, 120), clean(location, 120)
        if not company:
            continue
        out.append({"id": jid, "title": clean(j["title"], 160), "company": company, "location": location,
                    "url": f"https://www.linkedin.com/jobs/view/{jid}/"})
    return out


def _has(text: str, words) -> bool:
    t = text.lower()
    return any(re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", t) for w in words)


def in_scope(job: dict, scope: dict) -> bool:
    title, loc = job["title"], job["location"]
    return (_has(title, scope["title_must_match_level"]) and _has(title, scope["title_must_match_domain"])
            and not _has(title, scope["title_exclude"])
            and any(w in loc.lower() for w in scope["location_must_match"]))


# --------------------------------------------------------------------------- verification mails

KEYWORDS = re.compile(r"(?i)verif|confirm|activate|one[- ]time|passcode|security code|sign[- ]?up|registration|\bcode\b")
CODE_RES = [
    re.compile(r"(?i)\b(?:code|otp|passcode|pin|password)\b[^0-9A-Za-z]{0,12}(?:(?:is|:)\b[^0-9A-Za-z]{0,12})?(\d{3}[ -]?\d{3,5})\b"),
    re.compile(r"(?i)\b(\d{4,8})\s+is\s+your\b"),
    re.compile(r"(?i)\b(?:code|passcode)\b[^0-9A-Za-z]{0,12}(?:(?:is|:)\b[^0-9A-Za-z]{0,12})?([A-Z0-9]{6,8})\b"),
]
LINK_HINT = re.compile(r"(?i)verif|confirm|activate|validate|registration|signup|sign-up|account")


def verification_records(msg, entry: str, from_domain: str, hosts) -> list[dict]:
    subject = clean(msg.get("Subject", ""), 300)
    html, plain = body_parts(msg)
    links: list[tuple[str, str]] = []
    if html:
        p = _Html()
        p.feed(html)
        text = " ".join(e[1] if e[0] == "text" else e[2] for e in p.events)
        links += [(e[1], e[2]) for e in p.events if e[0] == "a"]
    else:
        text = clean(plain, 20000)
    if plain:
        links += [(u, "") for u in re.findall(r"https://[^\s<>\"')\]]+", plain[:20000])]
    haystack = f"{subject} {text[:5000]}"
    if not KEYWORDS.search(haystack):
        return []
    received = received_at(msg)
    base = {"received_at": received, "sender_domain": from_domain, "subject_snippet": clean(subject, 80)}
    recs = []
    for rx in CODE_RES:
        m = rx.search(haystack)
        if m and (re.search(r"\d", m.group(1))):
            val = re.sub(r"[ -]", "", m.group(1))
            if 4 <= len(val) <= 8:
                recs.append({**base, "kind": "code", "value": val})
                break
    for href, atext in links:
        href = (href or "").strip()
        sp = urlsplit(href)
        if sp.scheme != "https" or not sp.hostname or not match_entry(sp.hostname, hosts):
            continue
        if LINK_HINT.search(href) or LINK_HINT.search(atext or ""):
            recs.append({**base, "kind": "link", "value": clean(href, 500).replace(" ", "")})
            break
    return recs


def received_at(msg) -> str:
    t = now()
    try:
        d = email.utils.parsedate_to_datetime(str(msg.get("Date", "")))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        d = d.astimezone(dt.timezone.utc)
        if t - dt.timedelta(hours=48) <= d <= t + dt.timedelta(hours=1):
            t = d
    except Exception:
        pass
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def update_verification(new: list[dict], path: Path = None) -> int:
    path = path or VERIFY_FILE
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    cutoff = (now() - KEEP).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and str(r.get("received_at", "")) >= cutoff:
                rows.append(r)
    seen = {(r.get("sender_domain"), r.get("kind"), r.get("value")) for r in rows}
    added = 0
    for r in new:
        k = (r["sender_domain"], r["kind"], r["value"])
        if r["received_at"] >= cutoff and k not in seen:
            rows.append(r)
            seen.add(k)
            added += 1
    atomic_write(path, "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in rows))
    return added


# --------------------------------------------------------------------------- state / io

def atomic_write(path: Path, data: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(data)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load_state() -> dict:
    try:
        s = json.loads(STATE_FILE.read_text())
        return s if isinstance(s, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(s: dict) -> None:
    atomic_write(STATE_FILE, json.dumps(s))


def add_job(job: dict) -> bool:
    exe = os.environ.get("CAREERDB_BIN") or shutil.which("careerdb") or "/usr/local/bin/careerdb"
    cmd = [exe, "job", "add", "--actor", "job-mail", "--json", "--source", "linkedin-alert",
           f"--company={job['company']}", f"--title={job['title']}", f"--url={job['url']}",
           f"--ats-job-id=li-{job['id']}",
           "--notes=LinkedIn alert — find the company ATS link"]
    if job["location"]:
        cmd.append(f"--location={job['location']}")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    return r.returncode == 0


# --------------------------------------------------------------------------- main loop

def process_message(msg, cfg: dict) -> tuple[list[dict], list[dict], bool]:
    """Returns (jobs_to_add, verification_records, db_ok_needed). Pure: no I/O."""
    jobs: list[dict] = []
    recs: list[dict] = []
    entry, fd = authentic(msg, cfg["linkedin_domains"])
    if entry:
        html, _ = body_parts(msg)
        jobs = [j for j in linkedin_jobs(html) if in_scope(j, cfg["scope"])] if html else []
        return jobs, recs, True
    entry, fd = authentic(msg, cfg["verification_sender_domains"])
    if entry:
        recs = verification_records(msg, entry, fd, cfg["verification_sender_domains"])
    return jobs, recs, False


def fetch_raw(imap, uid: int) -> bytes | None:
    typ, data = imap.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{MAX_MSG_BYTES}>)")
    if typ != "OK":
        return None
    for item in data or []:
        if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], (bytes, bytearray)):
            return bytes(item[1])
    return None


def poll(imap, cfg: dict, state: dict) -> dict:
    """One poll with an already-logged-in IMAP object. Returns summary counts; mutates state."""
    typ, _ = imap.select("INBOX", readonly=True)
    if typ != "OK":
        raise RuntimeError("select failed")
    try:
        uv = int(imap.response("UIDVALIDITY")[1][0])
    except Exception:
        uv = 0
    if state.get("uidvalidity") != uv:
        state["uidvalidity"] = uv
        state["last_uid"] = 0
    last = int(state.get("last_uid", 0))
    since = (now() - dt.timedelta(days=LOOKBACK_DAYS)).strftime("%d-%b-%Y")
    typ, data = imap.uid("SEARCH", None, "SINCE", since)
    uids = sorted(int(x) for x in (data[0] or b"").split() if int(x) > last) if typ == "OK" else []
    summary = {"jobs_added": 0, "jobs_dup_or_skipped": 0, "verif": 0, "errors": []}
    for uid in uids[:200]:
        raw = fetch_raw(imap, uid)
        if raw is None:
            state["last_uid"] = uid
            continue
        try:
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            jobs, recs, _ = process_message(msg, cfg)
        except Exception:
            summary["errors"].append("parse")
            state["last_uid"] = uid
            continue
        for j in jobs:
            if add_job(j):
                summary["jobs_added"] += 1
            else:
                summary["errors"].append("careerdb")
                return summary  # do not advance past this message; retry next tick
        if recs:
            summary["verif"] += update_verification(recs)
        state["last_uid"] = uid
    # prune even when nothing new arrived
    if VERIFY_FILE.exists():
        update_verification([])
    return summary


def read_env_file(path: Path, names=("JOBMAIL_IMAP_USER", "JOBMAIL_IMAP_APP_PASSWORD")) -> dict:
    """Read ONLY the named keys from a dotenv file. Used so the secret never has to be declared in
    terminal.env_passthrough (which would also forward it into the agent's sandbox terminal)."""
    out = {}
    try:
        for line in path.read_text().splitlines():
            k, sep, v = line.strip().partition("=")
            k = k.removeprefix("export ").strip()
            if sep and k in names:
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                out[k] = v.replace(" ", "")  # Google shows app passwords in 4-char groups
    except OSError:
        pass
    return out


def credentials() -> tuple[str, str]:
    env = {k: os.environ[k] for k in ("JOBMAIL_IMAP_USER", "JOBMAIL_IMAP_APP_PASSWORD") if os.environ.get(k)}
    if len(env) < 2:
        home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
        cands = [Path(os.environ["MAILBOX_ENV_FILE"])] if os.environ.get("MAILBOX_ENV_FILE") else [
            home / ".env", Path.home() / ".hermes/profiles/career-scout/.env"]
        for c in cands:
            env = {**read_env_file(c), **env}
            if len(env) == 2:
                break
    return env.get("JOBMAIL_IMAP_USER", ""), env.get("JOBMAIL_IMAP_APP_PASSWORD", "").replace(" ", "")


def main() -> int:
    user, pw = credentials()
    if not user or not pw:
        print("mailbox-ingest: JOBMAIL_IMAP_USER / JOBMAIL_IMAP_APP_PASSWORD missing from the career-scout .env "
              "(see docs/mailbox.md). Poller idle.")
        return 0
    old = os.umask(0o077)
    try:
        STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = open(STATE_DIR / ".lock", "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0  # previous run still going
        state = load_state()
        problem = None
        try:
            cfg = load_config()
            ctx = ssl.create_default_context()
            imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=ctx, timeout=30)
            try:
                imap.login(user, pw)
                s = poll(imap, cfg, state)
            finally:
                try:
                    imap.logout()
                except Exception:
                    pass
            if "careerdb" in s["errors"]:
                problem = "careerdb job add failed (is careerdb installed on the host? CAREERDB_BIN)"
        except imaplib.IMAP4.error:
            problem = "IMAP login/protocol error (app password revoked or wrong?)"
        except (OSError, ssl.SSLError):
            problem = "IMAP connection error"
        except Exception as e:  # fail closed, never echo content
            problem = f"unexpected error ({type(e).__name__})"
        if problem:
            state["fails"] = int(state.get("fails", 0)) + 1
            last = state.get("alerted_at")
            due = not last or now() - dt.datetime.fromisoformat(last) > ALERT_THROTTLE
            persistent = "login" in problem or "careerdb" in problem or "unexpected" in problem
            if due and (persistent or state["fails"] >= FAIL_ALERT_AFTER):
                state["alerted_at"] = now().isoformat()
                print(f"mailbox-ingest: {problem}; {state['fails']} consecutive failed runs.")
        else:
            state["fails"] = 0
            state.pop("alerted_at", None)
        save_state(state)
        return 0
    finally:
        os.umask(old)


if __name__ == "__main__":
    sys.exit(main())
