#!/usr/bin/env python3
"""careerdb - small stdlib-only CLI over one shared SQLite DB for the Hermes career agents.

Agents call this instead of writing raw SQL. All writes are validated, never delete rows,
and are recorded in the append-only `events` table. See README.md.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import io
import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
DEFAULT_DIR = "/home/hermes/shared/career/db"
DB_NAME = "career.db"

TABLES = ["companies", "jobs", "contacts", "interactions", "drafts", "job_contacts", "contact_links", "form_snapshots", "events"]
OPEN_JOB_STATUSES_EXCLUDED_FROM_DEADLINES = ("applied", "interviewing", "offer", "rejected", "closed", "skipped")


# Hard cap on `ready_to_submit` transitions per trailing 24h: the agent-produced step (code-enforced twin of the
# job-apply skill's "8 per day" rule). `applied` is human-confirmed and deliberately uncapped.
DAILY_READY_CAP = 8


class CareerError(Exception):
    """A user-correctable error. The message must say how to fix the command."""


# --------------------------------------------------------------------------- validation

class Enum:
    def __init__(self, label: str, choices: list[str], clear: tuple[str, ...] = ()):
        # clear: inputs that clear a nullable column ("" or e.g. "none"); NOT NULL enums leave it empty
        self.label, self.choices, self.clear = label, choices, clear

    def __call__(self, raw: str) -> str | None:
        value = raw.strip().lower().replace("-", "_").replace(" ", "_")
        if value in self.clear:
            return None
        if value not in self.choices:
            raise CareerError(f"invalid {self.label} '{raw}'. Allowed values: {', '.join(self.choices)}")
        return value


ATS_TYPE = Enum("ats_type", ["greenhouse", "lever", "ashby", "workday", "other"], clear=("",))
REMOTE = Enum("remote", ["remote", "hybrid", "onsite", "unknown"])
JOB_STATUS = Enum("job status", ["new", "shortlisted", "apply", "package_ready", "ready_to_submit", "awaiting_approval", "applied",
                                 "needs_manual", "interviewing", "offer", "rejected", "closed", "skipped"])
CONTACT_TYPE = Enum("contact type", ["alumni", "recruiter", "hr", "hiring_manager", "engineer", "professor", "other"])
WARMTH = Enum("warmth", ["cold", "warm", "hot"])
STAGE = Enum("stage", ["identified", "contacted", "replied", "call_booked", "call_done", "referral_asked",
                       "referred", "dormant"])
CHANNEL = Enum("channel", ["email", "call", "linkedin", "coffee_chat", "event", "other"])
DIRECTION = Enum("direction", ["out", "in"])
DRAFT_KIND = Enum("draft kind", ["email", "linkedin", "thank_you", "other"])
DRAFT_STATUS = Enum("draft status", ["draft", "approved", "sent", "discarded"])
TARGET_STATUS = Enum("target_status", ["researching", "targeting", "applying", "interviewing", "paused", "not_a_fit"],
                     clear=("", "none", "untriaged"))


def text(raw: str) -> str | None:
    return raw.strip() or None  # empty string clears the field


def url(raw: str) -> str | None:
    raw = raw.strip()
    if raw and not re.match(r"https?://\S+$", raw):
        raise CareerError(f"invalid url '{raw}'. It must start with http:// or https:// and contain no spaces")
    return raw or None


def date(raw: str) -> str | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        return dt.date.fromisoformat(raw).isoformat()
    except ValueError:
        raise CareerError(f"invalid date '{raw}'. Use YYYY-MM-DD, e.g. 2026-12-31") from None


def datetime_(raw: str) -> str | None:
    raw = raw.strip()
    if not raw:
        return None
    try:
        dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise CareerError(f"invalid datetime '{raw}'. Use YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ") from None
    return raw


def score(raw: str) -> int | None:
    try:
        value = int(raw)
    except ValueError:
        raise CareerError(f"invalid fit score '{raw}'. Use a whole number from 0 to 100") from None
    if not 0 <= value <= 100:
        raise CareerError(f"invalid fit score {value}. Use a whole number from 0 to 100")
    return value


def boolean(raw: str) -> int:
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "y"):
        return 1
    if value in ("0", "false", "no", "n"):
        return 0
    raise CareerError(f"invalid boolean '{raw}'. Use true or false")


TAG_RE = re.compile(r"[a-z0-9][a-z0-9 ._+#/&-]{0,39}")


def tags(raw: str) -> str | None:
    parts = sorted({" ".join(t.split()).lower() for t in raw.split(",") if t.strip()})
    for t in parts:
        if not TAG_RE.fullmatch(t):
            raise CareerError(f"invalid tag '{t}'. Tags are 1-40 characters: letters, digits, space and . _ + # / & -")
    return ",".join(parts) or None


def priority(raw: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None
    if raw not in ("1", "2", "3"):
        raise CareerError(f"invalid priority '{raw}'. Use 1 (high), 2 or 3 (low)")
    return int(raw)


def cadence_days(raw: str) -> int | None:
    raw = raw.strip()
    if not raw:
        return None  # back to the default by warmth (hot 14, warm 30, cold 60)
    try:
        value = int(raw)
    except ValueError:
        raise CareerError(f"invalid keep-in-touch days '{raw}'. Use a whole number of days (0 = never remind)") from None
    if not 0 <= value <= 3650:
        raise CareerError(f"invalid keep-in-touch days {value}. Use 0 (never remind) to 3650")
    return value


def email(raw: str) -> str | None:
    raw = raw.strip().lower()
    if raw and not re.match(r"[^@\s]+@[^@\s]+\.[^@\s]+$", raw):
        raise CareerError(f"invalid email '{raw}'")
    return raw or None


# Field specs: column -> validator. The CLI flags are generated from these (--ats-type etc.).
COMPANY_FIELDS = {"domain": text, "ats_type": ATS_TYPE, "ats_slug": text, "careers_url": url,
                  "tier": text, "notes": text, "target_status": TARGET_STATUS, "priority": priority,
                  "industry": text, "location": text, "tags": tags, "why_interested": text}
JOB_FIELDS = {"title": text, "team": text, "location": text, "remote": REMOTE, "url": url, "source": text,
              "ats_job_id": text, "posted_at": date, "deadline": date, "season": text, "requirements": text,
              "fit_score": score, "fit_reason": text, "package_path": text, "applied_at": datetime_, "notes": text,
              "apply_url": url, "jd_text": text}
JD_MAX_CHARS = 100_000
CONTACT_FIELDS = {"name": text, "title": text, "team": text, "type": CONTACT_TYPE, "school": text,
                  "shared_ties": text, "location": text, "timezone": text, "email": email,
                  "email_verified": boolean, "linkedin_url": url, "source_url": url, "how_found": text,
                  "warmth": WARMTH, "stage": STAGE, "next_action": text, "next_action_date": date,
                  "tags": tags, "notes": text, "keep_in_touch_days": cadence_days}
NOT_NULL = {"title", "url", "name", "season"}  # clearing these with '' is an error


def collect(args: argparse.Namespace, fields: dict) -> dict:
    """Validated values for every field flag the caller actually passed."""
    out = {}
    for name, check in fields.items():
        raw = getattr(args, name, None)
        if raw is None:
            continue
        value = check(raw)
        if value is None and name in NOT_NULL:
            raise CareerError(f"--{name.replace('_', '-')} cannot be empty")
        out[name] = value
    return out


def add_field_flags(parser: argparse.ArgumentParser, fields: dict, skip: tuple = ()) -> None:
    for name, check in fields.items():
        if name in skip:
            continue
        help_ = f"one of: {', '.join(check.choices)}" if isinstance(check, Enum) else None
        parser.add_argument("--" + name.replace("_", "-"), dest=name, help=help_)


# --------------------------------------------------------------------------- db plumbing

def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def db_path(args: argparse.Namespace) -> Path:
    return Path(args.dir or os.environ.get("CAREERDB_DIR") or DEFAULT_DIR) / DB_NAME


def actor_of(args: argparse.Namespace) -> str:
    return args.actor or os.environ.get("HERMES_PROFILE") or "unknown"


def sql_statements(script: str) -> list[str]:
    """Split a migration script into complete statements (no triggers/strings containing ';' are mishandled)."""
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf)
            buf = ""
    if buf.strip() and not all(l.strip().startswith("--") or not l.strip() for l in buf.splitlines()):
        out.append(buf)
    return out


def migrate(conn: sqlite3.Connection) -> int:
    """Apply schema.sql (v1) then migrations/*.sql in order. Version is PRAGMA user_version.
    Each step re-reads the version under the write lock, so concurrent first runs never repeat a step
    (matters for non-idempotent migrations such as ALTER TABLE ADD COLUMN)."""
    scripts = [HERE / "schema.sql", *sorted((HERE / "migrations").glob("[0-9]*.sql"))]
    for number, path in enumerate(scripts, start=1):
        if conn.execute("PRAGMA user_version").fetchone()[0] >= number:
            continue
        conn.execute("BEGIN IMMEDIATE")
        try:
            if conn.execute("PRAGMA user_version").fetchone()[0] >= number:
                conn.execute("COMMIT")  # another agent applied it while we waited for the lock
                continue
            for statement in sql_statements(path.read_text()):
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version={number}")
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return conn.execute("PRAGMA user_version").fetchone()[0]


def ensure_wal(conn: sqlite3.Connection) -> None:
    """Switch a fresh DB to WAL. The switch needs an exclusive lock and SQLite does not run the busy handler
    for it, so concurrent first runs got an immediate "database is locked"; WAL is persistent, so skip it
    when already set and retry briefly otherwise."""
    for attempt in range(40):
        try:
            if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or attempt == 39:
                raise
            time.sleep(min(0.025 * (attempt + 1), 0.25))


_SERVE_CONNS: list | None = None  # only set inside `serve --stdio`: connections opened by one command, closed after it


def connect(args: argparse.Namespace) -> sqlite3.Connection:
    path = db_path(args)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)  # autocommit; we use explicit BEGIN
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    ensure_wal(conn)
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    migrate(conn)
    if _SERVE_CONNS is not None:
        _SERVE_CONNS.append(conn)
    return conn


@contextmanager
def tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def log_event(conn, actor: str, entity: str, entity_id: int | None, action: str, detail=None) -> None:
    conn.execute("INSERT INTO events(at, actor, entity, entity_id, action, detail) VALUES (?,?,?,?,?,?)",
                 (now(), actor, entity, entity_id, action,
                  json.dumps(detail, ensure_ascii=False) if detail is not None else None))


def insert_row(conn, table: str, values: dict) -> int:
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    return conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})", list(values.values())).lastrowid


def get_row(conn, table: str, row_id: int, label: str, list_cmd: str) -> sqlite3.Row:
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    if row is None:
        raise CareerError(f"{label} {row_id} not found. Find ids with: careerdb {list_cmd}")
    return row


def update_row(conn, table: str, row, changes: dict, actor: str, entity: str, extra: dict | None = None,
               detail_extra: dict | None = None) -> dict:
    """Apply changes, bump updated_at, log {field: [old, new]}. Returns the diff."""
    diff = {k: [row[k], v] for k, v in changes.items() if row[k] != v}
    if diff:
        for big in ("jd_text",):  # keep the audit log small: record sizes, not the whole text
            if big in diff:
                diff[big] = [f"{len(o or '')} chars" for o in diff[big]]
        sets = {**changes, **(extra or {})}
        if "updated_at" in row.keys():
            sets["updated_at"] = now()
        assignments = ", ".join(f"{k}=?" for k in sets)
        conn.execute(f"UPDATE {table} SET {assignments} WHERE id=?", [*sets.values(), row["id"]])
        log_event(conn, actor, entity, row["id"], "update", {**diff, **(detail_extra or {})})
    return diff


def resolve_company(conn, ref: str, actor: str, create: bool) -> int:
    """Company by id or name. With create=True an unknown name is created (and logged)."""
    ref = ref.strip()
    row = conn.execute("SELECT id FROM companies WHERE id=?", (int(ref),)).fetchone() if ref.isdigit() else \
        conn.execute("SELECT id FROM companies WHERE name=?", (ref,)).fetchone()
    if row:
        return row["id"]
    if not create or ref.isdigit() or not ref:
        raise CareerError(f"company '{ref}' not found. List companies with: careerdb company list "
                          f"(create one with: careerdb company upsert --name \"{ref}\")")
    ts = now()
    cid = insert_row(conn, "companies", {"name": ref, "created_at": ts, "updated_at": ts})
    log_event(conn, actor, "company", cid, "create", {"name": ref, "auto": True})
    return cid


def normalize(value: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").lower()).strip()


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
_WD_REQ_RE = re.compile(r"^(?:[A-Za-z]{1,4}-?)?\d{3,}(?:-\d+)?$")


def posting_key(url: str | None, ats_job_id: str | None = None) -> str | None:
    """Canonical per-company posting id, so one posting under different URLs dedupes.

    Greenhouse: numeric id from ?gh_jid= (any host) or /jobs/<digits> on *.greenhouse.io.
    Lever / Ashby: the UUID path segment on jobs.lever.co / jobs.ashbyhq.com.
    Workday: the trailing _<REQID> of the last path segment on *.myworkdayjobs.com.
    Otherwise ats_job_id (text after any 'tenant:' prefix, lowercased), else None."""
    try:
        parts = urlsplit((url or "").strip())
    except ValueError:
        parts = None
    if parts and parts.hostname:
        host, segs = parts.hostname.lower(), [x for x in parts.path.split("/") if x]
        gh = (parse_qs(parts.query).get("gh_jid") or [""])[0]
        if gh.isdigit():
            return gh
        if host.endswith("greenhouse.io"):
            for i, seg in enumerate(segs[:-1]):
                if seg == "jobs" and segs[i + 1].isdigit():
                    return segs[i + 1]
        elif host in ("jobs.lever.co", "jobs.ashbyhq.com"):
            for seg in segs[1:]:
                if _UUID_RE.match(seg):
                    return seg.lower()
        elif host.endswith(".myworkdayjobs.com") and "job" in segs and segs[-1] != "job" and "_" in segs[-1]:
            req = segs[-1].rsplit("_", 1)[1]
            if _WD_REQ_RE.match(req):
                return req.lower()
    ats = (ats_job_id or "").strip().rsplit(":", 1)[-1].strip().lower()
    return ats or None


def dedupe_key(company_id: int, title: str, location: str | None, ats_job_id: str | None) -> str:
    return f"{company_id}|{normalize(title)}|{normalize(location)}|{(ats_job_id or '').strip().lower()}"


# --------------------------------------------------------------------------- output

def cell(value, width: int = 40) -> str:
    s = "" if value is None else str(value).replace("\n", " ")
    return s if len(s) <= width else s[: width - 1] + "…"


def render_table(rows: list[dict], cols: list[str] | None = None) -> str:
    if not rows:
        return "(no rows)"
    cols = cols or list(rows[0].keys())
    body = [[cell(r.get(c)) for c in cols] for r in rows]
    widths = [max(len(c), *(len(b[i]) for b in body)) for i, c in enumerate(cols)]
    line = lambda parts: "  ".join(p.ljust(w) for p, w in zip(parts, widths)).rstrip()
    return "\n".join([line(cols), line(["-" * w for w in widths]), *(line(b) for b in body)])


def render_record(data: dict, indent: str = "") -> str:
    lines = []
    for key, value in data.items():
        if isinstance(value, dict):
            lines.append(f"{indent}{key}:")
            lines.append(render_record(value, indent + "  "))
        elif isinstance(value, list):
            lines.append(f"{indent}{key}:")
            lines.extend(f"{indent}  - {json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}"
                         for v in value)
        elif value is not None:
            lines.append(f"{indent}{key}: {value}")
    return "\n".join(lines)


def emit(args, data, cols: list[str] | None = None) -> None:
    """--json prints JSON; otherwise a table for lists and key: value lines for records."""
    if args.json:
        print(json.dumps(data, ensure_ascii=False, default=str))
    elif isinstance(data, list):
        print(render_table(data, cols))
    else:
        print(render_record(data))


def rows_to_dicts(rows, drop: tuple = ()) -> list[dict]:
    return [{k: v for k, v in dict(r).items() if k not in drop} for r in rows]


# --------------------------------------------------------------------------- commands: init / company

def cmd_init(args):
    conn = connect(args)
    emit(args, {"db": str(db_path(args)), "schema_version": conn.execute("PRAGMA user_version").fetchone()[0],
                "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0]})


def cmd_company_upsert(args):
    actor, fields = actor_of(args), collect(args, COMPANY_FIELDS)
    name = args.name.strip()
    if not name:
        raise CareerError("--name cannot be empty")
    conn = connect(args)
    with tx(conn):
        row = conn.execute("SELECT * FROM companies WHERE name=?", (name,)).fetchone()
        if row is None:
            ts = now()
            cid = insert_row(conn, "companies", {"name": name, **fields, "created_at": ts, "updated_at": ts})
            log_event(conn, actor, "company", cid, "create", {"name": name, **fields})
            result = {"id": cid, "created": True}
        else:
            diff = update_row(conn, "companies", row, fields, actor, "company")
            result = {"id": row["id"], "created": False, "changed": sorted(diff)}
    emit(args, result)


def contacts_at(conn, company_id: int) -> list[dict]:
    """Contacts at a company (same company, or same domain when the company has one), warmest first."""
    rows = conn.execute(
        "SELECT c.id, c.name, c.title, c.type, c.stage, c.warmth, c.last_touch_at FROM contacts c "
        f"JOIN companies co ON co.id = ? WHERE {CONTACT_AT_COMPANY_SQL} "
        "ORDER BY CASE c.warmth WHEN 'hot' THEN 0 WHEN 'warm' THEN 1 ELSE 2 END, c.name COLLATE NOCASE, c.id",
        (company_id,)).fetchall()
    return rows_to_dicts(rows)


def cmd_company_contacts(args):
    conn = connect(args)
    company_id = resolve_company(conn, args.company, "", create=False)
    emit(args, contacts_at(conn, company_id), ["id", "name", "title", "type", "stage", "warmth", "last_touch_at"])


def cmd_company_list(args):
    conn = connect(args)
    sql, params = "SELECT * FROM companies", []
    where = []
    if args.tier:
        where.append("tier=?")
        params.append(args.tier)
    if args.target_status:
        if args.target_status.strip().lower() in ("none", "untriaged"):
            where.append("target_status IS NULL")
        else:
            where.append("target_status=?")
            params.append(TARGET_STATUS(args.target_status))
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = conn.execute(sql + " ORDER BY name LIMIT ?", [*params, args.limit]).fetchall()
    emit(args, rows_to_dicts(rows), ["id", "name", "tier", "target_status", "priority", "ats_type", "ats_slug", "careers_url"])


# --------------------------------------------------------------------------- bulk update (contacts, companies)

BULK_MAX = 500


def read_bulk_body(path: str) -> list:
    try:
        raw = sys.stdin.read() if path == "-" else Path(path).read_text()
        body = json.loads(raw)
    except (OSError, ValueError) as e:
        raise CareerError(f"cannot read bulk body from {path}: {e}. Expected JSON like "
                          '[{"id": 1, "fields": {"stage": "replied"}}]') from None
    if not isinstance(body, list) or not body:
        raise CareerError('bulk body must be a non-empty JSON array of {"id": N, "fields": {...}}')
    if len(body) > BULK_MAX:
        raise CareerError(f"too many items ({len(body)}). Maximum is {BULK_MAX} per bulk-update; split the list")
    return body


def tag_list(value) -> list[str]:
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list):
        raise CareerError("tags_add / tags_remove must be a list of tags (or a comma-separated string)")
    return [str(t).strip().lower() for t in items if str(t).strip()]


def bulk_update(args, table: str, entity: str, fields_spec: dict) -> None:
    actor = actor_of(args)
    body = read_bulk_body(args.json_file)
    allowed = sorted([*fields_spec, "tags_add", "tags_remove"] if "tags" in fields_spec else fields_spec)
    plan, seen = [], set()
    for n, item in enumerate(body, start=1):
        if not isinstance(item, dict) or not isinstance(item.get("id"), int) or isinstance(item.get("id"), bool) \
                or not isinstance(item.get("fields"), dict) or not item["fields"]:
            raise CareerError(f'item {n}: expected {{"id": <integer>, "fields": {{...}}}} with at least one field')
        if item["id"] in seen:
            raise CareerError(f"item {n}: {entity} {item['id']} appears twice. Merge its fields into one item")
        seen.add(item["id"])
        plan.append((item["id"], item["fields"], n))
    conn = connect(args)
    notnull = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})") if r["notnull"]}
    changed, before = 0, []
    with tx(conn):
        for rid, raw_fields, n in plan:
            row = get_row(conn, table, rid, entity, f"{entity} list")
            changes, add, remove = {}, [], []
            for key, value in raw_fields.items():
                if key == "tags_add" and "tags" in fields_spec:
                    add = tag_list(value)
                elif key == "tags_remove" and "tags" in fields_spec:
                    remove = tag_list(value)
                elif key in fields_spec:
                    if value is None:  # explicit null clears (this is what an undo body replays for empty columns)
                        if key in NOT_NULL or key in notnull:
                            raise CareerError(f"item {n}: {key} cannot be empty")
                        changes[key] = None
                    else:
                        if isinstance(value, (dict, list)):
                            raise CareerError(f"item {n}: {key} must be a single value")
                        changes[key] = fields_spec[key](str(value))
                        if changes[key] is None and (key in NOT_NULL or key in notnull):
                            raise CareerError(f"item {n}: {key} cannot be empty")
                else:
                    raise CareerError(f"item {n}: unknown field '{key}'. Allowed fields: {', '.join(allowed)}")
            if add or remove:
                current = changes["tags"] if "tags" in changes else row["tags"]
                have = {t for t in (current or "").split(",") if t}
                changes["tags"] = ",".join(sorted((have | set(add)) - set(remove))) or None
            old = {k: row[k] for k in changes}
            diff = update_row(conn, table, row, changes, actor, entity, detail_extra={"bulk": True})
            if diff:
                changed += 1
                before.append({"id": rid, "fields": {k: old[k] for k in diff}})
    emit(args, {"ok": True, "changed": changed, "before": before})


def cmd_company_bulk_update(args):
    bulk_update(args, "companies", "company", COMPANY_FIELDS)


def cmd_contact_bulk_update(args):
    bulk_update(args, "contacts", "contact", CONTACT_FIELDS)


# --------------------------------------------------------------------------- commands: jobs

JOB_LIST_COLS = ["id", "company", "title", "location", "fit_score", "status", "deadline"]

# "People I know at this company": contacts whose company is the job's company (names are unique per
# company, case-insensitively), or, when the job's company has a domain, contacts whose company shares that
# domain or whose email is on it. `co` = the job's company row, `c` = the candidate contact.
CONTACT_AT_COMPANY_SQL = (
    "(c.company_id = co.id OR (NULLIF(TRIM(co.domain), '') IS NOT NULL AND ("
    "c.company_id IN (SELECT id FROM companies WHERE lower(TRIM(domain)) = lower(TRIM(co.domain))) "
    "OR (instr(c.email, '@') > 0 AND lower(substr(c.email, instr(c.email, '@') + 1)) = lower(TRIM(co.domain))))))")


def apply_jd_file(args, fields: dict) -> None:
    """--jd-text-file PATH (or - for stdin) fills fields['jd_text']; the inline --jd-text flag is the alternative."""
    path = getattr(args, "jd_text_file", None)
    if path is None:
        return
    if "jd_text" in fields:
        raise CareerError("pass either --jd-text or --jd-text-file, not both")
    try:
        raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise CareerError(f"cannot read --jd-text-file '{path}': {e}") from None
    fields["jd_text"] = text(raw)
    if len(raw) > JD_MAX_CHARS:
        raise CareerError(f"job description is {len(raw)} characters; the limit is {JD_MAX_CHARS}")


def check_jd_size(fields: dict) -> None:
    if len(fields.get("jd_text") or "") > JD_MAX_CHARS:
        raise CareerError(f"job description is too long (limit {JD_MAX_CHARS} characters)")


def cmd_job_add(args):
    actor, fields = actor_of(args), collect(args, JOB_FIELDS)
    apply_jd_file(args, fields)
    check_jd_size(fields)
    status = JOB_STATUS(args.status) if args.status else "new"
    for required in ("title", "url"):
        if not fields.get(required):
            raise CareerError(f"--{required} is required")
    conn = connect(args)
    with tx(conn):
        company_id = resolve_company(conn, args.company, actor, create=True)
        key = dedupe_key(company_id, fields["title"], fields.get("location"), fields.get("ats_job_id"))
        dup = conn.execute("SELECT id, status, url FROM jobs WHERE url=? OR dedupe_key=?",
                           (fields["url"], key)).fetchone()
        if not dup:
            pkey = posting_key(fields["url"], fields.get("ats_job_id"))
            if pkey:
                for row in conn.execute("SELECT id, status, url, ats_job_id FROM jobs WHERE company_id=? ORDER BY id",
                                        (company_id,)):
                    if posting_key(row["url"], row["ats_job_id"]) == pkey:
                        dup = row
                        break
        if dup:
            result = {"id": dup["id"], "duplicate": True, "status": dup["status"], "existing_url": dup["url"],
                      "hint": f"Job already exists. Change it with: careerdb job update {dup['id']} --field value"}
        else:
            if status == "ready_to_submit":
                enforce_ready_cap(conn, actor, "new", args.force)
            ts = now()
            fields.setdefault("season", "Summer 2027")
            jid = insert_row(conn, "jobs", {"company_id": company_id, **fields, "dedupe_key": key,
                                            "status": status, "created_at": ts, "updated_at": ts})
            detail = {"company_id": company_id, "title": fields["title"], "url": fields["url"], "status": status}
            if fields.get("source"):
                detail["source"] = fields["source"]
            if fields.get("jd_text"):
                detail["jd_chars"] = len(fields["jd_text"])
            log_event(conn, actor, "job", jid, "create", detail)
            result = {"id": jid, "duplicate": False}
    emit(args, result)


def cmd_job_update(args):
    actor, fields = actor_of(args), collect(args, JOB_FIELDS)
    apply_jd_file(args, fields)
    check_jd_size(fields)
    conn = connect(args)
    with tx(conn):
        row = get_row(conn, "jobs", args.id, "job", "job list")
        company_id = resolve_company(conn, args.company, actor, create=True) if args.company else row["company_id"]
        if company_id != row["company_id"]:
            fields["company_id"] = company_id
        if not fields:
            raise CareerError("nothing to update. Pass at least one flag, e.g. --fit-score 80 "
                              "(use `careerdb job status <id> <status>` to change status)")
        merged = {**dict(row), **fields}
        key = dedupe_key(company_id, merged["title"], merged["location"], merged["ats_job_id"])
        clash = conn.execute("SELECT id FROM jobs WHERE id!=? AND (dedupe_key=? OR url=?)",
                             (row["id"], key, merged["url"])).fetchone()
        if clash:
            raise CareerError(f"this change would duplicate job {clash['id']} (same url or company/title/"
                              f"location/ats_job_id). Update job {clash['id']} instead, or set job {row['id']} "
                              f"to skipped with: careerdb job status {row['id']} skipped")
        diff = update_row(conn, "jobs", row, fields, actor, "job", extra={"dedupe_key": key})
    emit(args, {"id": row["id"], "changed": sorted(diff)})


def ready_in_last_24h(conn) -> int:
    """Jobs moved to `ready_to_submit` (status change or created that way) per the events log over 24h."""
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return conn.execute("SELECT COUNT(*) FROM events WHERE entity='job' AND at > ? AND "
                        "((action='update' AND json_extract(detail, '$.status[1]') = 'ready_to_submit') OR "
                        "(action='create' AND json_extract(detail, '$.status') = 'ready_to_submit'))",
                        (cutoff,)).fetchone()[0]


def enforce_ready_cap(conn, actor, job_id, force) -> None:
    recent = ready_in_last_24h(conn)
    if recent < DAILY_READY_CAP:
        return
    if not force:
        raise CareerError(f"daily ready_to_submit cap reached: {recent} jobs marked ready in the last 24h (cap "
                          f"{DAILY_READY_CAP}). Leave job {job_id} for tomorrow, or override with "
                          f"--force (logged as ready_cap_override)")
    log_event(conn, actor, "job", job_id, "ready_cap_override",
              {"cap": DAILY_READY_CAP, "ready_last_24h": recent, "actor": actor})


def cmd_job_status(args):
    actor, status = actor_of(args), JOB_STATUS(args.status)
    conn = connect(args)
    with tx(conn):
        row = get_row(conn, "jobs", args.id, "job", "job list")
        changes = {"status": status}
        if status == "applied" and not row["applied_at"]:
            changes["applied_at"] = now()
        old = row["status"]
        if status == "ready_to_submit" and old != "ready_to_submit":
            enforce_ready_cap(conn, actor, row["id"], args.force)
        update_row(conn, "jobs", row, changes, actor, "job")
        if args.note:
            log_event(conn, actor, "job", row["id"], "note", {"note": args.note})
    emit(args, {"id": row["id"], "old_status": old, "status": status})


def cmd_job_list(args):
    where, params = [], []
    conn = connect(args)
    if args.status:
        statuses = [JOB_STATUS(s) for s in args.status.split(",")]
        where.append(f"j.status IN ({','.join('?' * len(statuses))})")
        params += statuses
    if args.min_fit is not None:
        where.append("j.fit_score >= ?")
        params.append(args.min_fit)
    if args.company:
        where.append("j.company_id = ?")
        params.append(resolve_company(conn, args.company, "", create=False))
    if args.since:
        where.append("j.created_at >= ?")
        params.append(date(args.since))
    if args.source:
        where.append("j.source = ?")
        params.append(args.source.strip())
    extra = (f", (SELECT COUNT(*) FROM contacts c WHERE {CONTACT_AT_COMPANY_SQL}) AS contacts"
             if args.with_contacts else "")
    sql = f"SELECT j.*, co.name AS company{extra} FROM jobs j JOIN companies co ON co.id=j.company_id"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY j.fit_score IS NULL, j.fit_score DESC, j.id LIMIT ?"
    rows = conn.execute(sql, [*params, args.limit]).fetchall()
    cols = [*JOB_LIST_COLS, "contacts"] if args.with_contacts else JOB_LIST_COLS
    emit(args, rows_to_dicts(rows, drop=("requirements", "dedupe_key", "jd_text")), cols)


def cmd_job_show(args):
    conn = connect(args)
    row = get_row(conn, "jobs", args.id, "job", "job list")
    company = conn.execute("SELECT * FROM companies WHERE id=?", (row["company_id"],)).fetchone()
    contacts = conn.execute("SELECT c.id, c.name, c.title, c.stage, jc.relation FROM job_contacts jc "
                            "JOIN contacts c ON c.id=jc.contact_id WHERE jc.job_id=?", (row["id"],)).fetchall()
    drafts = conn.execute("SELECT id, kind, status, subject FROM drafts WHERE job_id=?", (row["id"],)).fetchall()
    known = contacts_at(conn, company["id"])
    data = {**dict(row), "company": company["name"], "contacts": rows_to_dicts(contacts),
            "company_contacts": known, "drafts": rows_to_dicts(drafts)}
    data.pop("dedupe_key")
    emit(args, data)


def cmd_job_link(args):
    actor, relation = actor_of(args), (args.relation or "").strip() or None
    conn = connect(args)
    with tx(conn):
        get_row(conn, "jobs", args.job_id, "job", "job list")
        get_row(conn, "contacts", args.contact_id, "contact", "contact list")
        conn.execute("INSERT INTO job_contacts(job_id, contact_id, relation) VALUES (?,?,?) "
                     "ON CONFLICT(job_id, contact_id) DO UPDATE SET relation=excluded.relation",
                     (args.job_id, args.contact_id, relation))
        log_event(conn, actor, "job_contact", args.job_id, "link",
                  {"job_id": args.job_id, "contact_id": args.contact_id, "relation": relation})
    emit(args, {"job_id": args.job_id, "contact_id": args.contact_id, "relation": relation})


# --------------------------------------------------------------------------- commands: contacts

CONTACT_LIST_COLS = ["id", "name", "company", "type", "stage", "warmth", "next_action", "next_action_date"]


def cmd_contact_add(args):
    actor, fields = actor_of(args), collect(args, CONTACT_FIELDS)
    if not fields.get("name"):
        raise CareerError("--name is required")
    conn = connect(args)
    with tx(conn):
        company_id = resolve_company(conn, args.company, actor, create=True) if args.company else None
        # A NULL parameter never equals anything, so absent linkedin/email simply don't match.
        dup = conn.execute("SELECT id FROM contacts WHERE linkedin_url = ? OR email = ?",
                           (fields.get("linkedin_url"), fields.get("email"))).fetchone()
        if dup is None and company_id:
            dup = conn.execute("SELECT id FROM contacts WHERE name=? COLLATE NOCASE AND company_id=?",
                               (fields["name"], company_id)).fetchone()
        if dup:
            result = {"id": dup["id"], "duplicate": True,
                      "hint": f"Contact exists. Change it with: careerdb contact update {dup['id']} --field value"}
        else:
            ts = now()
            cid = insert_row(conn, "contacts", {**fields, "company_id": company_id, "created_at": ts,
                                                "updated_at": ts})
            log_event(conn, actor, "contact", cid, "create", {**fields, "company_id": company_id})
            result = {"id": cid, "duplicate": False}
    emit(args, result)


def cmd_contact_update(args):
    actor, fields = actor_of(args), collect(args, CONTACT_FIELDS)
    conn = connect(args)
    with tx(conn):
        row = get_row(conn, "contacts", args.id, "contact", "contact list")
        if args.company:
            fields["company_id"] = resolve_company(conn, args.company, actor, create=True)
        if not fields:
            raise CareerError("nothing to update. Pass at least one flag, e.g. --stage contacted")
        diff = update_row(conn, "contacts", row, fields, actor, "contact")
    emit(args, {"id": row["id"], "changed": sorted(diff)})


LINK_KINDS = Enum("link kind", ["introduced_by", "knows", "former_colleague", "referred_by", "reports_to", "classmate"])
LINK_DIRECTIONAL = ("introduced_by", "referred_by", "reports_to")  # a_id -> b_id: "A was <kind> B"


def _link_pair(a: int, b: int, kind: str) -> tuple[int, int]:
    """Symmetric kinds are stored with the smaller id first so a pair has one canonical row."""
    return (a, b) if kind in LINK_DIRECTIONAL or a < b else (b, a)


def contact_links_of(conn, contact_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT l.id, l.kind, l.note, l.source, l.created_at, l.created_by, l.a_id, l.b_id, "
        "ca.name AS a_name, cb.name AS b_name FROM contact_links l "
        "JOIN contacts ca ON ca.id=l.a_id JOIN contacts cb ON cb.id=l.b_id "
        "WHERE l.a_id=? OR l.b_id=? ORDER BY l.id", (contact_id, contact_id)).fetchall()
    out = []
    for r in rows:
        other_is_b = r["a_id"] == contact_id
        out.append({"id": r["id"], "kind": r["kind"],
                    "direction": ("out" if other_is_b else "in") if r["kind"] in LINK_DIRECTIONAL else "both",
                    "other_id": r["b_id"] if other_is_b else r["a_id"],
                    "other_name": r["b_name"] if other_is_b else r["a_name"],
                    "note": r["note"], "source": r["source"], "created_at": r["created_at"],
                    "created_by": r["created_by"]})
    return out


def cmd_contact_link(args):
    actor, kind = actor_of(args), LINK_KINDS(args.kind)
    if args.a == args.b:
        raise CareerError("a contact cannot be linked to itself. Pass two different contact ids")
    a, b = _link_pair(args.a, args.b, kind)
    note, source = (args.note or "").strip() or None, (args.source or "").strip() or None
    conn = connect(args)
    with tx(conn):
        get_row(conn, "contacts", args.a, "contact", "contact list")
        get_row(conn, "contacts", args.b, "contact", "contact list")
        dup = conn.execute("SELECT id, note FROM contact_links WHERE a_id=? AND b_id=? AND kind=?", (a, b, kind)).fetchone()
        if dup:
            if note and note != dup["note"]:
                conn.execute("UPDATE contact_links SET note=? WHERE id=?", (note, dup["id"]))
                log_event(conn, actor, "contact_link", dup["id"], "update", {"a_id": a, "b_id": b, "note": [dup["note"], note]})
            result = {"id": dup["id"], "duplicate": True}
        else:
            lid = insert_row(conn, "contact_links", {"a_id": a, "b_id": b, "kind": kind, "note": note, "source": source,
                                                     "created_at": now(), "created_by": actor})
            log_event(conn, actor, "contact_link", lid, "link", {"a_id": a, "b_id": b, "kind": kind, "note": note})
            result = {"id": lid, "duplicate": False}
    emit(args, {**result, "a_id": a, "b_id": b, "kind": kind})


def cmd_contact_unlink(args):
    actor, kind = actor_of(args), LINK_KINDS(args.kind)
    a, b = _link_pair(args.a, args.b, kind)
    conn = connect(args)
    with tx(conn):
        row = conn.execute("SELECT id FROM contact_links WHERE a_id=? AND b_id=? AND kind=?", (a, b, kind)).fetchone()
        if row is None:
            raise CareerError(f"no '{kind}' link between contacts {args.a} and {args.b}. "
                              f"See links with: careerdb contact links {args.a}")
        conn.execute("DELETE FROM contact_links WHERE id=?", (row["id"],))
        log_event(conn, actor, "contact_link", row["id"], "unlink", {"a_id": a, "b_id": b, "kind": kind})
    emit(args, {"id": row["id"], "removed": True})


def cmd_contact_links(args):
    conn = connect(args)
    get_row(conn, "contacts", args.id, "contact", "contact list")
    emit(args, contact_links_of(conn, args.id),
         ["id", "kind", "direction", "other_id", "other_name", "note"])


FORM_SNAPSHOT_MAX_BYTES = 400_000
FORM_SNAPSHOT_KEEP = 10  # newest snapshots kept per job


def cmd_form_snapshot_add(args):
    """Store a captured form schema (field descriptors only). JSON array from --fields-file PATH or - for stdin."""
    actor = actor_of(args)
    try:
        raw = sys.stdin.read() if args.fields_file == "-" else Path(args.fields_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise CareerError(f"cannot read --fields-file '{args.fields_file}': {e}") from None
    if len(raw.encode("utf-8")) > FORM_SNAPSHOT_MAX_BYTES:
        raise CareerError(f"fields JSON is larger than {FORM_SNAPSHOT_MAX_BYTES} bytes")
    try:
        fields = json.loads(raw)
    except ValueError:
        raise CareerError("--fields-file must contain a JSON array of field objects") from None
    if not isinstance(fields, list) or not all(isinstance(f, dict) for f in fields):
        raise CareerError("--fields-file must contain a JSON array of field objects")
    origin = (args.origin or "").strip()
    if not re.match(r"https?://[^/\s]+$", origin):
        raise CareerError("--origin must look like https://host (scheme and host only, no path)")
    conn = connect(args)
    with tx(conn):
        row = get_row(conn, "jobs", args.job_id, "job", "job list")
        sid = insert_row(conn, "form_snapshots", {"job_id": row["id"], "url_origin": origin, "captured_at": now(),
                                                  "captured_by": actor, "fields_json": json.dumps(fields, ensure_ascii=False)})
        conn.execute("DELETE FROM form_snapshots WHERE job_id=? AND id NOT IN "
                     "(SELECT id FROM form_snapshots WHERE job_id=? ORDER BY id DESC LIMIT ?)",
                     (row["id"], row["id"], FORM_SNAPSHOT_KEEP))
        log_event(conn, actor, "form_snapshot", sid, "capture",
                  {"job_id": row["id"], "origin": origin, "fields": len(fields)})
    emit(args, {"id": sid, "job_id": row["id"], "fields": len(fields)})


def cmd_form_snapshot_show(args):
    """Latest snapshot for a job (fields_json parsed), or a list of all with --all."""
    conn = connect(args)
    get_row(conn, "jobs", args.job_id, "job", "job list")
    rows = conn.execute("SELECT * FROM form_snapshots WHERE job_id=? ORDER BY id DESC", (args.job_id,)).fetchall()
    if args.all:
        emit(args, [{"id": r["id"], "url_origin": r["url_origin"], "captured_at": r["captured_at"],
                     "captured_by": r["captured_by"], "fields": len(json.loads(r["fields_json"]))} for r in rows],
             ["id", "url_origin", "captured_at", "captured_by", "fields"])
        return
    if not rows:
        raise CareerError(f"no form snapshot for job {args.job_id}. the operator captures one with the Career Ops Fill extension.")
    r = rows[0]
    emit(args, {"id": r["id"], "job_id": r["job_id"], "url_origin": r["url_origin"], "captured_at": r["captured_at"],
                "captured_by": r["captured_by"], "fields": json.loads(r["fields_json"])})


def cmd_contact_show(args):
    conn = connect(args)
    row = get_row(conn, "contacts", args.id, "contact", "contact list")
    company = conn.execute("SELECT name FROM companies WHERE id=?", (row["company_id"],)).fetchone()
    interactions = conn.execute("SELECT id, at, channel, direction, summary, outcome FROM interactions "
                                "WHERE contact_id=? ORDER BY at DESC, id DESC", (row["id"],)).fetchall()
    drafts = conn.execute("SELECT id, kind, status, subject FROM drafts WHERE contact_id=?", (row["id"],)).fetchall()
    jobs = conn.execute("SELECT j.id, j.title, jc.relation FROM job_contacts jc JOIN jobs j ON j.id=jc.job_id "
                        "WHERE jc.contact_id=?", (row["id"],)).fetchall()
    emit(args, {**dict(row), "company": company["name"] if company else None,
                "interactions": rows_to_dicts(interactions), "drafts": rows_to_dicts(drafts),
                "jobs": rows_to_dicts(jobs), "links": contact_links_of(conn, row["id"])})


def cmd_contact_list(args):
    where, params = [], []
    conn = connect(args)
    if args.stage:
        where.append("c.stage = ?")
        params.append(STAGE(args.stage))
    if args.type:
        where.append("c.type = ?")
        params.append(CONTACT_TYPE(args.type))
    if args.company:
        where.append("c.company_id = ?")
        params.append(resolve_company(conn, args.company, "", create=False))
    if args.due:
        where.append("c.next_action_date IS NOT NULL AND c.next_action_date <= ?")
        params.append(dt.date.today().isoformat())
    if args.tag:
        where.append("instr(',' || COALESCE(c.tags,'') || ',', ',' || ? || ',') > 0")
        params.append(args.tag.strip().lower())
    sql = "SELECT c.*, co.name AS company FROM contacts c LEFT JOIN companies co ON co.id=c.company_id"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY c.next_action_date IS NULL, c.next_action_date, c.id LIMIT ?"
    rows = conn.execute(sql, [*params, args.limit]).fetchall()
    emit(args, rows_to_dicts(rows), CONTACT_LIST_COLS)


# --------------------------------------------------------------------------- LinkedIn connections import

def normalize_linkedin_url(raw: str | None) -> str | None:
    """https, lowercase host, no query/fragment/trailing slash. Path case is kept (matching ignores case)."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if not re.match(r"[a-z][a-z0-9+.-]*://", raw, re.I):
        raw = "https://" + raw.lstrip("/")
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if not host:
        return None
    path = parts.path.rstrip("/")
    return f"https://{host}{path}"


def linkedin_key(raw: str | None) -> str | None:
    """Matching key: normalized, case-insensitive, www. ignored."""
    norm = normalize_linkedin_url(raw)
    return re.sub(r"^https://www\.", "https://", norm).lower() if norm else None


def parse_connected_on(raw: str | None) -> str | None:
    raw = (raw or "").strip()
    for fmt in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d", "%m/%d/%Y"):
        try:
            return dt.datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def read_linkedin_connections(path: str) -> list[dict]:
    """Rows of LinkedIn's Connections.csv as dicts keyed by lowercase header. Skips the 'Notes:' preamble by
    looking for the header row (the one containing both 'First Name' and 'Last Name')."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise CareerError(f"cannot read '{path}': {e}") from None
    for i, row in enumerate(rows):
        header = [c.strip().lower() for c in row]
        if "first name" in header and "last name" in header:
            return [{h: (v or "").strip() for h, v in zip(header, r)} for r in rows[i + 1:] if any(c.strip() for c in r)]
    raise CareerError(f"'{path}' has no header row with 'First Name' and 'Last Name'. Use the Connections.csv "
                      "from LinkedIn Settings > Data privacy > Get a copy of your data > Connections")


def cmd_contact_import_linkedin(args):
    actor = actor_of(args)
    rows = read_linkedin_connections(args.csv_path)
    conn = connect(args)
    stats = {"added": 0, "updated": 0, "unchanged": 0, "skipped_no_name": 0, "duplicates_in_file": 0,
             "companies_created": 0, "invalid_email_ignored": 0}
    conn.execute("BEGIN IMMEDIATE")
    try:
        by_url, by_email, by_name = {}, {}, {}
        for r in conn.execute("SELECT id, name, email, linkedin_url, company_id FROM contacts"):
            if r["linkedin_url"]:
                by_url.setdefault(linkedin_key(r["linkedin_url"]) or "", r["id"])
            if r["email"]:
                by_email.setdefault(r["email"].lower(), r["id"])
            by_name.setdefault((r["name"].lower(), r["company_id"]), r["id"])
        seen: set[int] = set()
        for r in rows:
            name = " ".join(f"{r.get('first name', '')} {r.get('last name', '')}".split())
            if not name:
                stats["skipped_no_name"] += 1
                continue
            url_ = normalize_linkedin_url(r.get("url"))
            try:
                mail = email(r.get("email address", ""))
            except CareerError:
                mail = None
                stats["invalid_email_ignored"] += 1
            company_name = " ".join(r.get("company", "").split())
            company_id = None
            if company_name:
                known = conn.execute("SELECT id FROM companies WHERE name=?", (company_name,)).fetchone()
                company_id = resolve_company(conn, company_name, actor, create=True)
                if not known:
                    stats["companies_created"] += 1
            title = " ".join(r.get("position", "").split()) or None
            cid = (by_url.get(linkedin_key(url_)) if url_ else None) or (by_email.get(mail) if mail else None) \
                or by_name.get((name.lower(), company_id))
            if cid is not None and cid in seen:
                stats["duplicates_in_file"] += 1
                continue
            if cid is None:
                connected = parse_connected_on(r.get("connected on"))
                ts = now()
                values = {"name": name, "title": title, "company_id": company_id, "email": mail,
                          "linkedin_url": url_, "source_url": url_, "how_found": "linkedin-connection",
                          "warmth": "warm", "stage": "identified", "tags": "linkedin-1st",
                          "notes": f"Connected on LinkedIn: {connected}" if connected else None,
                          "created_at": ts, "updated_at": ts}
                cid = insert_row(conn, "contacts", values)
                log_event(conn, actor, "contact", cid, "create",
                          {k: v for k, v in values.items() if k not in ("created_at", "updated_at")})
                stats["added"] += 1
                if url_:
                    by_url[linkedin_key(url_)] = cid
                if mail:
                    by_email[mail] = cid
                by_name[(name.lower(), company_id)] = cid
            else:
                row = conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone()
                changes = {}
                if company_id is not None and row["company_id"] != company_id:
                    changes["company_id"] = company_id
                if title and row["title"] != title:
                    changes["title"] = title
                merged_tags = tags(f"{row['tags'] or ''},linkedin-1st")
                if merged_tags != row["tags"]:
                    changes["tags"] = merged_tags
                if update_row(conn, "contacts", row, changes, actor, "contact"):
                    stats["updated"] += 1
                else:
                    stats["unchanged"] += 1
            seen.add(cid)
        conn.execute("ROLLBACK" if args.dry_run else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    emit(args, {**stats, "rows_read": len(rows), "dry_run": bool(args.dry_run)})


# --------------------------------------------------------------------------- LinkedIn activity import
# messages.csv / Invitations.csv / Endorsement_*_Info.csv from the same data export. METADATA ONLY: who, when,
# which direction. Message bodies, subjects and invitation notes are never read into the DB (other people's
# private words; they would reach the model and be a prompt-injection channel).

WARMTH_RANK = {"cold": 0, "warm": 1, "hot": 2}
LI_MSG_SUMMARY = "LinkedIn messages: {n} {verb} (imported metadata, no content)"


def read_linkedin_csv(path: str, required: list[str]) -> list[dict]:
    """Rows keyed by lowercase header; finds the header row (exports may start with a 'Notes:' preamble)."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
    except (OSError, UnicodeDecodeError, csv.Error) as e:
        raise CareerError(f"cannot read '{path}': {e}") from None
    need = [h.lower() for h in required]
    for i, row in enumerate(rows):
        header = [c.strip().lower() for c in row]
        if all(h in header for h in need):
            return [{h: (v or "").strip() for h, v in zip(header, r)} for r in rows[i + 1:] if any(c.strip() for c in r)]
    raise CareerError(f"'{path}' has no header row with: {', '.join(required)}")


def parse_linkedin_when(raw: str | None) -> str | None:
    """LinkedIn export timestamps -> ISO UTC 'YYYY-MM-DDTHH:MM:SSZ' (invitation times are naive; kept as-is)."""
    raw = " ".join((raw or "").replace(" UTC", "").split())
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%m/%d/%y, %I:%M %p", "%m/%d/%Y, %I:%M %p"):
        try:
            return dt.datetime.strptime(raw, fmt).strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            continue
    return None


def cmd_contact_import_linkedin_activity(args):
    if not (args.messages or args.invitations or args.endorsements_given or args.endorsements_received):
        raise CareerError("pass at least one of --messages, --invitations, --endorsements-given, "
                          "--endorsements-received")
    actor = actor_of(args)
    msgs = read_linkedin_csv(args.messages, ["FROM", "SENDER PROFILE URL", "RECIPIENT PROFILE URLS", "DATE"]) \
        if args.messages else []
    invs = read_linkedin_csv(args.invitations, ["From", "To", "Sent At", "Direction"]) if args.invitations else []
    given = read_linkedin_csv(args.endorsements_given, ["Endorsee Public Url"]) if args.endorsements_given else []
    recv = read_linkedin_csv(args.endorsements_received, ["Endorser Public Url"]) if args.endorsements_received else []

    # the operator's own profile: given, or the URL present in (nearly) every message.
    me = linkedin_key(args.me_url) if args.me_url else None
    if me is None and msgs:
        counts: dict[str, int] = {}
        for m in msgs:
            for u in [m.get("sender profile url", ""), *re.split(r"[,\s]+", m.get("recipient profile urls", ""))]:
                k = linkedin_key(u)
                if k:
                    counts[k] = counts.get(k, 0) + 1
        if counts:
            me, top = max(counts.items(), key=lambda kv: kv[1])
            if top < 0.8 * len(msgs):
                raise CareerError("cannot tell which profile is yours from messages.csv; pass --me-url")
    if me is None and invs:
        counts = {}
        for r in invs:
            k = linkedin_key(r.get("inviterprofileurl") if r.get("direction", "").upper() == "OUTGOING"
                             else r.get("inviteeprofileurl"))
            if k:
                counts[k] = counts.get(k, 0) + 1
        me = max(counts, key=lambda k: counts[k]) if counts else None

    stats = {"messages_read": len(msgs), "message_contacts": 0, "messages_unmatched": 0, "interactions_added": 0,
             "warmth_raised": 0, "invitations_read": len(invs), "invite_contacts_tagged": 0,
             "invite_contacts_created": 0, "endorsements_read": len(given) + len(recv),
             "endorsement_contacts_tagged": 0, "endorsements_unmatched": 0, "contacts_updated": 0}
    conn = connect(args)
    conn.execute("BEGIN IMMEDIATE")
    try:
        by_url = {}
        for r in conn.execute("SELECT id, linkedin_url FROM contacts WHERE linkedin_url IS NOT NULL"):
            by_url.setdefault(linkedin_key(r["linkedin_url"]), r["id"])
        pending: dict[int, dict] = {}   # contact id -> {"tags": set, "last": iso, "warmth": str}

        def want(cid: int) -> dict:
            return pending.setdefault(cid, {"tags": set(), "last": None, "warmth": None})

        # ---- messages: group per contact, then per (UTC day, direction)
        per: dict[int, dict] = {}
        for m in msgs:
            when = parse_linkedin_when(m.get("date"))
            sender = linkedin_key(m.get("sender profile url"))
            recips = [k for k in (linkedin_key(u) for u in re.split(r"[,\s]+", m.get("recipient profile urls", "")))
                      if k]
            if not when:
                continue
            if sender == me:
                direction, others = "out", [k for k in recips if k != me]
            else:
                direction, others = "in", [sender] if sender else []
            for k in others:
                cid = by_url.get(k)
                if cid is None:
                    stats["messages_unmatched"] += 1
                    continue
                p = per.setdefault(cid, {"in": 0, "out": 0, "last": when, "days": {}})
                p[direction] += 1
                p["last"] = max(p["last"], when)
                day = p["days"].setdefault((when[:10], direction), [0, when])
                day[0] += 1
                day[1] = max(day[1], when)
        today = dt.datetime.now(dt.timezone.utc)
        for cid, p in per.items():
            w = want(cid)
            w["tags"].add("li-messaged")
            w["last"] = max(filter(None, [w["last"], p["last"]]))
            if p["in"] and p["out"]:
                age = (today - dt.datetime.fromisoformat(p["last"].replace("Z", "+00:00"))).days
                w["warmth"] = "hot" if age <= 365 else "warm"
            for (day, direction), (n, at) in sorted(p["days"].items()):
                summary = LI_MSG_SUMMARY.format(n=n, verb="sent" if direction == "out" else "received")
                exists = conn.execute(
                    "SELECT 1 FROM interactions WHERE contact_id=? AND channel='linkedin' AND direction=? "
                    "AND substr(at,1,10)=? AND summary LIKE 'LinkedIn messages:%imported metadata%'",
                    (cid, direction, day)).fetchone()
                if exists:
                    continue
                iid = insert_row(conn, "interactions", {"contact_id": cid, "at": at, "channel": "linkedin",
                                                        "direction": direction, "summary": summary})
                log_event(conn, actor, "interaction", iid, "create",
                          {"contact_id": cid, "channel": "linkedin", "direction": direction, "source": "linkedin-export"})
                stats["interactions_added"] += 1
        stats["message_contacts"] = len(per)

        # ---- invitations: tag known people; create the ones not (yet) connected
        for r in invs:
            out = r.get("direction", "").upper() == "OUTGOING"
            url_ = normalize_linkedin_url(r.get("inviteeprofileurl") if out else r.get("inviterprofileurl"))
            name = " ".join(((r.get("to") if out else r.get("from")) or "").split())
            if not url_ or linkedin_key(url_) == me:
                continue
            tag = "li-invite-sent" if out else "li-invite-received"
            cid = by_url.get(linkedin_key(url_))
            if cid is None:
                if not name:
                    continue
                when = parse_linkedin_when(r.get("sent at"))
                ts = now()
                values = {"name": name, "linkedin_url": url_, "source_url": url_, "how_found": "linkedin-invitation",
                          "warmth": "cold", "stage": "identified", "tags": tag,
                          "notes": f"LinkedIn invitation {'sent' if out else 'received'} {(when or '')[:10]} "
                                   "(not connected at export time)",
                          "created_at": ts, "updated_at": ts}
                cid = insert_row(conn, "contacts", values)
                log_event(conn, actor, "contact", cid, "create",
                          {k: v for k, v in values.items() if k not in ("created_at", "updated_at")})
                by_url[linkedin_key(url_)] = cid
                stats["invite_contacts_created"] += 1
            else:
                want(cid)["tags"].add(tag)
                stats["invite_contacts_tagged"] += 1

        # ---- endorsements
        for rows_, col, tag in ((given, "endorsee public url", "li-endorsed-them"),
                                (recv, "endorser public url", "li-endorsed-me")):
            for r in rows_:
                cid = by_url.get(linkedin_key(r.get(col)))
                if cid is None:
                    stats["endorsements_unmatched"] += 1
                    continue
                want(cid)["tags"].add(tag)
                stats["endorsement_contacts_tagged"] += 1

        # ---- apply contact changes (tags merged, last touch only forward, warmth only upward)
        for cid, w in pending.items():
            row = conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone()
            changes = {}
            merged = tags(",".join([row["tags"] or "", *w["tags"]]))
            if merged != row["tags"]:
                changes["tags"] = merged
            if w["last"] and (not row["last_touch_at"] or w["last"] > row["last_touch_at"]):
                changes["last_touch_at"] = w["last"]
            if w["warmth"] and WARMTH_RANK[w["warmth"]] > WARMTH_RANK.get(row["warmth"], 0):
                changes["warmth"] = w["warmth"]
                stats["warmth_raised"] += 1
            if update_row(conn, "contacts", row, changes, actor, "contact"):
                stats["contacts_updated"] += 1
        conn.execute("ROLLBACK" if args.dry_run else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    emit(args, {**stats, "me_detected": bool(me), "dry_run": bool(args.dry_run)})


# --------------------------------------------------------------------------- QUIP opt-in lists (PDF)
# Queen's Career Services publishes, per cohort, a PDF table of QUIP interns who opted in to being
# contacted by other students. the operator downloads them; the parser is position-based (pdftotext -bbox)
# because the tables have centred headers over left-aligned cells and wrapped multi-line cells.

QUIP_NETID = re.compile(r"^(.*?)(\d{2}[A-Za-z][A-Za-z0-9]{1,5})$")
QUIP_HEADERS = [("Job", "job_title"), ("Company", "company"), ("City", "city"), ("Starting", "start"),
                ("Last", "last"), ("First", "first"), ("Email", "netid"), ("Faculty", "faculty")]
QUIP_TRACKS = [  # (tag, pattern on job title); a row may get several
    ("ai-ml", r"\b(ai|ml|genai|machine learning|artificial intelligence|deep learning|llm|nlp|computer vision)\b"),
    ("software", r"software|developer|full[- ]?stack|back[- ]?end|front[- ]?end|\bsde\b|devops|\bcloud\b|"
                 r"\bweb\b|mobile|programmer|\bapplication|platform engineer|site reliability|\bsre\b"),
    ("data", r"\bdata\b|analytics|business intelligence|\bbi\b"),
    ("hardware", r"hardware|asic|fpga|logic design|embedded|firmware|silicon|verification|\bchip"),
    ("quant", r"quant|trading|capital markets"),
]


QUIP_FACULTY_TAGS = [("comp", "computing"), ("smith engineering", "engineering"), ("fas", "arts-science"),
                     ("fhs", "health-sciences")]


def quip_words_by_page(path: str) -> list[list[tuple]]:
    import subprocess
    import xml.etree.ElementTree as ET
    try:
        xml = subprocess.run(["pdftotext", "-bbox", path, "-"], capture_output=True, text=True,
                             check=True, timeout=120).stdout
    except FileNotFoundError:
        raise CareerError("pdftotext is not installed (apt install poppler-utils)")
    except subprocess.CalledProcessError as e:
        raise CareerError(f"cannot read PDF {path}: {e.stderr.strip()[:200]}")
    ns = "{http://www.w3.org/1999/xhtml}"
    return [[(float(w.get("xMin") or 0), float(w.get("yMin") or 0), float(w.get("xMax") or 0),
              float(w.get("yMax") or 0), w.text or "") for w in page.iter(ns + "word")]
            for page in ET.fromstring(xml).iter(ns + "page")]


def _quip_header(words):
    fac = [w for w in words if w[4] == "Faculty"]
    if not fac or not any(w[4] == "Company" for w in words):
        return None, 0.0
    y0 = min(fac, key=lambda w: w[1])[1]
    band = [w for w in words if abs(w[1] - y0) < 30]
    cols = {}
    for word, key in QUIP_HEADERS:
        hits = [w for w in band if w[4] == word]
        if hits:
            cols[key] = min(hits, key=lambda w: w[0])
    return cols, max(w[3] for w in band)


def _quip_columns(body, cols):
    """Column left edges = x positions where most rows start a word. Each edge interval belongs to the
    header it overlaps most (headers are centred, cells left-aligned), else to the nearest header."""
    from collections import Counter
    hist = Counter(round(w[0] / 3) * 3 for w in body)
    # ~one NetID per row; wrapped cells inflate the busiest edge, so don't scale off that.
    n_rows = sum(1 for w in body if QUIP_NETID.match(w[4])) or max(hist.values())
    edges: list[float] = []
    for x in sorted(x for x, n in hist.items() if n >= 0.6 * n_rows):
        if not edges or x - edges[-1] > 4:
            edges.append(x)
    out = []
    for i, lo in enumerate(edges):
        hi = edges[i + 1] if i + 1 < len(edges) else 1e9

        def score(item, lo=lo, hi=hi):
            h = item[1]
            ov = min(hi, h[2]) - max(lo, h[0])
            return (ov > 0, ov if ov > 0 else -min(abs(h[0] - hi), abs(h[2] - lo)))
        out.append((lo - 2, max(cols.items(), key=score)[0]))
    return out


def _quip_col(x, cmap):
    key = cmap[0][1]
    for lo, k in cmap:
        if x >= lo:
            key = k
    return key


def parse_quip_pages(pages: list[list[tuple]]) -> list[dict]:
    """Rows of a QUIP list from per-page word boxes (x0, y0, x1, y1, text). One row per NetID; every
    other word joins the row whose NetID is vertically closest, in the column its left edge falls in."""
    rows, cols = [], None
    for words in pages:
        found, bottom = _quip_header(words)
        if found:
            cols, words = found, [w for w in words if w[1] > bottom]
        if not cols or not words:
            continue
        cmap = _quip_columns(words, cols)
        anchors = []
        for w in words:
            m = QUIP_NETID.match(w[4])
            col = _quip_col(w[0], cmap)
            if m and (col == "netid" or (col == "first" and m.group(1))):  # "Amir23abc1" = name glued to id
                anchors.append(((w[1] + w[3]) / 2, m.group(2).lower(), m.group(1), id(w)))
        if not anchors:
            continue
        anchors.sort(key=lambda a: a[0])
        anchor_ids = {a[3] for a in anchors}
        cells: list[dict] = [{} for _ in anchors]
        for i, a in enumerate(anchors):
            if a[2]:
                cells[i].setdefault("first", []).append((0.0, 0.0, a[2]))
        for w in words:
            if id(w) in anchor_ids:
                continue
            yc = (w[1] + w[3]) / 2
            i = min(range(len(anchors)), key=lambda j: abs(anchors[j][0] - yc))
            if abs(anchors[i][0] - yc) <= 40:
                cells[i].setdefault(_quip_col(w[0], cmap), []).append((w[1], w[0], w[4]))
        for a, cell in zip(anchors, cells):
            row = {k: " ".join(t for _, _, t in sorted(v, key=lambda z: (round(z[0]), z[1])))
                   for k, v in cell.items() if k != "netid"}
            row["netid"] = a[1]
            rows.append(row)
    return rows


def quip_tracks(title: str | None) -> list[str]:
    t = (title or "").lower()
    found = [tag for tag, pat in QUIP_TRACKS if re.search(pat, t)]
    return found or (["other-eng"] if t else ["track-unknown"])


def quip_name_key(name: str) -> str:
    """'Ella St. John' and 'Ella Stjohn' are the same person: compare letters only."""
    return re.sub(r"[^a-z]", "", name.lower())


def cmd_contact_import_quip(args):
    actor = actor_of(args)
    files = []
    for path in args.pdf_paths:
        m = re.search(r"(20\d\d)-(20\d\d)", Path(path).name)
        if not m:
            raise CareerError(f"cannot tell the cohort from '{Path(path).name}': expected e.g. 2026-2027 in the name")
        files.append((m.group(0), path))
    files.sort(reverse=True)  # newest cohort first: its title/company win for people listed twice
    stats = {"added": 0, "updated": 0, "unchanged": 0, "duplicates_in_file": 0, "skipped_no_name": 0,
             "companies_created": 0, "by_track": {}, "by_cohort": {}}
    parsed = [(cohort, path, parse_quip_pages(quip_words_by_page(path))) for cohort, path in files]
    conn = connect(args)
    conn.execute("BEGIN IMMEDIATE")
    try:
        by_email, by_name = {}, {}
        for r in conn.execute("SELECT id, name, email, company_id FROM contacts"):
            if r["email"]:
                by_email.setdefault(r["email"].lower(), r["id"])
            by_name.setdefault((quip_name_key(r["name"]), r["company_id"]), r["id"])
            by_name.setdefault((quip_name_key(r["name"]), None), r["id"])
        seen: set[int] = set()
        for cohort, path, rows in parsed:
            stats["by_cohort"][cohort] = len(rows)
            for r in rows:
                first, last = " ".join((r.get("first") or "").split()), " ".join((r.get("last") or "").split())
                name = f"{first} {last}".strip()
                if not first or not last:
                    stats["skipped_no_name"] += 1
                    continue
                mail = f"{r['netid']}@example.edu"
                company_name = " ".join((r.get("company") or "").split())
                company_id = None
                if company_name:
                    known = conn.execute("SELECT id FROM companies WHERE name=?", (company_name,)).fetchone()
                    company_id = resolve_company(conn, company_name, actor, create=True)
                    stats["companies_created"] += 0 if known else 1
                title = " ".join((r.get("job_title") or "").split()) or None
                tracks = quip_tracks(title)
                for t in tracks:
                    stats["by_track"][t] = stats["by_track"].get(t, 0) + 1
                faculty = " ".join((r.get("faculty") or "").split())
                start = " ".join((r.get("start") or "").split())
                city = " ".join((r.get("city") or "").split()) or None
                fac_tag = next((t for k, t in QUIP_FACULTY_TAGS if k in faculty.lower()), None)
                tag_str = tags(",".join(["quip", f"quip-{cohort}", *tracks, *([fac_tag] if fac_tag else [])]))
                placement = ", ".join(x for x in [title or "QUIP intern", company_name, city] if x)
                note = f"QUIP {cohort}: {placement}; starting {start or '?'}; {faculty or 'faculty ?'}."
                key = quip_name_key(name)
                cid = by_email.get(mail) or by_name.get((key, company_id))
                if cid is None:
                    # Only reuse a name-only match if that contact has no email (e.g. found earlier via a
                    # public profile); two different people can share a name.
                    cand = by_name.get((key, None))
                    if cand is not None and not conn.execute(
                            "SELECT email FROM contacts WHERE id=?", (cand,)).fetchone()["email"]:
                        cid = cand
                if cid is not None and cid in seen:
                    stats["duplicates_in_file"] += 1
                    continue
                if cid is None:
                    ts = now()
                    values = {"name": name, "title": title or "QUIP intern", "company_id": company_id,
                              "type": "alumni", "school": "Queen's University",
                              "shared_ties": f"Queen's QUIP {cohort}" + (f"; {faculty}" if faculty else ""),
                              "location": city, "email": mail, "email_verified": 0,
                              "how_found": f"quip-optin-list: {Path(path).name} (provided by the operator)",
                              "warmth": "cold", "stage": "identified", "tags": tag_str, "notes": note,
                              "created_at": ts, "updated_at": ts}
                    cid = insert_row(conn, "contacts", values)
                    log_event(conn, actor, "contact", cid, "create",
                              {k: v for k, v in values.items() if k not in ("created_at", "updated_at")})
                    stats["added"] += 1
                    by_email[mail] = cid
                    by_name[(key, company_id)] = cid
                else:
                    row = conn.execute("SELECT * FROM contacts WHERE id=?", (cid,)).fetchone()
                    # Fill gaps only: never overwrite a value someone (often the operator) already set.
                    changes = {k: v for k, v in {
                        "email": mail, "title": title, "company_id": company_id, "location": city,
                        "school": "Queen's University",
                        "how_found": f"quip-optin-list: {Path(path).name} (provided by the operator)"}.items()
                        if v is not None and not row[k]}
                    merged = tags(f"{row['tags'] or ''},{tag_str}")
                    if merged != row["tags"]:
                        changes["tags"] = merged
                    if f"QUIP {cohort}:" not in (row["notes"] or ""):
                        changes["notes"] = f"{row['notes']}\n{note}" if row["notes"] else note
                    if update_row(conn, "contacts", row, changes, actor, "contact"):
                        stats["updated"] += 1
                    else:
                        stats["unchanged"] += 1
                seen.add(cid)
        conn.execute("ROLLBACK" if args.dry_run else "COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    emit(args, {**stats, "rows_read": sum(len(r) for _, _, r in parsed), "dry_run": bool(args.dry_run)})


# --------------------------------------------------------------------------- interactions / drafts

def cmd_interaction_add(args):
    actor = actor_of(args)
    channel, direction = CHANNEL(args.channel), DIRECTION(args.direction)
    at = datetime_(args.at) if args.at else now()
    summary = (args.summary or "").strip()
    if not summary:
        raise CareerError("--summary cannot be empty")
    contact_updates = {}
    if args.stage:
        contact_updates["stage"] = STAGE(args.stage)
    if args.next_action is not None:
        contact_updates["next_action"] = text(args.next_action)
    if args.next_action_date is not None:
        contact_updates["next_action_date"] = date(args.next_action_date)
    conn = connect(args)
    with tx(conn):
        contact = get_row(conn, "contacts", args.contact, "contact", "contact list")
        if args.job:
            get_row(conn, "jobs", args.job, "job", "job list")
        iid = insert_row(conn, "interactions", {
            "contact_id": contact["id"], "job_id": args.job, "at": at, "channel": channel,
            "direction": direction, "summary": summary, "outcome": text(args.outcome or ""),
            "transcript_path": text(args.transcript_path or ""), "draft_path": text(args.draft_path or "")})
        log_event(conn, actor, "interaction", iid, "create", {"contact_id": contact["id"], "channel": channel,
                                                              "direction": direction})
        last = max(filter(None, [contact["last_touch_at"], at]))
        update_row(conn, "contacts", contact, {"last_touch_at": last, **contact_updates}, actor, "contact")
    emit(args, {"id": iid, "contact_id": contact["id"], "last_touch_at": last})


def cmd_interaction_list(args):
    conn = connect(args)
    sql, params = "SELECT * FROM interactions", []
    if args.contact:
        sql, params = sql + " WHERE contact_id=?", [args.contact]
    rows = conn.execute(sql + " ORDER BY at DESC, id DESC LIMIT ?", [*params, args.limit]).fetchall()
    emit(args, rows_to_dicts(rows), ["id", "contact_id", "at", "channel", "direction", "summary", "outcome"])


def cmd_draft_add(args):
    actor, kind = actor_of(args), DRAFT_KIND(args.kind)
    if not args.contact and not args.job:
        raise CareerError("pass --contact <id> (and/or --job <id>) so the draft is linked to someone")
    if not (args.body or "").strip():
        raise CareerError("--body cannot be empty")
    conn = connect(args)
    with tx(conn):
        if args.contact:
            get_row(conn, "contacts", args.contact, "contact", "contact list")
        if args.job:
            get_row(conn, "jobs", args.job, "job", "job list")
        did = insert_row(conn, "drafts", {
            "contact_id": args.contact, "job_id": args.job, "kind": kind, "subject": text(args.subject or ""),
            "body": args.body.strip(), "status": "draft", "created_at": now(),
            "scheduled_for": datetime_(args.scheduled_for) if args.scheduled_for else None})
        log_event(conn, actor, "draft", did, "create", {"contact_id": args.contact, "job_id": args.job, "kind": kind})
    emit(args, {"id": did, "status": "draft"})


def cmd_draft_list(args):
    where, params = [], []
    if args.status:
        where.append("status=?")
        params.append(DRAFT_STATUS(args.status))
    if args.contact:
        where.append("contact_id=?")
        params.append(args.contact)
    if args.job:
        where.append("job_id=?")
        params.append(args.job)
    sql = "SELECT * FROM drafts" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
    rows = connect(args).execute(sql, [*params, args.limit]).fetchall()
    emit(args, rows_to_dicts(rows), ["id", "contact_id", "job_id", "kind", "status", "subject", "scheduled_for"])


def body_sha256(body: str) -> str:
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


def cmd_draft_show(args):
    d = dict(get_row(connect(args), "drafts", args.id, "draft", "draft list"))
    d["body_sha256"] = body_sha256(d["body"])
    emit(args, d)


DRAFT_BODY_MAX_CHARS = 50_000


def cmd_draft_edit(args):
    """Replace the body of a `draft`-status draft, guarded by the sha256 of the body the caller last saw."""
    actor = actor_of(args)
    expected = args.expected_body_sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise CareerError("--expected-body-sha256 must be 64 hex characters (get it from: careerdb draft show <id>)")
    try:
        raw = sys.stdin.read() if args.body_file == "-" else Path(args.body_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise CareerError(f"cannot read --body-file '{args.body_file}': {e}") from None
    new_body = raw.strip()
    if not new_body:
        raise CareerError("new body cannot be empty")
    if len(new_body) > DRAFT_BODY_MAX_CHARS:
        raise CareerError(f"new body is {len(new_body)} characters; the limit is {DRAFT_BODY_MAX_CHARS}")
    if "\x00" in new_body:
        raise CareerError("new body contains a NUL character")
    conn = connect(args)
    with tx(conn):  # status check + hash check + UPDATE + audit event are one write transaction
        row = get_row(conn, "drafts", args.id, "draft", "draft list")
        if row["status"] != "draft":
            raise CareerError(f"draft {row['id']} is '{row['status']}'; only drafts with status 'draft' can be edited")
        old_hash = body_sha256(row["body"])
        if old_hash != expected:
            raise CareerError(f"stale: draft {row['id']} body sha256 is {old_hash}, not the expected {expected}. "
                              f"Re-read it with: careerdb draft show {row['id']}")
        new_hash = body_sha256(new_body)
        result = {"id": row["id"], "dry_run": bool(args.dry_run), "changed": new_hash != old_hash,
                  "old_body_sha256": old_hash, "new_body_sha256": new_hash,
                  "old_length": len(row["body"]), "new_length": len(new_body)}
        if not args.dry_run and result["changed"]:
            conn.execute("UPDATE drafts SET body=? WHERE id=?", (new_body, row["id"]))
            log_event(conn, actor, "draft", row["id"], "edit_body",
                      {"old_sha256": old_hash, "new_sha256": new_hash,
                       "old_length": result["old_length"], "new_length": result["new_length"]})
    emit(args, result)


def cmd_draft_status(args):
    actor, status = actor_of(args), DRAFT_STATUS(args.status)
    conn = connect(args)
    with tx(conn):
        row = get_row(conn, "drafts", args.id, "draft", "draft list")
        update_row(conn, "drafts", row, {"status": status}, actor, "draft")
    emit(args, {"id": row["id"], "old_status": row["status"], "status": status})


# --------------------------------------------------------------------------- today / export / sql

def build_digest(conn, today: dt.date, min_fit: int) -> dict:
    yesterday, week = (today - dt.timedelta(days=1)).isoformat(), (today + dt.timedelta(days=7)).isoformat()
    t = today.isoformat()
    q = lambda sql, *p: rows_to_dicts(conn.execute(sql, p).fetchall())
    job_sel = "SELECT j.id, c.name AS company, j.title, j.location, j.fit_score, j.status, j.deadline, j.url " \
              "FROM jobs j JOIN companies c ON c.id=j.company_id"
    skip = ",".join(f"'{s}'" for s in OPEN_JOB_STATUSES_EXCLUDED_FROM_DEADLINES)
    return {
        "date": t,
        "job_status_counts": {r["status"]: r["n"] for r in
                              q("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status ORDER BY status")},
        "new_high_fit_jobs": q(f"{job_sel} WHERE j.fit_score >= ? AND j.created_at >= ? "
                               "ORDER BY j.fit_score DESC, j.id", min_fit, yesterday),
        "contacts_due": q("SELECT c.id, c.name, co.name AS company, c.stage, c.next_action, c.next_action_date "
                          "FROM contacts c LEFT JOIN companies co ON co.id=c.company_id "
                          "WHERE c.next_action_date IS NOT NULL AND c.next_action_date <= ? AND c.stage != 'dormant' "
                          "ORDER BY c.next_action_date, c.id", t),
        "drafts_pending_review": q("SELECT d.id, d.kind, d.subject, d.contact_id, ct.name AS contact, d.scheduled_for "
                                   "FROM drafts d LEFT JOIN contacts ct ON ct.id=d.contact_id "
                                   "WHERE d.status='draft' ORDER BY d.id"),
        "ready_to_submit": q(f"{job_sel} WHERE j.status='ready_to_submit' ORDER BY j.id"),
        "awaiting_approval": q(f"{job_sel} WHERE j.status='awaiting_approval' ORDER BY j.id"),
        "deadlines_next_7_days": q(f"{job_sel} WHERE j.deadline BETWEEN ? AND ? AND j.status NOT IN ({skip}) "
                                   "ORDER BY j.deadline, j.id", t, week),
    }


def render_digest(d: dict) -> str:
    def section(title, rows, fmt):
        return [f"## {title} ({len(rows)})", *(fmt(r) for r in rows), ""] if rows else [f"## {title} (0)", ""]
    job = lambda r: f"- #{r['id']} {r['company']} - {r['title']} [{r['status']}] fit={r['fit_score']} " \
                    f"deadline={r['deadline']} {r['url']}"
    counts = ", ".join(f"{k}: {v}" for k, v in d["job_status_counts"].items()) or "no jobs yet"
    lines = [f"# careerdb digest {d['date']}", "", f"Jobs by status: {counts}", ""]
    lines += section("New high-fit jobs since yesterday", d["new_high_fit_jobs"], job)
    lines += section("Contacts with due next actions", d["contacts_due"],
                     lambda r: f"- #{r['id']} {r['name']} ({r['company']}) [{r['stage']}] due {r['next_action_date']}: "
                               f"{r['next_action']}")
    lines += section("Drafts pending review", d["drafts_pending_review"],
                     lambda r: f"- draft #{r['id']} {r['kind']} to {r['contact']}: {r['subject']}")
    lines += section("Ready for you to submit", d["ready_to_submit"], job)
    lines += section("Applications awaiting approval", d["awaiting_approval"], job)
    lines += section("Deadlines in the next 7 days", d["deadlines_next_7_days"], job)
    return "\n".join(lines).rstrip()


def cmd_today(args):
    today = dt.date.fromisoformat(date(args.date)) if args.date else dt.date.today()
    digest = build_digest(connect(args), today, args.min_fit)
    print(json.dumps(digest, ensure_ascii=False) if args.json else render_digest(digest))


def cmd_export(args):
    if args.table not in TABLES:
        raise CareerError(f"unknown table '{args.table}'. Allowed: {', '.join(TABLES)}")
    cur = connect(args).execute(f"SELECT * FROM {args.table} ORDER BY 1")
    header = [d[0] for d in cur.description]
    to_stdout = args.out == "-"
    if not to_stdout:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    handle = sys.stdout if to_stdout else open(args.out, "w", newline="", encoding="utf-8")
    try:
        writer = csv.writer(handle)
        writer.writerow(header)
        count = 0
        for row in cur:
            writer.writerow(list(row))
            count += 1
    finally:
        if not to_stdout:
            handle.close()
    if not to_stdout:
        emit(args, {"table": args.table, "rows": count, "out": args.out})


def cmd_events(args):
    """Read the audit log. Agents use this to see what the operator changed in the dashboard."""
    conn = connect(args)
    where, params = [], []
    if args.since:
        since = args.since
        if re.fullmatch(r"\d+[hd]", since):
            delta = dt.timedelta(hours=int(since[:-1])) if since.endswith("h") else dt.timedelta(days=int(since[:-1]))
            since = (dt.datetime.now(dt.timezone.utc) - delta).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            since = datetime_(since)
        where.append("at >= ?")
        params.append(since)
    if args.actor_filter:
        where.append("actor = ?")
        params.append(args.actor_filter)
    if args.entity:
        if args.entity not in ("company", "job", "contact", "interaction", "draft", "job_contact", "contact_link", "form_snapshot"):
            raise CareerError("--entity must be one of: company, job, contact, interaction, draft, job_contact, contact_link, form_snapshot")
        where.append("entity = ?")
        params.append(args.entity)
    if args.entity_id is not None:
        where.append("entity_id = ?")
        params.append(args.entity_id)
    sql = "SELECT * FROM events" + (" WHERE " + " AND ".join(where) if where else "")
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", [*params, args.limit]).fetchall()
    emit(args, rows_to_dicts(rows), ["id", "at", "actor", "entity", "entity_id", "action", "detail"])


def cmd_sql(args):
    query = args.query.strip().rstrip(";").strip()
    if not re.match(r"(select|with)\b", query, re.I):
        raise CareerError("only read-only queries are allowed: the SQL must start with SELECT (or WITH). "
                          "To change data use the careerdb commands (job update, contact update, ...)")
    path = db_path(args)
    if not path.exists():
        raise CareerError(f"database {path} does not exist. Run: careerdb init")
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=1")
        cur = conn.execute(query)
        rows = rows_to_dicts(cur.fetchmany(args.limit + 1))
    except sqlite3.Error as e:
        raise CareerError(f"SQL error: {e}. Tables: {', '.join(TABLES)}. Inspect columns with: "
                          "careerdb sql \"SELECT sql FROM sqlite_master WHERE name='jobs'\"") from None
    finally:
        conn.close()
    truncated = len(rows) > args.limit
    rows = rows[: args.limit]
    emit(args, rows)
    if truncated and not args.json:
        print(f"(truncated to {args.limit} rows; use --limit)")


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable JSON output")
    common.add_argument("--actor", help="who is acting (default: env HERMES_PROFILE)")
    common.add_argument("--dir", help="DB directory (default: env CAREERDB_DIR or " + DEFAULT_DIR + ")")

    root = argparse.ArgumentParser(prog="careerdb", description="Shared career DB for Hermes agents. "
                                   "Every command accepts --json, --actor, --dir.", allow_abbrev=False)
    groups = root.add_subparsers(dest="group", required=True, metavar="<command>")

    def leaf(subs, name, func, help_):
        p = subs.add_parser(name, parents=[common], help=help_, allow_abbrev=False)
        p.set_defaults(func=func)
        return p

    def group(name, help_):
        g = groups.add_parser(name, help=help_)
        return g.add_subparsers(dest="action", required=True, metavar="<action>")

    limit = lambda p, n=50: p.add_argument("--limit", type=int, default=n)

    p = leaf(groups, "serve", cmd_serve, "persistent stdin/stdout worker for the dashboard (JSON lines)")
    p.add_argument("--stdio", action="store_true", help="required: speak the JSON-lines protocol on stdin/stdout")
    leaf(groups, "init", cmd_init, "create the DB and apply migrations")
    leaf(groups, "migrate", cmd_init, "apply pending migrations")

    s = group("company", "companies")
    p = leaf(s, "upsert", cmd_company_upsert, "create or update a company by name")
    p.add_argument("--name", required=True)
    add_field_flags(p, COMPANY_FIELDS)
    p = leaf(s, "list", cmd_company_list, "list companies")
    p.add_argument("--tier")
    p.add_argument("--target-status", help="one of: " + ", ".join(TARGET_STATUS.choices) + ", or none (untriaged)")
    limit(p, 200)
    p = leaf(s, "bulk-update", cmd_company_bulk_update,
             'update many companies in one transaction (all or nothing, max 500): [{"id": 1, "fields": {...}}]')
    p.add_argument("--json-file", required=True, help="JSON body file, or - for stdin")
    p = leaf(s, "contacts", cmd_company_contacts, "people I know at a company (same company or domain), warmest first")
    p.add_argument("company", help="company name or id")

    s = group("job", "job postings")
    p = leaf(s, "add", cmd_job_add, "add a job (returns duplicate:true if it already exists)")
    p.add_argument("--company", required=True, help="company name (auto-created) or id")
    p.add_argument("--status", help=f"initial status (default new): {', '.join(JOB_STATUS.choices)}")
    p.add_argument("--force", action="store_true",
                   help=f"bypass the {DAILY_READY_CAP}/24h cap when --status ready_to_submit (logged as ready_cap_override)")
    add_field_flags(p, JOB_FIELDS)
    p.add_argument("--jd-text-file", help="read the full job description from this file, or - for stdin")
    p = leaf(s, "update", cmd_job_update, "update fields of a job")
    p.add_argument("id", type=int)
    p.add_argument("--company")
    add_field_flags(p, JOB_FIELDS)
    p.add_argument("--jd-text-file", help="read the full job description from this file, or - for stdin")
    p = leaf(s, "status", cmd_job_status, "change job status: " + ", ".join(JOB_STATUS.choices))
    p.add_argument("id", type=int)
    p.add_argument("status")
    p.add_argument("--note", help="reason, stored in the events log")
    p.add_argument("--force", action="store_true",
                   help=f"bypass the {DAILY_READY_CAP}/24h ready_to_submit cap (logged as ready_cap_override)")
    p = leaf(s, "list", cmd_job_list, "list jobs, best fit first")
    p.add_argument("--status", help="one status or comma-separated list")
    p.add_argument("--min-fit", type=int)
    p.add_argument("--company")
    p.add_argument("--since", help="created on/after YYYY-MM-DD")
    p.add_argument("--source", help="only jobs from this source, e.g. linkedin-manual")
    p.add_argument("--with-contacts", action="store_true",
                   help="add a `contacts` column: how many people I know at the job's company")
    limit(p)
    p = leaf(s, "show", cmd_job_show, "show one job in full")
    p.add_argument("id", type=int)
    p = leaf(s, "link", cmd_job_link, "link a contact to a job (referrer, recruiter, ...)")
    p.add_argument("job_id", type=int)
    p.add_argument("contact_id", type=int)
    p.add_argument("--relation")

    s = group("contact", "people (CRM)")
    p = leaf(s, "add", cmd_contact_add, "add a contact (returns duplicate:true if known)")
    p.add_argument("--company", help="company name (auto-created) or id")
    add_field_flags(p, CONTACT_FIELDS)
    p = leaf(s, "update", cmd_contact_update, "update fields of a contact")
    p.add_argument("id", type=int)
    p.add_argument("--company")
    add_field_flags(p, CONTACT_FIELDS)
    p = leaf(s, "bulk-update", cmd_contact_bulk_update,
             'update many contacts in one transaction (all or nothing, max 500): [{"id": 1, "fields": {...}}]')
    p.add_argument("--json-file", required=True, help="JSON body file, or - for stdin")
    p = leaf(s, "show", cmd_contact_show, "show a contact with interactions, drafts, jobs")
    p.add_argument("id", type=int)
    p = leaf(s, "link", cmd_contact_link, "record a relationship between two contacts (A <kind> B)")
    p.add_argument("a", type=int, help="contact id (for introduced_by/referred_by/reports_to: the one who was introduced/referred/reports)")
    p.add_argument("b", type=int, help="the other contact id (the introducer/referrer/manager)")
    p.add_argument("--kind", required=True, help="one of: " + ", ".join(LINK_KINDS.choices))
    p.add_argument("--note")
    p.add_argument("--source", help="where you learned this (URL or short text)")
    p = leaf(s, "unlink", cmd_contact_unlink, "remove a relationship recorded by mistake")
    p.add_argument("a", type=int)
    p.add_argument("b", type=int)
    p.add_argument("--kind", required=True, help="one of: " + ", ".join(LINK_KINDS.choices))
    p = leaf(s, "links", cmd_contact_links, "list a contact's relationships")
    p.add_argument("id", type=int)
    p = leaf(s, "import-linkedin", cmd_contact_import_linkedin,
             "import LinkedIn's data-export Connections.csv (idempotent; --dry-run to preview)")
    p.add_argument("csv_path", metavar="Connections.csv")
    p.add_argument("--dry-run", action="store_true", help="show the summary, change nothing")
    p = leaf(s, "import-linkedin-activity", cmd_contact_import_linkedin_activity,
             "import LinkedIn export activity METADATA (messages: who/when/direction only, no text; invitations; "
             "endorsements) onto known contacts. Idempotent; --dry-run to preview")
    p.add_argument("--messages", metavar="messages.csv")
    p.add_argument("--invitations", metavar="Invitations.csv")
    p.add_argument("--endorsements-given", metavar="Endorsement_Given_Info.csv")
    p.add_argument("--endorsements-received", metavar="Endorsement_Received_Info.csv")
    p.add_argument("--me-url", help="your own LinkedIn profile URL (auto-detected from messages.csv if omitted)")
    p.add_argument("--dry-run", action="store_true", help="show the summary, change nothing")
    p = leaf(s, "import-quip", cmd_contact_import_quip,
             "import Queen's QUIP opt-in intern contact PDFs (cohort from file name; idempotent; --dry-run)")
    p.add_argument("pdf_paths", nargs="+", metavar="QUIP.pdf")
    p.add_argument("--dry-run", action="store_true", help="show the summary, change nothing")
    p = leaf(s, "list", cmd_contact_list, "list contacts")
    p.add_argument("--stage", help="one of: " + ", ".join(STAGE.choices))
    p.add_argument("--type", help="one of: " + ", ".join(CONTACT_TYPE.choices))
    p.add_argument("--company")
    p.add_argument("--due", action="store_true", help="next_action_date is today or earlier")
    p.add_argument("--tag")
    limit(p)

    s = group("interaction", "logged touches with contacts")
    p = leaf(s, "add", cmd_interaction_add, "log an interaction; updates the contact's last touch")
    p.add_argument("--contact", type=int, required=True)
    p.add_argument("--channel", required=True, help="one of: " + ", ".join(CHANNEL.choices))
    p.add_argument("--direction", required=True, help="out (we reached out) or in")
    p.add_argument("--summary", required=True)
    p.add_argument("--job", type=int)
    p.add_argument("--at", help="YYYY-MM-DD or ISO datetime (default now)")
    for name in ("outcome", "transcript-path", "draft-path"):
        p.add_argument("--" + name)
    p.add_argument("--stage", help="also set contact stage")
    p.add_argument("--next-action", help="also set contact next_action")
    p.add_argument("--next-action-date", help="also set contact next_action_date (YYYY-MM-DD)")
    p = leaf(s, "list", cmd_interaction_list, "list interactions")
    p.add_argument("--contact", type=int)
    limit(p)

    s = group("draft", "message drafts (never sent by agents)")
    p = leaf(s, "add", cmd_draft_add, "store a draft for the operator to review")
    p.add_argument("--contact", type=int)
    p.add_argument("--job", type=int)
    p.add_argument("--kind", required=True, help="one of: " + ", ".join(DRAFT_KIND.choices))
    p.add_argument("--subject")
    p.add_argument("--body", required=True)
    p.add_argument("--scheduled-for")
    p = leaf(s, "list", cmd_draft_list, "list drafts")
    p.add_argument("--status", help="one of: " + ", ".join(DRAFT_STATUS.choices))
    p.add_argument("--contact", type=int)
    p.add_argument("--job", type=int)
    limit(p)
    p = leaf(s, "show", cmd_draft_show, "show a full draft")
    p.add_argument("id", type=int)
    p = leaf(s, "edit", cmd_draft_edit, "replace the body of a 'draft'-status draft (hash-guarded; see draft show body_sha256)")
    p.add_argument("id", type=int)
    p.add_argument("--body-file", required=True, help="file with the new body, or - for stdin")
    p.add_argument("--expected-body-sha256", required=True, help="sha256 hex of the current body (draft show -> body_sha256)")
    p.add_argument("--dry-run", action="store_true", help="validate and report; write nothing")
    p = leaf(s, "status", cmd_draft_status, "set draft status: " + ", ".join(DRAFT_STATUS.choices))
    p.add_argument("id", type=int)
    p.add_argument("status")

    s = group("form-snapshot", "application form field schemas captured by the operator's browser extension")
    p = leaf(s, "add", cmd_form_snapshot_add, "store a captured form schema (field descriptors, no values)")
    p.add_argument("job_id", type=int)
    p.add_argument("--origin", required=True, help="https://host of the form page")
    p.add_argument("--fields-file", required=True, help="JSON array of field objects, or - for stdin")
    p = leaf(s, "show", cmd_form_snapshot_show, "latest captured form schema for a job (or --all: list them)")
    p.add_argument("job_id", type=int)
    p.add_argument("--all", action="store_true")

    p = leaf(groups, "today", cmd_today, "daily digest (markdown, or JSON with --json)")
    p.add_argument("--date", help="treat this YYYY-MM-DD as today")
    p.add_argument("--min-fit", type=int, default=70, help="'high fit' threshold (default 70)")
    p = leaf(groups, "export", cmd_export, "export a table to CSV")
    p.add_argument("table", help=", ".join(TABLES))
    p.add_argument("--format", choices=["csv"], default="csv")
    p.add_argument("--out", required=True, help="output path, or - for stdout")
    p = leaf(groups, "events", cmd_events, "read the audit log, newest first (e.g. the operator's dashboard edits)")
    p.add_argument("--since", help="ISO date/datetime, or relative like 24h / 7d")
    p.add_argument("--by", dest="actor_filter", help="only this actor, e.g. operator-dashboard")
    p.add_argument("--entity", help="company, job, contact, interaction, draft, job_contact, contact_link, form_snapshot")
    p.add_argument("--entity-id", type=int)
    limit(p)
    p = leaf(groups, "sql", cmd_sql, "run a read-only SELECT")
    p.add_argument("query")
    limit(p, 200)
    return root


def cmd_serve(args: argparse.Namespace) -> None:
    """`careerdb serve --stdio`: persistent worker for the dashboard (one JSON request line in, one JSON response line out).

    Request  {"argv": [...], "stdin": str|null}   (argv = everything after the program name)
    Response {"rc": int, "out": str, "err": str}
    Each request runs the normal main(argv) with its own captured stdout/stderr/stdin; every command opens (and here, closes)
    its own SQLite connection. Nothing is cached between requests. `serve` cannot be requested from inside serve.
    """
    global _SERVE_CONNS
    if not args.stdio:
        raise CareerError("serve needs --stdio")
    if _SERVE_CONNS is not None:
        raise CareerError("serve cannot be nested")
    real_in, real_out = sys.stdin, sys.stdout
    for stream in (real_in, real_out):
        with contextlib.suppress(Exception):
            stream.reconfigure(encoding="utf-8")

    def reply(rc: int, out: str, err: str) -> None:
        real_out.write(json.dumps({"rc": rc, "out": out, "err": err}) + "\n")  # ensure_ascii: one ASCII line
        real_out.flush()

    for line in real_in:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            argv, stdin = req["argv"], req.get("stdin")
            if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv) or not (stdin is None or isinstance(stdin, str)):
                raise ValueError("bad types")
        except (ValueError, KeyError, TypeError):
            reply(2, "", "serve: bad request")
            continue
        if argv[:1] == ["serve"]:
            reply(2, "", "serve: cannot be nested")
            continue
        out, err = io.StringIO(), io.StringIO()
        _SERVE_CONNS = []
        rc = 1
        try:
            sys.stdin = io.StringIO(stdin or "")
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = main(argv)
                except SystemExit as e:  # argparse errors (2) and --help (0)
                    rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
                except Exception as e:
                    rc = 1
                    err.write(f"error: {type(e).__name__}: {str(e)[:200]}\n")
        finally:
            sys.stdin = real_in
            for conn in _SERVE_CONNS:
                with contextlib.suppress(Exception):
                    conn.close()
            _SERVE_CONNS = None
        reply(rc, out.getvalue(), err.getvalue())


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
        return 0
    except CareerError as e:
        message = str(e)
    except sqlite3.OperationalError as e:
        message = (f"database error: {e}. If it says 'locked', wait a few seconds and retry the same command."
                   if "locked" in str(e) else f"database error: {e}")
    except sqlite3.IntegrityError as e:
        message = f"database constraint failed: {e}"
    if getattr(args, "json", False):
        print(json.dumps({"error": message}, ensure_ascii=False))
    else:
        print(f"error: {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
