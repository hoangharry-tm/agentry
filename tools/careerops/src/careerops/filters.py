"""Filter engine (wave 8, W2): one registry, one parser, one SQL builder for every list page.

Security model (read this before changing anything):
  * Nothing from the URL is ever SQL. Columns and operators come only from the page's `Spec` (constants in this file or in
    a page module); a user supplies keys (looked up in the spec, unknown ones ignored), an operator (checked against the
    kind's whitelist) and VALUES, which are always bound parameters.
  * LIKE values are escaped (`\\`, `%`, `_`) and always carry `ESCAPE '\\'`; `*` and `?` in a value are translated to `%` / `_`
    AFTER escaping, so the only wildcards are the ones the user typed on purpose.
  * Values are capped (20 per field, 200 chars each, 500 chars of query text); numbers and dates are parsed, not echoed.
  * Saved views and bulk selection store/serialise the PARSED state (`canonical_query`), never the raw query string.

Public API: Field, Spec, Cond, FilterState, parse, to_sql, chips, facets, describe, serialize, canonical_query,
register_page / PAGES, op_choices, OP_WORDS.  Page specs: JOB_SPEC, ACTIVITY_SPEC (+ ACTIVITY_KANBAN_SPEC), CONTACT_SPEC and
COMPANY_SPEC (drafts that W3 / W4 refine).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import urlencode

MAX_VALUES = 20
MAX_LEN = 200
MAX_Q = 500
MAX_DAYS = 3650

OPS: dict[str, tuple[str, ...]] = {
    "enum": ("any", "none", "empty", "not_empty"),
    "tags": ("any", "all", "none", "empty", "not_empty"),
    "text": ("contains", "not_contains", "is", "starts", "matches", "empty", "not_empty"),
    "date": ("on", "before", "after", "between", "last", "next", "overdue", "empty", "not_empty"),
    "number": ("eq", "gte", "lte", "between", "empty", "not_empty"),
    "bool": ("is",),
}
NO_VALUE_OPS = frozenset({"empty", "not_empty", "overdue"})

# Labels inside operator <select>s (chips use the cardinality-aware wording in `_op_phrase`).
OP_WORDS: dict[str, dict[str, str]] = {
    "enum": {"any": "is any of", "none": "is none of", "empty": "is empty", "not_empty": "has a value"},
    "tags": {"any": "has any of", "all": "has all of", "none": "has none of", "empty": "has no tags", "not_empty": "has tags"},
    "text": {"contains": "contains", "not_contains": "does not contain", "is": "is", "starts": "starts with",
             "matches": "matches (* ?)", "empty": "is empty", "not_empty": "is not empty"},
    "date": {"on": "on", "before": "before", "after": "after", "between": "between", "last": "in the last (days)",
             "next": "in the next (days)", "overdue": "is overdue", "empty": "is not set", "not_empty": "is set"},
    "number": {"eq": "is", "gte": "at least", "lte": "at most", "between": "between", "empty": "is empty", "not_empty": "has a value"},
    "bool": {"is": "is"},
}

_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REL = re.compile(r"^[+-]\d{1,4}d$")
_DAYS = re.compile(r"^(\d{1,4})d?$")
_NUM = re.compile(r"^-?\d{1,12}$")
_TRUE, _FALSE = {"1", "true", "yes", "y", "on"}, {"0", "false", "no", "n", "off"}


# ----------------------------------------------------------------------------- registry

def norm_options(options) -> tuple[tuple[str, str], ...]:
    """str | (value, label) | {id, name} | object with .id/.name  ->  ((value, label), ...)."""
    out = []
    for o in options or ():
        if isinstance(o, str):
            out.append((o, o.replace("_", " ")))
        elif isinstance(o, Mapping):
            out.append((str(o.get("id", o.get("value"))), str(o.get("name", o.get("label", o.get("id"))))))
        elif hasattr(o, "id") and hasattr(o, "name"):
            out.append((str(o.id), str(o.name)))
        else:
            out.append((str(o[0]), str(o[1])))
    return tuple(out)


@dataclass(frozen=True)
class Field:
    """One filterable thing. `sql` is a trusted constant expression (column, CASE, predicate for bool)."""
    key: str
    label: str
    sql: str
    kind: str                        # enum | tags | text | date | number | bool | relation
    options: tuple = ()              # ((value, label), ...); enum/tags/relation-of-enum
    join: str | None = None          # extra JOIN the SQL needs, for pages that join conditionally
    inner: str | None = None         # relation: the kind of the linked attribute (its operators apply)
    aliases: tuple[str, ...] = ()    # other URL / inline keys ("touched" for last_touch)
    strict: bool = False             # enum: values must come from `options`
    coerce: str | None = None        # "int": values are integer ids
    date_only: bool = False          # column holds YYYY-MM-DD (no substr needed)
    future: bool = False             # date: "<7d" / "30d" look forward (deadlines) instead of back
    incl: bool = False               # date: before/after include the boundary ("since")
    default_op: str | None = None
    ops: tuple[str, ...] | None = None
    group: str = ""                  # for the "+ Filter" menu

    def __post_init__(self):
        object.__setattr__(self, "options", norm_options(self.options))

    @property
    def vkind(self) -> str:
        return self.inner or self.kind

    @property
    def op_list(self) -> tuple[str, ...]:
        return self.ops or OPS[self.vkind]

    @property
    def dflt(self) -> str:
        return self.default_op or self.op_list[0]

    def label_of(self, value: str) -> str:
        for v, label in self.options:
            if v == value:
                return label
        return value


@dataclass(frozen=True)
class Spec:
    page: str
    base: str                                   # "/jobs"
    fields: tuple[Field, ...]
    text: tuple[str, ...] = ()                  # SQL expressions the free text searches
    from_sql: str = ""                          # "jobs j JOIN companies co ON co.id=j.company_id" (facets, all-matching)
    id_sql: str = ""                            # "j.id" (bulk all-matching)
    legacy: Callable[[dict], dict] | None = None  # old URL params -> new params (pure)
    persist: tuple[str, ...] = ()               # non-filter params kept in saved views (view, sort, dir, layout)
    base_where: Callable[[Mapping], tuple[str, list]] | None = None  # built-in view clause for the page
    _index: dict = field(default_factory=dict, init=False, repr=False, compare=False, hash=False)

    def __post_init__(self):
        object.__setattr__(self, "fields", tuple(self.fields))
        for f in self.fields:
            self._index[f.key.lower()] = f
        for f in self.fields:
            for a in f.aliases:
                self._index.setdefault(a.lower(), f)

    def get(self, key: str) -> Field | None:
        return self._index.get(key.lower())

    def bind(self, **options) -> Spec:
        """A copy with option lists attached (company names, seasons...). Dotted keys: `company__target_status=[...]`."""
        fixed = {k.replace("__", "."): v for k, v in options.items()}
        return replace(self, fields=tuple(
            replace(f, options=norm_options(fixed[f.key])) if f.key in fixed else f for f in self.fields))

    def filter_keys(self) -> set[str]:
        keys = {"q", "page"}
        for f in self.fields:
            for k in (f.key, *f.aliases):
                keys |= {k, k + ".op", k + ".to"}
        return keys | set(_legacy_keys(self))


def _legacy_keys(spec: Spec) -> list[str]:
    return list(getattr(spec.legacy, "keys", ())) if spec.legacy else []


# ----------------------------------------------------------------------------- state

@dataclass(frozen=True)
class Cond:
    field: Field
    op: str
    values: tuple[str, ...] = ()
    src: str | None = None           # the inline token this came from (None = URL params)


@dataclass(frozen=True)
class FilterState:
    conds: tuple[Cond, ...] = ()
    text: str = ""
    q: str = ""                      # raw `q` as typed (inline tokens included)
    words: tuple[str, ...] = ()      # the free-text tokens exactly as typed (a chip's x removes these from `q`)

    @property
    def active(self) -> bool:
        return bool(self.conds or self.text)

    @property
    def count(self) -> int:
        return len(self.conds) + (1 if self.text else 0)

    def cond(self, key: str) -> Cond | None:
        return next((c for c in self.conds if c.field.key == key), None)

    def values(self, key: str) -> tuple[str, ...]:
        c = self.cond(key)
        return c.values if c else ()

    def without(self, *keys: str) -> FilterState:
        return replace(self, conds=tuple(c for c in self.conds if c.field.key not in keys))


# ----------------------------------------------------------------------------- params

def _params(params: Any) -> dict[str, list[str]]:
    """Mapping | starlette QueryParams | dict[str, str|list] | query string  ->  {key: [values]} (strings only)."""
    out: dict[str, list[str]] = {}
    if params is None:
        return out
    if isinstance(params, str):
        from urllib.parse import parse_qsl
        items = parse_qsl(params, keep_blank_values=True, max_num_fields=200)
    elif hasattr(params, "multi_items"):
        items = list(params.multi_items())
    elif isinstance(params, list | tuple):
        items = list(params)  # [(key, value), ...] (parse_qsl)
    else:
        items = []
        for k, v in dict(params).items():
            if isinstance(v, list | tuple):
                items += [(k, x) for x in v]
            else:
                items.append((k, v))
    for k, v in items[:400]:
        if isinstance(k, str) and isinstance(v, str):
            out.setdefault(k[:80], []).append(v)
    return out


def _clip(v: str) -> str:
    return v.strip()[:MAX_LEN]


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def glob_to_like(v: str) -> str:
    """`*` any run, `?` one char; everything else literal (escaped). Runs of `*` collapse (no catastrophic patterns)."""
    out, prev_star = [], False
    for ch in v:
        if ch == "*":
            if not prev_star:
                out.append("%")
            prev_star = True
            continue
        prev_star = False
        out.append("_" if ch == "?" else _esc(ch))
    return "".join(out)


def has_glob(v: str) -> bool:
    return "*" in v or "?" in v


def today_iso() -> str:
    return dt.datetime.now(dt.UTC).date().isoformat()


def _valid_iso(v: str) -> bool:
    if not _ISO.match(v):
        return False
    try:
        dt.date.fromisoformat(v)
    except ValueError:
        return False
    return True


def _date_tok(v: str) -> str | None:
    v = v.strip().lower()
    if v in ("today", "yesterday", "tomorrow") or _REL.match(v):
        return v
    return v if _valid_iso(v) else None


def _resolve_date(tok: str, today: str) -> str:
    t = dt.date.fromisoformat(today)
    if tok == "today":
        return today
    if tok == "yesterday":
        return (t - dt.timedelta(days=1)).isoformat()
    if tok == "tomorrow":
        return (t + dt.timedelta(days=1)).isoformat()
    if _REL.match(tok):
        return (t + dt.timedelta(days=int(tok[:-1]))).isoformat()
    return tok


def _shift(tok: str, n: int) -> str:
    """tok + n days, staying a valid token (ISO stays ISO, relative stays relative)."""
    if _valid_iso(tok):
        return (dt.date.fromisoformat(tok) + dt.timedelta(days=n)).isoformat()
    base = {"today": 0, "yesterday": -1, "tomorrow": 1}.get(tok)
    if base is None:
        base = int(tok[:-1])
    return f"{base + n:+d}d"


# ----------------------------------------------------------------------------- value cleaning / cond building

def _clean_enum(f: Field, raw: str) -> str | None:
    v = _clip(raw)
    if not v:
        return None
    if has_glob(v):
        return v  # expanded against the options (or LIKE) when the SQL is built
    low = v.lower()
    if f.options:
        for val, label in f.options:  # accept the value or its label, any case, `_` or space
            if low in (val.lower(), label.lower(), label.lower().replace(" ", "_")):
                return val
    if f.strict:
        return None
    if f.coerce == "int":
        return str(int(v)) if _NUM.match(v) else None
    return v


def _clean_value(f: Field, raw: str, op: str) -> str | None:
    kind = f.vkind
    if kind == "enum":
        return _clean_enum(f, raw)
    if kind == "tags":
        v = _clip(raw).lower().strip(", ")
        return v or None
    if kind == "text":
        return _clip(raw) or None
    if kind == "number":
        v = _clip(raw)
        return v if _NUM.match(v) else None
    if kind == "date":
        if op in ("last", "next"):
            m = _DAYS.match(_clip(raw).lower())
            return str(min(int(m.group(1)), MAX_DAYS)) if m and int(m.group(1)) > 0 else None
        return _date_tok(raw)
    if kind == "bool":
        v = _clip(raw).lower()
        return "1" if v in _TRUE else "0" if v in _FALSE else None
    return None


def _split(f: Field, vals: list[str]) -> list[str]:
    if f.vkind in ("enum", "tags"):
        return [p for v in vals for p in v.split(",")]
    return vals


def build_cond(f: Field, op: str | None, vals: list[str], to: str | None = None, src: str | None = None) -> Cond | None:
    """Validate (field, op, values) into a Cond, or None when nothing usable is left. Used by URL and inline parsing."""
    explicit = op in f.op_list
    if not explicit:
        op = f.dflt
    if op in NO_VALUE_OPS:
        return Cond(f, op, (), src)
    kind = f.vkind
    clean: list[str] = []
    for raw in _split(f, vals):
        v = _clean_value(f, raw, op)
        if v is not None and v not in clean:
            clean.append(v)
        if len(clean) >= MAX_VALUES:
            break
    if not clean:
        return None
    if kind == "text" and not explicit and any(has_glob(v) for v in clean):
        op = "matches"
    if op == "between":
        end = _clean_value(f, to or "", "between") if to else None
        if end is None:
            op = "on" if kind == "date" else "eq"  # a half-open range is a single bound
            return Cond(f, op, (clean[0],), src)
        return Cond(f, op, (clean[0], end), src)
    if kind == "bool":
        return Cond(f, "is", (clean[0],), src)
    if kind in ("number", "date") and op != "between":
        clean = clean[:1]
    return Cond(f, op, tuple(clean), src)


# ----------------------------------------------------------------------------- inline syntax

_TOKEN = re.compile(r'-?[A-Za-z_][\w.]*:"[^"]*"?|-?[A-Za-z_][\w.]*:[^\s]*|"[^"]*"?|\S+')
_KEYTOK = re.compile(r'^(-?)([A-Za-z_][\w.]*):(.*)$', re.S)
_CMP = re.compile(r"^(>=|<=|>|<)?(.*)$", re.S)


def tokenize(q: str) -> list[str]:
    return _TOKEN.findall(q[:MAX_Q])


def _unquote(v: str) -> str:
    v = v.strip()
    if v.startswith('"'):
        v = v[1:]
        if v.endswith('"'):
            v = v[:-1]
    return v


def _inline(f: Field, neg: bool, raw: str, src: str) -> Cond | None:
    """One `key:value` token -> Cond (or None when the value is not valid for the field; the token is then free text)."""
    val = _unquote(raw)
    if not val:
        return None
    kind, low = f.vkind, val.lower()
    if low == "empty" and "empty" in f.op_list:
        return build_cond(f, "not_empty" if neg else "empty", [], src=src)
    if kind in ("enum", "tags"):
        return build_cond(f, "none" if neg else ("any"), [val], src=src)
    if kind == "text":
        return build_cond(f, "not_contains" if neg else None, [val], src=src)
    if kind == "bool":
        c = build_cond(f, "is", [val], src=src)
        if c and neg:
            c = replace(c, values=("0" if c.values[0] == "1" else "1",))
        return c
    if neg:
        return None
    m = _CMP.match(val)
    cmp_, rest = (m.group(1), m.group(2).strip()) if m else (None, val)
    if kind == "number":
        if ".." in rest and not cmp_:
            a, _, b = rest.partition("..")
            return build_cond(f, "between", [a], to=b, src=src)
        if not _NUM.match(rest):
            return None
        n = int(rest)
        op, n = {">=": ("gte", n), ">": ("gte", n + 1), "<=": ("lte", n), "<": ("lte", n - 1)}.get(cmp_ or "", ("eq", n))
        return build_cond(f, op, [str(n)], src=src)
    if kind == "date":
        if low == "overdue":
            return build_cond(f, "overdue", [], src=src)
        if ".." in rest and not cmp_:
            a, _, b = rest.partition("..")
            return build_cond(f, "between", [a], to=b, src=src)
        d = re.fullmatch(r"(\d{1,4})d", rest.lower())
        if d:
            n = int(d.group(1))
            if cmp_ in (None, "<", "<="):
                return build_cond(f, "next" if f.future else "last", [str(n)], src=src)
            return build_cond(f, "after" if f.future else "before", [f"{n if f.future else -n:+d}d"], src=src)
        tok = _date_tok(rest)
        if not tok:
            return None
        inc = f.incl  # inclusive boundary fields ("on or before" / "since"): `<D` is D-1, `>D` is D+1
        if cmp_ == "<":
            return build_cond(f, "before", [_shift(tok, -1) if inc else tok], src=src)
        if cmp_ == "<=":
            return build_cond(f, "before", [tok if inc else _shift(tok, 1)], src=src)
        if cmp_ == ">":
            return build_cond(f, "after", [_shift(tok, 1) if inc else tok], src=src)
        if cmp_ == ">=":
            return build_cond(f, "after", [tok if inc else _shift(tok, -1)], src=src)
        return build_cond(f, "on", [tok], src=src)
    return None


# ----------------------------------------------------------------------------- parse

def parse(params: Any, spec: Spec) -> FilterState:
    pm = _params(params)
    if spec.legacy:
        for k, v in spec.legacy(pm).items():
            pm[k] = v if isinstance(v, list) else [v]
    conds: dict[str, Cond] = {}
    for f in spec.fields:
        vals: list[str] = []
        op = to = None
        for k in (f.key, *f.aliases):
            vals += pm.get(k, [])
            op = op or (pm.get(k + ".op") or [None])[0]
            to = to or (pm.get(k + ".to") or [None])[0]
        if not vals and op not in NO_VALUE_OPS:
            continue
        vals = [v for v in vals if v.strip()][:MAX_VALUES * 4]
        c = build_cond(f, op, vals, to)
        if c:
            conds[f.key] = c
    q = (pm.get("q") or [""])[0][:MAX_Q].strip()
    words: list[str] = []
    raw_words: list[str] = []
    for tok in tokenize(q):
        m = _KEYTOK.match(tok)
        f = spec.get(m.group(2)) if m else None
        if m and f:
            if not _unquote(m.group(3)):
                continue  # `stage:` while the user is still typing
            c = _inline(f, bool(m.group(1)), m.group(3), tok)
            if c:
                prev = conds.get(f.key)
                if prev and prev.src and prev.op == c.op and c.op not in NO_VALUE_OPS:
                    c = replace(c, values=tuple(dict.fromkeys(prev.values + c.values))[:MAX_VALUES], src=prev.src + " " + tok)
                conds[f.key] = c  # an inline condition replaces the same field's URL param
                continue
        words.append(_unquote(tok) if tok.startswith('"') else tok)
        raw_words.append(tok)
    order = {f.key: i for i, f in enumerate(spec.fields)}
    ordered = tuple(sorted(conds.values(), key=lambda c: order[c.field.key]))
    return FilterState(ordered, " ".join(w for w in words if w).strip()[:MAX_Q], q, tuple(raw_words))


# ----------------------------------------------------------------------------- SQL

def _in(sql: str, vals: list, negate: bool = False) -> tuple[str, list]:
    marks = ",".join("?" * len(vals))
    return f"{sql} {'NOT ' if negate else ''}IN ({marks})", vals


def _enum_sql(f: Field, c: Cond) -> tuple[str, list]:
    exact: list[Any] = []
    likes: list[str] = []
    for v in c.values:
        if has_glob(v):
            if f.options:  # match against labels (company names) and use the ids
                rx = re.compile("^" + "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in v) + "$", re.I)
                hits = [int(val) if f.coerce == "int" and _NUM.match(val) else val
                        for val, label in f.options if rx.match(label) or rx.match(val)]
                exact += hits or [-1 if f.coerce == "int" else "\0no-match"]
            else:
                likes.append(glob_to_like(v))
        else:
            exact.append(int(v) if f.coerce == "int" and _NUM.match(v) else v)
    parts, params = [], []
    if exact:
        p, a = _in(f.sql, exact)
        parts.append(p)
        params += a
    for lk in likes:
        parts.append(f"{f.sql} LIKE ? ESCAPE '\\'")
        params.append(lk)
    return "(" + " OR ".join(parts) + ")", params


def _tag_expr(sql: str) -> str:
    return f"(',' || replace(replace(lower(COALESCE({sql},'')), ', ', ','), ' ,', ',') || ',')"


def _cond_sql(c: Cond, today: str) -> tuple[str, list]:
    f, op, vals = c.field, c.op, list(c.values)
    kind = f.vkind
    sql = f.sql
    if kind == "enum":
        if op == "empty":
            return f"({sql} IS NULL OR {sql}='')", []
        if op == "not_empty":
            return f"({sql} IS NOT NULL AND {sql}!='')", []
        w, p = _enum_sql(f, c)
        return (w, p) if op == "any" else (f"({sql} IS NULL OR NOT {w})", p)
    if kind == "tags":
        expr = _tag_expr(sql)
        if op == "empty":
            return f"COALESCE({sql},'')=''", []
        if op == "not_empty":
            return f"COALESCE({sql},'')!=''", []
        one = f"{expr} LIKE ? ESCAPE '\\'"
        pats = [f"%,{glob_to_like(v)},%" for v in vals]
        if op == "any":
            return "(" + " OR ".join([one] * len(pats)) + ")", pats
        if op == "all":
            return "(" + " AND ".join([one] * len(pats)) + ")", pats
        return "NOT (" + " OR ".join([one] * len(pats)) + ")", pats
    if kind == "text":
        if op == "empty":
            return f"({sql} IS NULL OR TRIM({sql})='')", []
        if op == "not_empty":
            return f"({sql} IS NOT NULL AND TRIM({sql})!='')", []
        like = f"{sql} LIKE ? ESCAPE '\\'"
        if op == "is":
            return "(" + " OR ".join([f"{sql} = ? COLLATE NOCASE"] * len(vals)) + ")", vals
        if op == "matches":
            return "(" + " OR ".join([like] * len(vals)) + ")", [glob_to_like(v) for v in vals]
        if op == "starts":
            return "(" + " OR ".join([like] * len(vals)) + ")", [(glob_to_like(v) if has_glob(v) else _esc(v)) + "%" for v in vals]
        pats = [(f"%{glob_to_like(v)}%" if has_glob(v) else f"%{_esc(v)}%") for v in vals]
        if op == "contains":
            return "(" + " OR ".join([like] * len(pats)) + ")", pats
        return "(" + " AND ".join([f"({sql} IS NULL OR {sql} NOT LIKE ? ESCAPE '\\')"] * len(pats)) + ")", pats  # not_contains
    if kind == "number":
        if op == "empty":
            return f"{sql} IS NULL", []
        if op == "not_empty":
            return f"{sql} IS NOT NULL", []
        nums = [int(v) for v in vals]
        if op == "between":
            lo, hi = sorted(nums[:2])
            return f"({sql} >= ? AND {sql} <= ?)", [lo, hi]
        return f"{sql} {({'eq': '=', 'gte': '>=', 'lte': '<='})[op]} ?", nums[:1]
    if kind == "date":
        x = sql if f.date_only else f"substr({sql},1,10)"
        if op == "empty":
            return f"({sql} IS NULL OR {sql}='')", []
        if op == "not_empty":
            return f"({sql} IS NOT NULL AND {sql}!='')", []
        if op == "overdue":
            return f"({x} < ? AND {x} != '')", [today]
        if op in ("last", "next"):
            n = int(vals[0])
            t = dt.date.fromisoformat(today)
            lo, hi = (t - dt.timedelta(days=n), t) if op == "last" else (t, t + dt.timedelta(days=n))
            return f"({x} >= ? AND {x} <= ?)", [lo.isoformat(), hi.isoformat()]
        r = [_resolve_date(v, today) for v in vals]
        if op == "between":
            lo, hi = sorted(r[:2])
            return f"({x} >= ? AND {x} <= ?)", [lo, hi]
        if op == "on":
            return f"{x} = ?", r[:1]
        if op == "before":
            return f"{x} {'<=' if f.incl else '<'} ?", r[:1]
        return f"{x} {'>=' if f.incl else '>'} ?", r[:1]
    # bool: the sql is a predicate
    return (f"({sql})" if vals[0] == "1" else f"NOT ({sql})"), []


def text_sql(text: str, exprs: tuple[str, ...]) -> tuple[str, list]:
    """Free text: every word must match at least one of the page's text expressions (LIKE, glob when it has * or ?)."""
    if not text or not exprs:
        return "", []
    parts, params = [], []
    for w in text.split()[:12]:
        w = w[:MAX_LEN]
        pat = f"%{glob_to_like(w)}%" if has_glob(w) else f"%{_esc(w)}%"
        parts.append("(" + " OR ".join(f"{e} LIKE ? ESCAPE '\\'" for e in exprs) + ")")
        params += [pat] * len(exprs)
    return " AND ".join(parts), params


def to_sql(state: FilterState, spec: Spec, exclude: tuple[str, ...] = (), today: str | None = None) -> tuple[str, list]:
    """(where, params). `where` is always a valid boolean expression (`1=1` when empty). Values are bound, never inlined."""
    today = today or today_iso()
    parts, params = [], []
    for c in state.conds:
        if c.field.key in exclude:
            continue
        own = spec.get(c.field.key)  # SQL always comes from the spec being queried (activity reuses one state for two tables)
        w, p = _cond_sql(replace(c, field=own) if own is not None and own is not c.field else c, today)
        parts.append(w)
        params += p
    tw, tp = text_sql(state.text, spec.text)
    if tw:
        parts.append(tw)
        params += tp
    return (" AND ".join(parts) or "1=1"), params


# ----------------------------------------------------------------------------- serialisation (saved views, links)

def serialize(state: FilterState, spec: Spec) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for c in state.conds:
        k = c.field.key
        if c.op not in NO_VALUE_OPS:
            pairs += [(k, v) for v in (c.values[:1] if c.op == "between" else c.values)]
        if c.op != c.field.dflt:
            pairs.append((k + ".op", c.op))
        if c.op == "between" and len(c.values) > 1:
            pairs.append((k + ".to", c.values[1]))
    if state.text:
        pairs.append(("q", state.text))
    return pairs


def canonical_query(state: FilterState, spec: Spec, extra: Mapping | None = None) -> str:
    """Query string rebuilt from the PARSED state (+ whitelisted persist params): the only thing a saved view stores."""
    pairs = serialize(state, spec)
    ex = _params(extra)
    for k in spec.persist:
        v = (ex.get(k) or [""])[0]
        if re.fullmatch(r"[a-z_]{1,24}", v):
            pairs.append((k, v))
    return urlencode(pairs)


# ----------------------------------------------------------------------------- display

def _plural(n: int) -> bool:
    return n != 1


def _op_phrase(c: Cond) -> str:
    kind, op, n = c.field.vkind, c.op, len(c.values)
    if kind == "enum":
        return {"any": "is" if n == 1 else "is any of", "none": "is not" if n == 1 else "is none of",
                "empty": "is empty", "not_empty": "has a value"}[op]
    if kind == "tags":
        return {"any": "has" if n == 1 else "has any of", "all": "has" if n == 1 else "has all of",
                "none": "doesn't have" if n == 1 else "has none of", "empty": "has no tags", "not_empty": "has tags"}[op]
    if kind == "text":
        return {"contains": "contains", "not_contains": "doesn't contain", "is": "is", "starts": "starts with",
                "matches": "matches", "empty": "is empty", "not_empty": "is not empty"}[op]
    if kind == "date":
        incl = c.field.incl
        return {"on": "on", "before": "on or before" if incl else "before", "after": "on or after" if incl else "after",
                "between": "between", "last": "in the last", "next": "in the next", "overdue": "is overdue",
                "empty": "is not set", "not_empty": "is set"}[op]
    if kind == "number":
        return {"eq": "is", "gte": "at least", "lte": "at most", "between": "between", "empty": "is empty",
                "not_empty": "has a value"}[op]
    return "is"


def _value_words(c: Cond) -> list[str]:
    f, kind = c.field, c.field.vkind
    if kind == "bool":
        return ["yes" if c.values and c.values[0] == "1" else "no"]
    if kind == "date":
        if c.op in ("last", "next"):
            return [f"{c.values[0]} days"]
        if c.op == "between":
            return [" and ".join(c.values)]
    if kind == "number" and c.op == "between":
        return [" and ".join(c.values)]
    if kind == "enum":
        return [f.label_of(v) for v in c.values]
    return list(c.values)


def _values_label(words: list[str], limit: int = 3) -> str:
    if len(words) <= limit:
        return ", ".join(words)
    return ", ".join(words[:limit]) + f" +{len(words) - limit}"


def describe(state: FilterState) -> str:
    """Short sentence for page subtitles: `stage is replied · fit at least 70`."""
    bits = []
    for c in state.conds:
        v = _values_label(_value_words(c))
        bits.append(f"{c.field.label.lower()} {_op_phrase(c)}" + (f" {v}" if v else ""))
    if state.text:
        bits.append(f"matching “{state.text[:40]}”")
    return " · ".join(bits)


def op_choices(f: Field) -> list[tuple[str, str]]:
    labels = dict(OP_WORDS[f.vkind])
    if f.vkind == "date" and f.incl:  # inclusive boundary fields say so
        labels.update(before="on or before", after="on or after")
    return [(o, labels.get(o, o)) for o in f.op_list]


def chips(state: FilterState, spec: Spec, base_url: str, params: Any = None) -> list[dict]:
    """One chip per active condition (+ free text). remove_href rebuilds the URL from the parsed remainder, so removing a chip
    also normalises inline tokens and legacy params into the explicit URL form."""
    other = [(k, v) for k, vs in _params(params).items() if k not in spec.filter_keys() for v in vs]
    out = []
    items: list[tuple[Cond | None, str]] = [(c, c.field.key) for c in state.conds]
    if state.text:
        items.append((None, "q"))
    for c, key in items:
        rest = replace(state, conds=tuple(x for x in state.conds if x is not c), text="" if c is None else state.text)
        href = base_url + _qs(other + serialize(rest, spec))
        if c is None:
            out.append({"key": "q", "label": "Search", "op_label": "matches", "values_label": f"“{state.text}”",
                        "remove_href": href, "inline": False, "src": "", "words": list(state.words)})
            continue
        out.append({"key": key, "label": c.field.label, "op_label": _op_phrase(c), "values_label": _values_label(_value_words(c)),
                    "remove_href": href, "inline": bool(c.src), "src": c.src or "", "title": describe(FilterState((c,)))})
    return out


def _qs(pairs: list[tuple[str, str]]) -> str:
    return "?" + urlencode(pairs) if pairs else ""


# ----------------------------------------------------------------------------- facets (option counts)

async def facets(repo, spec: Spec, state: FilterState, keys: list[str] | tuple[str, ...],
                 base: tuple[str, list] | None = None) -> dict[str, dict[str, int]]:
    """{key: {value: count}} for the options of `keys`, counted with every OTHER filter applied (a field never filters its own
    counts, so you can see what picking another value would give). Cached ~5 s via repo.cached (keyed by the bound SQL)."""
    bw, bp = base or ("1=1", [])

    async def one(key: str) -> tuple[str, dict[str, int]]:
        f = spec.get(key)
        if f is None:
            return key, {}
        where, params = to_sql(state, spec, exclude=(f.key,))
        sql = (f"SELECT {f.sql} AS v, COUNT(*) AS n FROM {spec.from_sql} WHERE {bw} AND {where} GROUP BY {f.sql}")
        allp = [*bp, *params]
        ck = "facet:" + spec.page + ":" + hashlib.sha1((sql + repr(allp)).encode()).hexdigest()[:20]

        async def run():
            return await repo.career(sql, allp)
        rows = await repo.cached(ck, run)
        counts: dict[str, int] = {}
        for r in rows:
            v = r["v"]
            if v is None or v == "":
                continue
            if f.vkind == "tags":
                for t in str(v).split(","):
                    t = t.strip().lower()
                    if t:
                        counts[t] = counts.get(t, 0) + r["n"]
            else:
                counts[str(v)] = counts.get(str(v), 0) + r["n"]
        return key, counts

    return dict(await asyncio.gather(*[one(k) for k in keys]))


# ----------------------------------------------------------------------------- page registry

PAGES: dict[str, Spec] = {}


def register_page(spec: Spec) -> Spec:
    """Register a page's spec by name (saved views and bulk look pages up here). W3/W4 call this for contacts / companies."""
    PAGES[spec.page] = spec
    return spec


# ----------------------------------------------------------------------------- page specs

def _jobs_legacy(pm: dict) -> dict:
    """Old job URLs: min_fit=70, deadline_before=2026-12-01 (inclusive)."""
    out: dict[str, list[str]] = {}
    mf = (pm.get("min_fit") or [""])[0]
    if mf.strip() and "fit" not in pm:
        out["fit"], out["fit.op"] = [mf], ["gte"]
    db = (pm.get("deadline_before") or [""])[0].strip()
    if db and "deadline" not in pm and _valid_iso(db):
        out["deadline"], out["deadline.op"] = [db], ["before"]
    return out


_jobs_legacy.keys = ("min_fit", "deadline_before")  # type: ignore[attr-defined]


def _build_specs():
    from . import queries as q

    job_fields = (
        Field("status", "Status", "j.status", "enum", norm_options(q.JOB_STATUSES), strict=True),
        Field("company", "Company", "j.company_id", "enum", coerce="int"),
        Field("fit", "Fit score", "j.fit_score", "number", aliases=("score",)),
        Field("remote", "Remote", "j.remote", "enum", norm_options(q.REMOTE), strict=True),
        Field("season", "Season", "j.season", "enum"),
        Field("source", "Source", "j.source", "enum"),
        Field("deadline", "Deadline", "j.deadline", "date", future=True, incl=True, aliases=("due",)),
        Field("posted", "Posted", "j.posted_at", "date"),
        Field("updated", "Updated", "j.updated_at", "date"),
        Field("title", "Title", "j.title", "text"),
        Field("location", "Location", "j.location", "text"),
        Field("company.target_status", "Company status", "co.target_status", "relation", inner="enum",
              options=norm_options(TARGET_STATUSES), strict=True),
        Field("company.priority", "Company priority", "co.priority", "relation", inner="number"),
    )
    jobs = Spec("jobs", "/jobs", job_fields, text=("j.title", "co.name"),
                from_sql="jobs j JOIN companies co ON co.id=j.company_id", id_sql="j.id", legacy=_jobs_legacy,
                persist=("view", "sort", "dir"))

    act_common = (
        Field("source", "Source", "'careerdb'", "enum", norm_options(["careerdb", "kanban"]), strict=True),
        Field("actor", "Actor", "actor", "enum"),
        Field("entity", "Entity", "entity", "enum"),
        Field("action", "Action", "action", "enum"),
        Field("since", "Date", "at", "date", incl=True, default_op="after", aliases=("date",)),
    )
    act = Spec("activity", "/activity", act_common, text=("detail", "actor"), from_sql="events", id_sql="id")
    kan_fields = (
        replace(act_common[0], sql="'kanban'"), replace(act_common[1], sql="t.assignee"),
        replace(act_common[2], sql="'task'"), replace(act_common[3], sql="e.kind"),
        replace(act_common[4], sql="date(e.created_at,'unixepoch')", date_only=True),
    )
    kan = Spec("activity-kanban", "/activity", kan_fields, text=("t.title",), from_sql="task_events e LEFT JOIN tasks t ON t.id=e.task_id")
    return jobs, act, kan


TARGET_STATUSES = ["researching", "targeting", "applying", "interviewing", "paused", "not_a_fit"]


def _contact_base(params: Mapping) -> tuple[str, list]:
    """Built-in view clause (?view=due ...) of the contacts page; W3 may replace this with their own views."""
    from . import queries as q
    view = (_params(params).get("view") or ["all"])[0]
    clause = q.CONTACT_VIEWS.get(view, q.CONTACT_VIEWS["all"])[1]
    if ":today" in clause:
        return clause.replace(":today", "?"), [today_iso()]
    return clause, []


def _contacts_spec() -> Spec:
    from . import queries as q

    def legacy(pm: dict) -> dict:
        out: dict[str, list[str]] = {}
        if (pm.get("has_email") or [""])[0] == "1":
            out["has_email"] = ["1"]
        df, dto = (pm.get("date_from") or [""])[0], (pm.get("date_to") or [""])[0]
        if (df or dto) and "next_action" not in pm:
            out["next_action"] = [df or "1970-01-01"]
            out["next_action.op"] = ["between"]
            out["next_action.to"] = [dto or "9999-12-31"]
        return out
    legacy.keys = ("date_from", "date_to")  # type: ignore[attr-defined]
    fields = (
        Field("stage", "Stage", "c.stage", "enum", norm_options(q.STAGES), strict=True),
        Field("warmth", "Warmth", "c.warmth", "enum", norm_options(q.WARMTH), strict=True),
        Field("type", "Type", "c.type", "enum", norm_options(q.CONTACT_TYPES), strict=True),
        Field("company", "Company", "c.company_id", "enum", coerce="int"),
        Field("company.target_status", "Company status", "co.target_status", "relation", inner="enum",
              options=norm_options(TARGET_STATUSES), strict=True),
        Field("company.tier", "Company tier", "co.tier", "relation", inner="enum"),
        Field("school", "School", "c.school", "text"),
        Field("title", "Title", "c.title", "text"),
        Field("tags", "Tags", "c.tags", "tags", aliases=("tag",)),
        Field("has_email", "Has email", "(c.email IS NOT NULL AND c.email!='')", "bool"),
        Field("next_action", "Next action", "c.next_action_date", "date", date_only=True, future=True, aliases=("due", "next")),
        Field("last_touch", "Last touch", "c.last_touch_at", "date", aliases=("touched",)),
        Field("keep_in_touch", "Keep in touch (days)", "c.keep_in_touch_days", "number"),
    )
    return Spec("contacts", "/contacts", fields, text=("c.name", "c.title", "co.name"),
                from_sql="contacts c LEFT JOIN companies co ON co.id=c.company_id", id_sql="c.id", legacy=legacy,
                persist=("view", "sort", "dir", "layout"), base_where=_contact_base)


def _companies_spec() -> Spec:
    fields = (
        Field("target_status", "Target status", "c.target_status", "enum", norm_options(TARGET_STATUSES), strict=True),
        Field("priority", "Priority", "c.priority", "enum", norm_options([("1", "High"), ("2", "Medium"), ("3", "Low")]),
              strict=True, coerce="int"),
        Field("tier", "Tier", "c.tier", "enum"),
        Field("industry", "Industry", "c.industry", "text"),
        Field("location", "Location", "c.location", "text"),
        Field("tags", "Tags", "c.tags", "tags", aliases=("tag",)),
        Field("ats_type", "ATS", "c.ats_type", "enum"),
        Field("name", "Name", "c.name", "text"),
        Field("domain", "Domain", "c.domain", "text"),
        Field("why", "Why interested", "c.why_interested", "text"),
    )
    return Spec("companies", "/companies", fields, text=("c.name", "c.domain"), from_sql="companies c", id_sql="c.id",
                persist=("view", "sort", "dir", "layout"))


JOB_SPEC, ACTIVITY_SPEC, ACTIVITY_KANBAN_SPEC = _build_specs()
CONTACT_SPEC = _contacts_spec()
COMPANY_SPEC = _companies_spec()
for _s_ in (JOB_SPEC, ACTIVITY_SPEC, CONTACT_SPEC, COMPANY_SPEC):
    register_page(_s_)
JOB_FIELDS, ACTIVITY_FIELDS = JOB_SPEC.fields, ACTIVITY_SPEC.fields
CONTACT_FIELDS, COMPANY_FIELDS = CONTACT_SPEC.fields, COMPANY_SPEC.fields
