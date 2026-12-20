"""Generic bulk update + undo (wave 8, W2).

A page registers a `BulkPage` (see CONTACTS / COMPANIES at the bottom): which careerdb entity, which actions, and how to
resolve "all matching" (its filter Spec in `filters.PAGES`). The route never sees SQL from the client: ids are integers, the
action is looked up in the registry, the value is validated by the action, and "all matching" ids are resolved SERVER-side
from the page's parsed filter state (cap 500). Writes go through `careerdb <entity> bulk-update --json-file -` (one
transaction); its `before` snapshot is stored in the state db and replayed by `POST /bulk/undo/<token>`.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .. import filters as flt
from ..actions import WriteResult
from .writes import _flash

router = APIRouter()
BULK_MAX = 500
CLEAR = "__clear__"


@dataclass(frozen=True)
class BulkAction:
    key: str
    label: str
    kind: str                                   # enum | date | number | tags
    options: tuple[tuple[str, str], ...] = ()   # enum choices (value, label)
    nullable: bool = False                      # enum: offer a "clear" choice; date / number: empty value clears
    clear_label: str = "Clear"
    field: str = ""                             # careerdb field (defaults to key; tags_* use their own key)
    maxv: int = 3650

    def build(self, raw: str) -> dict:
        """-> the `fields` dict for each id. Raises ValueError with a message fit for a toast."""
        raw = (raw or "").strip()
        name = self.field or self.key
        if self.kind == "enum":
            if self.nullable and raw == CLEAR:
                return {name: None}
            if raw not in {v for v, _ in self.options}:
                raise ValueError(f"{self.label}: choose one of the listed values")
            return {name: raw}
        if self.kind == "date":
            if not raw:
                if not self.nullable:
                    raise ValueError(f"{self.label}: pick a date")
                return {name: None}
            try:
                return {name: dt.date.fromisoformat(raw).isoformat()}
            except ValueError:
                raise ValueError(f"{self.label}: use YYYY-MM-DD") from None
        if self.kind == "number":
            if not raw:
                if not self.nullable:
                    raise ValueError(f"{self.label}: enter a number")
                return {name: None}
            if not re.fullmatch(r"\d{1,5}", raw) or int(raw) > self.maxv:
                raise ValueError(f"{self.label}: enter a whole number from 0 to {self.maxv}")
            return {name: int(raw)}
        tags = []
        for t in raw.split(","):
            t = " ".join(t.split()).lower()
            if t and t not in tags:
                tags.append(t)
        if not tags or len(tags) > 20 or any(len(t) > 40 for t in tags):
            raise ValueError("Tags: enter 1-20 comma separated tags, each up to 40 characters")
        return {name: tags}

    def public(self) -> dict:
        opts = list(self.options) + ([(CLEAR, self.clear_label)] if self.kind == "enum" and self.nullable else [])
        return {"key": self.key, "label": self.label, "kind": self.kind, "options": opts, "nullable": self.nullable,
                "maxv": self.maxv}


@dataclass(frozen=True)
class BulkPage:
    page: str                       # key in filters.PAGES and the URL: /bulk/<page>
    entity: str                     # "contact" | "company": careerdb entity
    noun: str                       # "contacts" (toast text)
    actions: tuple[BulkAction, ...]
    spec_page: str = ""             # filters.PAGES key for all-matching (defaults to `page`)
    cli: tuple[str, ...] = field(default=())

    @property
    def argv(self) -> tuple[str, ...]:
        return self.cli or (self.entity, "bulk-update")

    def action(self, key: str) -> BulkAction | None:
        return next((a for a in self.actions if a.key == key), None)


BULK: dict[str, BulkPage] = {}


def register_bulk(bp: BulkPage) -> BulkPage:
    """Register a page's bulk actions (W3/W4 may replace contacts / companies with their own set)."""
    BULK[bp.page] = bp
    return bp


def bulk_actions(page: str) -> list[dict]:
    """Template global: the registered actions of a page as plain dicts (for the bulk_bar macro)."""
    bp = BULK.get(page)
    return [a.public() for a in bp.actions] if bp else []


def _fail(request: Request, msg: str, status: int = 422):
    return _flash(request, WriteResult(ok=False, message=msg), status)


async def _resolve_all(request: Request, bp: BulkPage, query: str) -> list[int] | None:
    """Ids of every row matching the page's filters (parsed server-side from `query`), or None when over the cap."""
    spec = flt.PAGES[bp.spec_page or bp.page]
    pairs = parse_qsl(query[:4000], keep_blank_values=True, max_num_fields=200)
    state = flt.parse(pairs, spec)
    where, params = flt.to_sql(state, spec)
    bw, bparams = spec.base_where(dict(pairs)) if spec.base_where else ("1=1", [])
    rows = await request.app.state.repo.career(
        f"SELECT {spec.id_sql} AS id FROM {spec.from_sql} WHERE {bw} AND {where} LIMIT ?", [*bparams, *params, BULK_MAX + 1])
    return None if len(rows) > BULK_MAX else [int(r["id"]) for r in rows]


@router.post("/bulk/undo/{token}")
async def bulk_undo(request: Request, token: str):
    store = request.app.state.state
    rec = store.get_bulk(token)
    bp = BULK.get(rec["page"]) if rec else None
    if not rec or not bp:
        return _fail(request, "Nothing to undo (it may have expired).", 404)
    result = await request.app.state.db.run(*bp.argv, "--json-file", "-", stdin=json.dumps(rec["before"]))
    if not result.ok:
        return _fail(request, f"Undo failed: {result.message}")
    store.drop_bulk(token)
    request.app.state.live.poke()
    return JSONResponse({"ok": True, "message": f"Undone: restored {len(rec['before'])} {bp.noun}"}, headers={"Cache-Control": "no-store"})


@router.post("/bulk/{page}")
async def bulk_apply(request: Request, page: str):
    bp = BULK.get(page)
    if not bp:
        return _fail(request, "Unknown page", 404)
    form = await request.form()
    action = bp.action(str(form.get("action", "")))
    if not action:
        return _fail(request, "Choose an action first")
    try:
        patch = action.build(str(form.get("value", "")))
    except ValueError as e:
        return _fail(request, str(e))
    if form.get("all_matching") == "1":
        ids = await _resolve_all(request, bp, str(form.get("query", "")))
        if ids is None:
            return _fail(request, f"More than {BULK_MAX} {bp.noun} match. Narrow the filter first.")
        expect = str(form.get("expect", ""))
        if expect.isdigit() and int(expect) != len(ids):
            return _fail(request, f"The list changed ({len(ids)} match now, you saw {expect}). Reload and try again.", 409)
    else:
        ids = []
        for v in form.getlist("ids")[:BULK_MAX + 1]:
            if isinstance(v, str) and v.isdigit() and int(v) not in ids:
                ids.append(int(v))
        if len(form.getlist("ids")) > BULK_MAX:
            return _fail(request, f"Select at most {BULK_MAX} {bp.noun} at a time.")
    if not ids:
        return _fail(request, f"No {bp.noun} selected")
    result = await request.app.state.db.run(*bp.argv, "--json-file", "-",
                                            stdin=json.dumps([{"id": i, "fields": patch} for i in ids]))
    if not result.ok:
        return _fail(request, result.message)
    before = result.data.get("before") or []
    changed = int(result.data.get("changed", len(before)))
    token = request.app.state.state.put_bulk(page, before) if before else None
    request.app.state.live.poke()
    if changed:
        msg = f"{action.label}: updated {changed} {bp.noun}" + ("" if changed == len(ids) else f" ({len(ids) - changed} already had it)")
    else:
        msg = f"Nothing to change: all {len(ids)} {bp.noun} already match"
    return JSONResponse({"ok": True, "changed": changed, "count": len(ids), "message": msg, "undo": token},
                        headers={"Cache-Control": "no-store"})


# ----------------------------------------------------------------------------- registrations (drafts for W3 / W4 to refine)

def _opts(values, labels: dict | None = None) -> tuple[tuple[str, str], ...]:
    return tuple((v, (labels or {}).get(v, v.replace("_", " "))) for v in values)


def _register_defaults() -> None:
    from .. import queries as q
    tag_add = BulkAction("tags_add", "Add tags", "tags")
    tag_rm = BulkAction("tags_remove", "Remove tags", "tags")
    register_bulk(BulkPage("contacts", "contact", "contacts", (
        BulkAction("stage", "Set stage", "enum", _opts(q.STAGES)),
        BulkAction("warmth", "Set warmth", "enum", _opts(q.WARMTH)),
        BulkAction("next_action_date", "Set next action date", "date", nullable=True),
        BulkAction("keep_in_touch_days", "Set keep-in-touch (days)", "number", nullable=True),
        tag_add, tag_rm)))
    register_bulk(BulkPage("companies", "company", "companies", (
        BulkAction("target_status", "Set target status", "enum", _opts(flt.TARGET_STATUSES), nullable=True, clear_label="Untriaged"),
        BulkAction("priority", "Set priority", "enum", (("1", "High"), ("2", "Medium"), ("3", "Low")), nullable=True,
                   clear_label="No priority"),
        tag_add, tag_rm)))


_register_defaults()
