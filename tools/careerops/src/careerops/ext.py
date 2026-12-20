"""Chrome extension API support: strict models for fill plans and form snapshots, and confined package file access.

Nothing here trusts the database or the package folder: package_path is agent-written text, fill_plan.json is
agent-written JSON. Both are validated before a byte reaches the extension.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

PLAN_MAX_BYTES = 262_144
PDF_MAX_BYTES = 5 * 1024 * 1024
ROLES = ("resume", "cover_letter", "transcript")
FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()+-]{0,150}\.pdf$")
ORIGIN_RE = re.compile(r"^https?://[^/\s?#]{1,253}$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # keep \t \n \r


class ExtError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


def _s(max_len: int, min_len: int = 0):
    return Annotated[str, StringConstraints(max_length=max_len, min_length=min_len)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)  # unknown keys are dropped, never passed on


def _clean(v: str) -> str:
    if _CTRL.search(v):
        raise ValueError("control characters not allowed")
    return v


class PlanFile(_Strict):
    role: Literal["resume", "cover_letter", "transcript"]
    filename: _s(160, 1)

    @field_validator("filename")
    @classmethod
    def _fn(cls, v):
        if not FILENAME_RE.match(v):
            raise ValueError("filename must be a plain .pdf basename")
        return v


class PlanAnswer(_Strict):
    key: Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,80}$")]
    label: _s(500, 1)
    aliases: Annotated[list[_s(300)], Field(max_length=12)]
    type: Literal["text", "textarea", "select", "radio", "checkbox", "date", "email", "tel", "url"]
    value: _s(5000)
    options_hint: Annotated[list[_s(300)], Field(max_length=30)]
    source: Literal["profile", "story_bank", "package", "stored_answers"]
    confidence: Literal["high", "med", "low"]

    @field_validator("label", "value")
    @classmethod
    def _c(cls, v):
        return _clean(v)


class PlanStandard(_Strict):
    first_name: _s(100) = ""
    last_name: _s(100) = ""
    email: _s(200) = ""
    phone: _s(50) = ""
    linkedin_url: _s(300) = ""
    github_url: _s(300) = ""
    website: _s(300) = ""
    school: _s(200) = ""
    degree: _s(200) = ""
    grad_date: _s(20) = ""
    location: _s(200) = ""


class PlanUnanswered(_Strict):
    label: _s(500)
    reason: _s(500)


class FillPlan(_Strict):
    schema_: Literal["fill_plan/v1"] = Field(alias="schema")
    job_id: Annotated[int, Field(ge=1)]
    company: _s(200)
    title: _s(300)
    apply_url: _s(1000)
    generated_at: _s(40)
    files: Annotated[list[PlanFile], Field(max_length=6)]
    answers: Annotated[list[PlanAnswer], Field(max_length=200)]
    standard: PlanStandard
    unanswered: Annotated[list[PlanUnanswered], Field(max_length=200)]
    notes: _s(5000)

    model_config = ConfigDict(extra="ignore", strict=True, populate_by_name=True)

    @field_validator("apply_url")
    @classmethod
    def _url(cls, v):
        if v and not re.match(r"^https?://[^\s]+$", v):
            raise ValueError("apply_url must be an http(s) link")
        return v

    def public(self) -> dict:
        d = self.model_dump(by_alias=True)
        return d


# ---- form snapshots (field schema only: there is deliberately no value field, and extra keys are rejected)
class SnapField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: _s(300) = ""
    name: _s(200) = ""
    id: _s(200) = ""
    type: _s(40) = ""
    required: bool = False
    options: Annotated[list[_s(200)], Field(max_length=100)] = []
    section: _s(200) = ""


class SnapshotIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    url_origin: _s(300, 8)
    fields: Annotated[list[SnapField], Field(max_length=300)]

    @field_validator("url_origin")
    @classmethod
    def _o(cls, v):
        if not ORIGIN_RE.match(v):
            raise ValueError("url_origin must be scheme://host only")
        return v


# ---- confined file access
def package_dir(root: Path, package_path: str | None) -> Path:
    """The job's package folder, which must be a direct, real (non-symlink) child of the packages root."""
    if not package_path or "\x00" in package_path:
        raise ExtError(404, "no package for this job")
    pp = Path(package_path)
    if pp.name in ("", ".", ".."):
        raise ExtError(404, "bad package path")
    try:
        real_root = root.resolve(strict=True)
        if not pp.is_absolute() or pp.parent not in (root, real_root):
            raise ExtError(404, "package is outside the packages folder")
        st = os.lstat(real_root / pp.name)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise ExtError(404, "package folder is not a plain directory")
    except OSError:
        raise ExtError(404, "package folder not found") from None
    return real_root / pp.name


def read_regular(directory: Path, name: str, max_bytes: int) -> bytes:
    """Read directory/name: single path component, no symlinks (O_NOFOLLOW), regular file, size capped."""
    if "/" in name or name in ("", ".", "..") or "\x00" in name:
        raise ExtError(404, "bad file name")
    try:
        fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise ExtError(404, "file not found") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ExtError(404, "not a regular file")
        if st.st_size > max_bytes:
            raise ExtError(413, "file too large")
        with os.fdopen(fd, "rb", closefd=False) as f:
            data = f.read(max_bytes + 1)
    finally:
        os.close(fd)
    if len(data) > max_bytes:
        raise ExtError(413, "file too large")
    return data


def load_plan(root: Path, package_path: str | None, job_id: int) -> tuple[FillPlan, Path]:
    d = package_dir(root, package_path)
    raw = read_regular(d, "fill_plan.json", PLAN_MAX_BYTES)
    try:
        plan = FillPlan.model_validate(json.loads(raw.decode("utf-8")))
    except (ValueError, UnicodeDecodeError) as e:
        raise ExtError(422, f"fill_plan.json is invalid: {str(e)[:300]}") from None
    if plan.job_id != job_id:
        raise ExtError(422, "fill_plan.json belongs to a different job")
    return plan, d
