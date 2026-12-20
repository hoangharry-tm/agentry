"""CRM writes. The careerdb CLI is the only write path; input is validated with Pydantic first."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .settings import Settings

Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]

UI_JOB_STATUSES = ("shortlisted", "skipped", "closed", "rejected", "interviewing", "offer")
SUBMITTABLE = ("ready_to_submit", "awaiting_approval")
UI_DRAFT_STATUSES = ("approved", "discarded")
STAGE = Literal["identified", "contacted", "replied", "call_booked", "call_done", "referral_asked", "referred", "dormant"]
WARMTH = Literal["cold", "warm", "hot"]
CHANNEL = Literal["email", "call", "linkedin", "coffee_chat", "event", "other"]
DIRECTION = Literal["out", "in"]
LINK_KIND = Literal["introduced_by", "knows", "former_colleague", "referred_by", "reports_to", "classmate"]


def _date(v: str | None) -> str | None:
    if v in (None, ""):
        return None
    try:
        return dt.date.fromisoformat(v).isoformat()
    except ValueError:
        raise ValueError("use YYYY-MM-DD") from None


class Form(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class JobStatusForm(Form):
    status: Literal["shortlisted", "skipped", "closed", "rejected", "interviewing", "offer"]
    note: Short = ""


class JobNotesForm(Form):
    notes: Long = ""


class JobEditForm(Form):
    """Edit drawer: optional status change (+ note) and notes in one submit. Unchanged notes are not rewritten."""
    status: Literal["shortlisted", "skipped", "closed", "rejected", "interviewing", "offer"] | None = None
    note: Short = ""
    notes: Long | None = None
    o_notes: str | None = None

    @field_validator("status", mode="before")
    @classmethod
    def _blank_status(cls, v):
        return None if v == "" else v


JD_MAX = 20_000
_HTTP_RE = re.compile(r"https?://[^\s]+$", re.I)


class JobAddForm(Form):
    """Add-job drawer (the operator pastes a job he found on LinkedIn). Always stored with source linkedin-manual."""
    company: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    location: Short = ""
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]
    apply_url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
    jd_text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=JD_MAX)] = ""

    @field_validator("url", "apply_url")
    @classmethod
    def _http(cls, v):
        if v and not _HTTP_RE.match(v):
            raise ValueError("enter a full link starting with https://")
        return v

    @field_validator("company")
    @classmethod
    def _company(cls, v):
        if v.isdigit():
            raise ValueError("enter the company name, not a number")
        return v


class DraftStatusForm(Form):
    status: Literal["approved", "discarded"]


CONTACT_EDIT_FIELDS = ("stage", "warmth", "next_action", "next_action_date", "notes", "tags", "title", "email",
                       "linkedin_url", "school", "location", "shared_ties")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+$")


class ContactEditForm(Form):
    stage: STAGE | None = None
    warmth: WARMTH | None = None
    next_action: Short | None = None
    next_action_date: str | None = None
    notes: Long | None = None
    tags: Short | None = None
    title: Short | None = None
    email: Short | None = None
    linkedin_url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None
    school: Short | None = None
    location: Short | None = None
    shared_ties: Short | None = None
    o_stage: str | None = None
    o_warmth: str | None = None
    o_next_action: str | None = None
    o_next_action_date: str | None = None
    o_notes: str | None = None
    o_tags: str | None = None
    o_title: str | None = None
    o_email: str | None = None
    o_linkedin_url: str | None = None
    o_school: str | None = None
    o_location: str | None = None
    o_shared_ties: str | None = None

    @field_validator("stage", "warmth", mode="before")
    @classmethod
    def _blank_enum(cls, v):
        return None if v == "" else v

    @field_validator("next_action_date")
    @classmethod
    def _d(cls, v):
        return "" if v == "" else _date(v)

    @field_validator("tags")
    @classmethod
    def _tags(cls, v):
        if v is not None and any(len(t.strip()) > 40 for t in v.split(",")):
            raise ValueError("each tag must be at most 40 characters")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        if v and not _EMAIL_RE.match(v):
            raise ValueError("enter an email like name@example.com")
        return v

    @field_validator("linkedin_url")
    @classmethod
    def _url(cls, v):
        if v and not re.match(r"https?://[^\s]+$", v, re.I):
            raise ValueError("enter a full link starting with https://")
        return v


class ContactLinkForm(Form):
    other: int = Field(ge=1)
    kind: LINK_KIND
    note: Short = ""


class ContactUnlinkForm(Form):
    a: int = Field(ge=1)
    b: int = Field(ge=1)
    kind: LINK_KIND


class CadenceForm(Form):
    """Keep-in-touch popover: default by warmth, a preset, a custom number of days, or never remind (0)."""
    choice: Literal["default", "14", "30", "60", "90", "custom", "never"]
    custom: int | None = Field(default=None, ge=1, le=3650)

    @field_validator("custom", mode="before")
    @classmethod
    def _blank(cls, v):
        return None if v == "" else v

    def days(self) -> str:
        """Value for --keep-in-touch-days ('' = back to the default by warmth)."""
        if self.choice == "default":
            return ""
        if self.choice == "never":
            return "0"
        if self.choice == "custom":
            if self.custom is None:
                raise ValueError("enter a number of days from 1 to 3650")
            return str(self.custom)
        return self.choice


class LinkEditForm(Form):
    """Inline edit of one connection: change its kind and/or note (a, b, kind identify the stored link)."""
    a: int = Field(ge=1)
    b: int = Field(ge=1)
    kind: LINK_KIND
    new_kind: LINK_KIND
    note: Short = ""


class NewLinkForm(Form):
    """Add a person who is not in the CRM yet and link them to this contact in one request."""
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    company: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200)] = ""
    kind: LINK_KIND
    note: Short = ""


class NextActionForm(Form):
    """Quick next-action buttons: done clears it; snooze moves the date to today + N days."""
    op: Literal["done", "snooze_3", "snooze_7"]
    o_next_action: str | None = None
    o_next_action_date: str | None = None


class InteractionForm(Form):
    channel: CHANNEL
    direction: DIRECTION
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    outcome: Short = ""
    job: int | None = Field(default=None, ge=1)
    at: str | None = None
    stage: STAGE | None = None
    next_action: Short | None = None
    next_action_date: str | None = None

    @field_validator("job", "stage", "at", "next_action", "next_action_date", mode="before")
    @classmethod
    def _blank(cls, v):
        return None if v == "" else v

    @field_validator("at", "next_action_date")
    @classmethod
    def _d(cls, v):
        return _date(v)


# ---- companies (wave 8, W4) ----
COMPANY_TARGET_STATUS = Literal["researching", "targeting", "applying", "interviewing", "paused", "not_a_fit"]
COMPANY_EDIT_FIELDS = ("target_status", "priority", "tier", "industry", "location", "tags", "why_interested", "domain",
                       "ats_type", "ats_slug", "careers_url", "notes")


class CompanyEditForm(Form):
    """Company edit drawer + the status / priority popovers. A field left out (None) is not touched; `o_<field>` is the value the
    form was rendered with, so a field that did not change is not rewritten over a newer agent edit."""
    target_status: COMPANY_TARGET_STATUS | Literal[""] | None = None   # "" = untriaged (cleared through bulk-update)
    priority: Literal["", "1", "2", "3"] | None = None
    tier: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None
    industry: Short | None = None
    location: Short | None = None
    tags: Short | None = None
    why_interested: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    domain: Short | None = None
    ats_type: Literal["", "greenhouse", "lever", "ashby", "workday", "other"] | None = None
    ats_slug: Short | None = None
    careers_url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None
    notes: Long | None = None
    o_target_status: str | None = None
    o_priority: str | None = None
    o_tier: str | None = None
    o_industry: str | None = None
    o_location: str | None = None
    o_tags: str | None = None
    o_why_interested: str | None = None
    o_domain: str | None = None
    o_ats_type: str | None = None
    o_ats_slug: str | None = None
    o_careers_url: str | None = None
    o_notes: str | None = None

    @field_validator("tags")
    @classmethod
    def _tags(cls, v):
        if v is not None and any(len(t.strip()) > 40 for t in v.split(",")):
            raise ValueError("each tag must be at most 40 characters")
        return v

    @field_validator("careers_url")
    @classmethod
    def _careers(cls, v):
        if v and not re.match(r"https?://[^\s]+$", v, re.I):
            raise ValueError("enter a full link starting with https://")
        return v


class WriteResult(BaseModel):
    ok: bool
    message: str
    data: dict = {}


# Commands that are NOT safe to run twice. If the worker dies after the request was sent we cannot know whether it was
# applied, so these are never retried through the one-shot path (everything else is idempotent or de-duplicated by careerdb).
_NOT_RETRYABLE = {("interaction", "add")}
_WORKER_LINE_LIMIT = 16 * 1024 * 1024


class _WorkerFailed(Exception):
    """The persistent worker misbehaved. `maybe_applied`: the request had been fully written before the failure."""

    def __init__(self, maybe_applied: bool):
        super().__init__()
        self.maybe_applied = maybe_applied


class CareerDB:
    def __init__(self, settings: Settings):
        self.s = settings
        self._lock = asyncio.Lock()
        self._worker: asyncio.subprocess.Process | None = None

    def _env(self, actor: str | None) -> dict[str, str]:
        return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "CAREERDB_DIR": str(self.s.careerdb_dir),
                "HERMES_PROFILE": actor or self.s.actor, "LANG": "C.UTF-8"}

    async def run(self, *args: str, stdin: str | None = None, actor: str | None = None) -> WriteResult:
        """argv-list subprocess, no shell, serialized, timeout; JSON result or error parsed. `stdin` is fed to the CLI.

        Normally the call goes to ONE long-lived `careerdb serve --stdio` child (same code path as the CLI, no per-call
        interpreter start); the one-shot spawn is the fallback and the `CAREEROPS_CAREERDB_WORKER=0` mode.
        """
        if self.s.dev and self.s.dev_fail_writes:  # dev-only switch for exercising the optimistic-UI rollback
            await asyncio.sleep(0.4)
            return WriteResult(ok=False, message="Simulated write failure (dev)")
        tail = [*args, "--json", "--actor", actor or self.s.actor, "--dir", str(self.s.careerdb_dir)]
        async with self._lock:
            if self.s.careerdb_worker:
                try:
                    got = await self._via_worker(tail, stdin, actor)
                except _WorkerFailed as e:
                    if e.maybe_applied and tuple(args[:2]) in _NOT_RETRYABLE:
                        return WriteResult(ok=False, message="careerdb stopped while saving; the change may not have been saved")
                    got = None  # not applied (or safe to repeat): do it once through the one-shot path
                if got is not None:
                    return self._result(*got)
            got = await self._one_shot(tail, stdin, actor)
        return got if isinstance(got, WriteResult) else self._result(*got)

    @staticmethod
    def _result(rc: int, out: str, err: str) -> WriteResult:
        text = out.strip()
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        if rc != 0 or (isinstance(data, dict) and "error" in data):
            msg = data.get("error") if isinstance(data, dict) else None
            return WriteResult(ok=False, message=msg or err.strip()[:300] or "careerdb failed")
        return WriteResult(ok=True, message="Saved", data=data if isinstance(data, dict) else {})

    async def _one_shot(self, tail: list[str], stdin: str | None, actor: str | None):
        try:
            proc = await asyncio.create_subprocess_exec(
                self.s.careerdb_bin, *tail, stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=self._env(actor))
            try:
                out, err = await asyncio.wait_for(
                    proc.communicate(None if stdin is None else stdin.encode("utf-8")), timeout=self.s.write_timeout)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                return WriteResult(ok=False, message="careerdb timed out; the change may not have been saved")
        except OSError:
            return WriteResult(ok=False, message="careerdb could not be started")
        return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    # ---- persistent worker (caller holds the lock)
    async def _kill_worker(self) -> None:
        proc, self._worker = self._worker, None
        if proc is None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(proc.wait(), 5)

    async def _via_worker(self, tail: list[str], stdin: str | None, actor: str | None):
        """(rc, out, err) from the worker; WriteResult-shaped timeout is returned as a 3-tuple-compatible failure.

        Retry rules (see run): a failure BEFORE the request is fully written (spawn error, dead child, broken pipe) was
        certainly not applied. After it was written, EOF / garbage means the command may or may not have run: raised with
        maybe_applied=True. A TIMEOUT is never retried (the write may still land): same error text as the one-shot path.
        """
        proc = self._worker
        if proc is not None and proc.returncode is not None:  # died while idle: not a failure of this call
            await self._kill_worker()
            proc = None
        if proc is None:
            try:
                proc = await asyncio.create_subprocess_exec(
                    self.s.careerdb_bin, "serve", "--stdio", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, env=self._env(actor), limit=_WORKER_LINE_LIMIT)
            except OSError:
                raise _WorkerFailed(False) from None
            self._worker = proc
        line = (json.dumps({"argv": tail, "stdin": stdin}) + "\n").encode("utf-8")
        sent = False
        try:
            proc.stdin.write(line)
            await proc.stdin.drain()
            sent = True
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=self.s.write_timeout)
        except TimeoutError:
            await self._kill_worker()
            return 1, json.dumps({"error": "careerdb timed out; the change may not have been saved"}), ""
        except (ConnectionError, ValueError):  # broken pipe / reset, or a reply line over the size limit
            await self._kill_worker()
            raise _WorkerFailed(sent) from None
        except BaseException:  # cancelled mid-exchange: a late reply would be read as the answer to the NEXT call
            await self._kill_worker()
            raise
        try:
            msg = json.loads(raw) if raw else None
            if not (isinstance(msg, dict) and isinstance(msg.get("rc"), int) and isinstance(msg.get("out"), str)
                    and isinstance(msg.get("err"), str)):
                raise ValueError("bad reply")
        except ValueError:
            await self._kill_worker()
            raise _WorkerFailed(True) from None
        return msg["rc"], msg["out"], msg["err"]

    async def close(self) -> None:
        """App shutdown: end the worker (EOF on its stdin stops it); kill it if it does not exit promptly."""
        async with self._lock:
            proc = self._worker
            if proc is None:
                return
            with contextlib.suppress(Exception):
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
                self._worker = None
            except Exception:
                await self._kill_worker()

    # ---- typed operations
    async def job_status(self, jid: int, f: JobStatusForm) -> WriteResult:
        args = ["job", "status", str(jid), f.status]
        if f.note:
            args.append(f"--note={f.note}")
        return await self.run(*args)

    async def job_notes(self, jid: int, f: JobNotesForm) -> WriteResult:
        return await self.run("job", "update", str(jid), f"--notes={f.notes}")

    async def job_edit(self, jid: int, f: JobEditForm) -> WriteResult:
        done: list[str] = []
        if f.status:
            r = await self.job_status(jid, JobStatusForm(status=f.status, note=f.note))
            if not r.ok:
                return r
            done.append("status")
        if f.notes is not None and (f.o_notes is None or (f.o_notes or "") != (f.notes or "")):
            r = await self.job_notes(jid, JobNotesForm(notes=f.notes))
            if not r.ok:
                return r
            done.append("notes")
        if not done:
            return WriteResult(ok=True, message="No changes to save")  # a no-op is not an error (no 422)
        return WriteResult(ok=True, message="Saved " + " and ".join(done))

    async def job_add(self, f: JobAddForm) -> WriteResult:
        args = ["job", "add", f"--company={f.company}", f"--title={f.title}", f"--url={f.url}",
                "--source=linkedin-manual"]
        if f.location:
            args.append(f"--location={f.location}")
        if f.apply_url:
            args.append(f"--apply-url={f.apply_url}")
        if f.jd_text:
            args += ["--jd-text-file", "-"]
        r = await self.run(*args, stdin=f.jd_text or None)
        if r.ok and r.data.get("duplicate"):
            return WriteResult(ok=False, message=f"That job is already saved (job {r.data.get('id')}).", data=r.data)
        return r

    async def job_submitted(self, jid: int, actor: str | None = None) -> WriteResult:
        return await self.run("job", "status", str(jid), "applied", "--note=Marked submitted by the operator", actor=actor)

    async def draft_status(self, did: int, f: DraftStatusForm) -> WriteResult:
        return await self.run("draft", "status", str(did), f.status)

    async def contact_update(self, cid: int, f: ContactEditForm) -> WriteResult:
        args = ["contact", "update", str(cid)]
        for name in CONTACT_EDIT_FIELDS:
            new, orig = getattr(f, name), getattr(f, "o_" + name)
            if new is None:
                continue
            if orig is not None and (orig or "") == (new or ""):
                continue  # unchanged since the form was rendered: don't overwrite newer agent edits
            args.append(f"--{name.replace('_', '-')}={new}")
        if len(args) == 3:
            return WriteResult(ok=True, message="No changes to save")  # a no-op is not an error (no 422)
        return await self.run(*args)

    async def interaction_add(self, cid: int, f: InteractionForm) -> WriteResult:
        args = ["interaction", "add", f"--contact={cid}", f"--channel={f.channel}", f"--direction={f.direction}",
                f"--summary={f.summary}"]
        if f.outcome:
            args.append(f"--outcome={f.outcome}")
        if f.job:
            args.append(f"--job={f.job}")
        if f.at:
            args.append(f"--at={f.at}")
        if f.stage:
            args.append(f"--stage={f.stage}")
        if f.next_action is not None:
            args.append(f"--next-action={f.next_action}")
        if f.next_action_date is not None:
            args.append(f"--next-action-date={f.next_action_date}")
        return await self.run(*args)

    async def contact_link(self, cid: int, f: ContactLinkForm) -> WriteResult:
        if f.other == cid:
            return WriteResult(ok=False, message="A contact cannot be linked to itself")
        args = ["contact", "link", str(cid), str(f.other), f"--kind={f.kind}"]
        if f.note:
            args.append(f"--note={f.note}")
        return await self.run(*args)

    async def contact_unlink(self, f: ContactUnlinkForm) -> WriteResult:
        return await self.run("contact", "unlink", str(f.a), str(f.b), f"--kind={f.kind}")

    async def company_update(self, cid: int, name: str, f: CompanyEditForm) -> WriteResult:
        """Changed fields through `company upsert --name` (CLI validation; an empty value clears a field, incl. status/ATS)."""
        args = ["company", "upsert", f"--name={name}"]
        for fld in COMPANY_EDIT_FIELDS:
            new, orig = getattr(f, fld), getattr(f, "o_" + fld)
            if new is None or (orig is not None and (orig or "") == (new or "")):
                continue
            args.append(f"--{fld.replace('_', '-')}={new}")
        if len(args) == 3:
            return WriteResult(ok=True, message="No changes to save")  # a no-op is not an error (no 422)
        return await self.run(*args)

    async def contact_cadence(self, cid: int, f: CadenceForm) -> WriteResult:
        return await self.run("contact", "update", str(cid), f"--keep-in-touch-days={f.days()}")

    async def contact_link_edit(self, f: LinkEditForm) -> WriteResult:
        """Link first, then unlink the old kind (never loses the connection if the second step fails)."""
        args = ["contact", "link", str(f.a), str(f.b), f"--kind={f.new_kind}"]
        if f.note:
            args.append(f"--note={f.note}")
        r = await self.run(*args)
        if not r.ok or f.new_kind == f.kind:
            return r
        return await self.run("contact", "unlink", str(f.a), str(f.b), f"--kind={f.kind}")

    async def contact_add_link(self, cid: int, f: NewLinkForm) -> WriteResult:
        args = ["contact", "add", f"--name={f.name}"]
        if f.company:
            args.append(f"--company={f.company}")
        r = await self.run(*args)
        if not r.ok:
            return r
        other = int(r.data.get("id") or 0)
        if other == cid:
            return WriteResult(ok=False, message="That is this contact")
        linked = await self.contact_link(cid, ContactLinkForm(other=other, kind=f.kind, note=f.note))
        if linked.ok:
            note = "Linked existing contact" if r.data.get("duplicate") else "Added contact and linked"
            return WriteResult(ok=True, message=note, data={"id": other})
        return linked
