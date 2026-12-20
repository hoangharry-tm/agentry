"""Pure-Python view helpers for the component library (inline SVG + small view-model builders).

No I/O, no DB. Everything returns either `markupsafe.Markup` (SVG, already escaped) or plain data that
templates render. Registered on the Jinja env by `register(env)`.

Why SVG attributes and utility classes: the CSP forbids inline `style=`, so a data-driven width has to be an
SVG attribute (sparklines) or one of the fixed `w-0 .. w-100` (5% steps) classes defined in components.css.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterable, Sequence
from typing import Any

from markupsafe import Markup, escape

from . import queries as q

Number = int | float | None

# ----------------------------------------------------------------------------------------------- utilities


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _fmt(v: float | None, unit: str = "") -> str:
    if v is None:
        return "n/a"
    s = f"{v:.1f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))
    return f"{s}{unit}"


def _r(v: float) -> str:
    """Coordinate with at most 2 decimals, no trailing zeros (keeps the SVG small and diffable)."""
    return f"{v:.2f}".rstrip("0").rstrip(".")


def width_class(pct: Number) -> str:
    """Nearest 5% bucket as a utility class: 0 -> w-0, 37 -> w-35, 38 -> w-40, 120 -> w-100."""
    v = _num(pct)
    if v is None:
        return "w-0"
    return f"w-{max(0, min(100, int(round(v / 5.0)) * 5))}"


def pct_of(value: Number, total: Number) -> float:
    v, t = _num(value), _num(total)
    if v is None or not t:
        return 0.0
    return max(0.0, min(100.0, 100.0 * v / t))


# ----------------------------------------------------------------------------------------------- sparkline


def sparkline(
    series: Sequence[Number],
    label: str = "",
    *,
    kind: str = "line",
    width: int = 96,
    height: int = 28,
    unit: str = "",
    baseline: bool = True,
) -> Markup:
    """Server-side sparkline: `kind="line"` (polyline + emphasised endpoint) or `"bars"`.

    `series` is oldest first; the last value is the current period and is emphasised (amber via
    `.spark-cur`; Ink reserves amber for the "this period" mark). `None` entries are gaps (no data) and are
    spoken as "n/a". Accessible name = `label` + every value, also exposed as `<title>`.
    Colours come from CSS classes (`.spark-line`, `.spark-bar`, `.spark-cur`, `.spark-base`), never attributes.
    """
    vals = [_num(v) for v in (series or [])]
    n = len(vals)
    real = [v for v in vals if v is not None]
    spoken = ", ".join(_fmt(v, unit) for v in vals)
    name = f"{label}: " if label else ""
    aria = f"{name}last {n} weeks, oldest to newest: {spoken}" if n else f"{name}no data"
    open_tag = (
        f'<svg class="spark spark-{escape(kind)}" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'role="img" aria-label="{escape(aria)}" focusable="false"><title>{escape(aria)}</title>'
    )
    if not n or not real:
        return Markup(open_tag + f'<line class="spark-base" x1="0" y1="{height - 1}" x2="{width}" y2="{height - 1}"/></svg>')

    pad_x, pad_top, pad_bot = 3.0, 4.0, 3.0
    inner_h = height - pad_top - pad_bot
    parts: list[str] = [open_tag]
    if kind == "bars":
        mx = max([*real, 0.0]) or 1.0
        slot = (width - 2 * 1.0) / n
        bw = max(2.0, slot * 0.62)
        base_y = height - pad_bot
        if baseline:
            parts.append(f'<line class="spark-base" x1="0" y1="{_r(base_y + 0.5)}" x2="{width}" y2="{_r(base_y + 0.5)}"/>')
        for i, v in enumerate(vals):
            x = 1.0 + i * slot + (slot - bw) / 2
            h = 0.0 if v is None else max(1.0, inner_h * v / mx) if v > 0 else 1.0
            cls = "spark-bar spark-cur" if i == n - 1 else "spark-bar"
            if v is None:
                continue
            parts.append(f'<rect class="{cls}" x="{_r(x)}" y="{_r(base_y - h)}" width="{_r(bw)}" height="{_r(h)}" rx="1"/>')
        parts.append("</svg>")
        return Markup("".join(parts))

    lo, hi = min(real), max(real)
    span = (hi - lo) or 1.0
    step = (width - 2 * pad_x) / max(n - 1, 1)

    def pt(i: int, v: float) -> tuple[float, float]:
        y = pad_top + inner_h * (1 - ((v - lo) / span if hi != lo else 0.5))
        return pad_x + i * step, y

    if baseline:
        parts.append(f'<line class="spark-base" x1="0" y1="{_r(height - pad_bot + 0.5)}" x2="{width}" y2="{_r(height - pad_bot + 0.5)}"/>')
    # contiguous runs (a gap breaks the line)
    run: list[tuple[float, float]] = []
    runs: list[list[tuple[float, float]]] = []
    for i, v in enumerate(vals):
        if v is None:
            if run:
                runs.append(run)
                run = []
        else:
            run.append(pt(i, v))
    if run:
        runs.append(run)
    for r in runs:
        if len(r) > 1:
            parts.append(f'<polyline class="spark-line" points="{" ".join(f"{_r(x)},{_r(y)}" for x, y in r)}"/>')
    last_i = max(i for i, v in enumerate(vals) if v is not None)
    cx, cy = pt(last_i, vals[last_i])  # type: ignore[arg-type]
    parts.append(f'<circle class="spark-dot spark-cur" cx="{_r(cx)}" cy="{_r(cy)}" r="2.5"/>')
    parts.append("</svg>")
    return Markup("".join(parts))


# ----------------------------------------------------------------------------------------------- delta chip

_GLYPH = {"up": "▲", "down": "▼", "flat": "▬"}
_WORD = {"up": "up", "down": "down", "flat": "unchanged"}


def delta_view(d: dict | None, *, good: str | None = "up", period: str = "vs last wk") -> dict[str, Any]:
    """View model for the delta chip from an `intel.delta()` dict.

    `good` says which direction is good: "up" (default), "down" (e.g. failed runs), or None (neutral, e.g.
    volume with no value judgement). tone is positive / negative / neutral; flat is always neutral.
    Returns {empty, direction, glyph, text, tone, period, aria}.
    """
    if not d or d.get("direction") not in _GLYPH or (d.get("delta") is None and d.get("current") is None):
        return {"empty": True, "direction": "flat", "glyph": "", "text": "no prior data", "tone": "neutral", "period": period, "aria": "no comparison available"}
    direction = d["direction"]
    unit = d.get("unit") or ""
    delta = _num(d.get("delta"))
    pct = _num(d.get("pct"))
    if delta is None:
        body = "n/a"
    elif direction == "flat" or delta == 0:
        body = "0" + unit
    else:
        body = f"{'+' if delta > 0 else '−'}{_fmt(abs(delta), unit)}"
    if pct is not None and direction != "flat" and unit != "%":
        body += f" ({'+' if pct > 0 else '−'}{abs(round(pct))}%)"
    tone = "neutral"
    if direction != "flat" and good in ("up", "down"):
        tone = "positive" if direction == good else "negative"
    aria = f"{_WORD[direction]} {body.replace('−', 'minus ').replace('+', 'plus ')} {period}".replace("  ", " ")
    return {"empty": False, "direction": direction, "glyph": _GLYPH[direction], "text": body, "tone": tone, "period": period, "aria": aria}


# ----------------------------------------------------------------------------------------------- badges


# Lifecycle = intensity of one neutral ramp (progress), never a hue. Signals = meaning.
_LIFE: dict[str, str] = {}
for _v in ("new", "apply", "shortlisted", "contacted", "replied", "approved", "applied", "call_done", "draft", "cold", "todo", "queued", "target"):
    _LIFE[_v] = "life-1"
for _v in ("package_ready", "interviewing", "call_booked", "referral_asked", "warm"):
    _LIFE[_v] = "life-2"
for _v in ("hot", "referred"):
    _LIFE[_v] = "life-3"
_SIGNAL: dict[str, str] = {
    "offer": "positive", "done": "positive", "ok": "positive", "success": "positive",
    "rejected": "negative", "failed": "negative", "blocked": "negative", "error": "negative", "overdue": "negative",
    "awaiting_approval": "warning", "ready_to_submit": "warning", "needs_manual": "warning", "stale": "warning", "due": "warning",
    "running": "agent", "agent": "agent",
    "info": "info",
}
_NEUTRAL = {"closed", "skipped", "dormant", "discarded", "archived", "paused"}


def badge_tone(value: Any) -> str:
    """Map a status/stage/warmth value to a badge family: life-1|life-2|life-3|positive|negative|warning|info|agent|muted|none."""
    v = str(value or "").strip().lower()
    if not v:
        return "none"
    if v in _SIGNAL:
        return _SIGNAL[v]
    if v in _LIFE:
        return _LIFE[v]
    if v in _NEUTRAL:
        return "muted"
    return "none"


def fit_tier(score: Number) -> str:
    v = _num(score)
    if v is None:
        return "none"
    return "high" if v >= 70 else "mid" if v >= 50 else "low"


# ----------------------------------------------------------------------------------------------- funnel


def funnel_rows(stages: Iterable[dict], *, basis: str = "reached", bottleneck: dict | None = None) -> list[dict]:
    """View model for the funnel component from `intel.funnel()["stages"]`.

    Bar width = `basis` (default reached) relative to the first stage; the count shown inside is `current`.
    Each row carries the conversion from the previous stage and whether that edge is the bottleneck.
    """
    st = list(stages or [])
    top = max([_num(s.get(basis)) or 0 for s in st] + [0]) or 1
    rows = []
    for i, s in enumerate(st):
        reached = _num(s.get(basis)) or 0
        conv = s.get("conversion_pct")
        bn = bool(bottleneck and i > 0 and bottleneck.get("to") == s.get("stage") and bottleneck.get("from") == st[i - 1].get("stage"))
        rows.append({
            "stage": s.get("stage"), "current": s.get("current", 0), "reached": s.get("reached", 0),
            "width": width_class(max(100 * reached / top, 5 if reached > 0 else 0)), "conversion_pct": conv,
            "bottleneck": bn, "arrivals": s.get("arrivals"),
            "first": i == 0,
        })
    return rows


# ----------------------------------------------------------------------------------------------- timeline


def _day_label(d: dt.datetime, today: dt.date) -> str:
    day = d.date()
    if day == today:
        return "Today"
    if day == today - dt.timedelta(days=1):
        return "Yesterday"
    if (today - day).days < 7 and day < today:
        return d.strftime("%A")
    return d.strftime("%b %-d") if day.year == today.year else d.strftime("%b %-d, %Y")


def group_days(items: Iterable[dict], key: str = "at", *, today: dt.date | None = None) -> list[dict]:
    """Group dicts by calendar day (UTC) of `item[key]`, preserving input order. Items with an unparseable
    timestamp land in a trailing "Undated" group. Returns [{label, iso, entries:[...]}]."""
    today = today or q.utcnow().date()
    groups: list[dict] = []
    index: dict[str, dict] = {}
    undated: list[dict] = []
    for it in items or []:
        d = q.parse_ts(it.get(key))
        if d is None:
            undated.append(it)
            continue
        iso = d.date().isoformat()
        g = index.get(iso)
        if g is None:
            g = {"label": _day_label(d, today), "iso": iso, "entries": []}
            index[iso] = g
            groups.append(g)
        g["entries"].append(it)
    if undated:
        groups.append({"label": "Undated", "iso": "", "entries": undated})
    return groups


def clock(v: Any) -> str:
    """HH:MM (UTC) for a timestamp, "" for date-only values or unparseable input."""
    s = str(v or "")
    if len(s) <= 10:
        return ""
    d = q.parse_ts(v)
    return d.strftime("%H:%M") if d else ""


# ----------------------------------------------------------------------------------------------- misc


def initials(name: Any) -> str:
    parts = [p for p in str(name or "").replace("-", " ").replace("_", " ").split() if p]
    if not parts:
        return "?"
    return (parts[0][0] + (parts[1][0] if len(parts) > 1 else "")).upper()


def seconds_since(v: Any) -> int | None:
    d = q.parse_ts(v)
    return None if d is None else int((q.utcnow() - d).total_seconds())


# ----------------------------------------------------------------------------------------------- ego graph (SVG)

_LABEL_CH = 6.4  # average glyph advance at --fs-micro, for fitting labels
_CLS_SAFE = "abcdefghijklmnopqrstuvwxyz0123456789_-"


def _cls(v: Any) -> str:
    """Token safe for a class name (graph data comes from the DB: never trust it in an attribute)."""
    return "".join(c for c in str(v or "").lower().replace(" ", "_") if c in _CLS_SAFE)


def strength_bucket(strength: Any) -> int:
    """1 weak / 2 normal / 3 strong. graph.css maps it (with the edge kind's --viz-w-*) to a stroke width."""
    v = _num(strength) or 0.0
    return 1 if v < 0.4 else 3 if v >= 0.75 else 2


def _short(text: Any, n: int = 20) -> str:
    t = str(text or "")
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _ring_positions(count: int, radius: float, cx: float, cy: float, start: float, *, squash: float) -> list[tuple[float, float]]:
    pts = []
    for i in range(count):
        a = start + 2 * math.pi * i / max(count, 1)
        pts.append((cx + radius * math.cos(a), cy + radius * squash * math.sin(a)))
    return pts


def ego_layout(graph: dict, width: int, height: int) -> dict[str, tuple[float, float]]:
    """Deterministic radial layout: focus centre, hop-1 ring (sorted by type then label), hop-2 ring ordered by the
    mean angle of its hop-1 neighbours (fewer crossings) and spread evenly. Same input, same output."""
    cx, cy = width / 2, height / 2
    nodes = graph.get("nodes", [])
    focus = graph.get("focus")
    pos: dict[str, tuple[float, float]] = {focus: (cx, cy)}
    ring1 = sorted((n for n in nodes if n.get("hop") == 1), key=lambda n: (n["type"], str(n["label"]).lower(), n["id"]))
    ring2 = [n for n in nodes if n.get("hop") == 2]
    has2 = bool(ring2)
    # one ring uses ~70% of the half-extent, two rings 45% / 85%
    rx = width / 2 - (104 if has2 else 70)
    ry = height / 2 - 34
    r1 = (0.46 if has2 else 0.78) * min(rx, ry * width / height)
    squash = ry / rx if rx else 1.0
    for n, p in zip(ring1, _ring_positions(len(ring1), r1, cx, cy, -math.pi / 2, squash=squash), strict=True):
        pos[n["id"]] = p
    if has2:
        ang1 = {nid: math.atan2((y - cy) / squash, x - cx) for nid, (x, y) in pos.items() if nid != focus}
        nbrs: dict[str, list[float]] = {}
        for e in graph.get("edges", []):
            for a, b in ((e["source"], e["target"]), (e["target"], e["source"])):
                if a in ang1 and b not in ang1 and b != focus:
                    nbrs.setdefault(b, []).append(ang1[a])

        def bary(n: dict) -> float:
            v = nbrs.get(n["id"])
            if not v:
                return 10.0  # orphans of the ring go last
            return math.atan2(sum(math.sin(x) for x in v), sum(math.cos(x) for x in v))

        ring2.sort(key=lambda n: (bary(n), n["type"], str(n["label"]).lower(), n["id"]))
        r2 = min(rx, ry * width / height)
        # alternate two radii so adjacent labels don't collide when the outer ring is dense
        for i, (n, p) in enumerate(zip(ring2, _ring_positions(len(ring2), r2, cx, cy, -math.pi / 2 + 0.17, squash=squash),
                                       strict=True)):
            k = 0.9 if len(ring2) > 14 and i % 2 else 1.0
            pos[n["id"]] = (cx + (p[0] - cx) * k, cy + (p[1] - cy) * k)
    return pos


def _node_shape(n: dict, x: float, y: float, r: float) -> str:
    t = n["type"]
    if t == "company":
        return f'<rect class="g-shape" x="{_r(x - r)}" y="{_r(y - r)}" width="{_r(2 * r)}" height="{_r(2 * r)}" rx="{_r(r * 0.28)}"/>'
    if t == "job":
        pts = f"{_r(x)},{_r(y - r * 1.2)} {_r(x + r * 1.2)},{_r(y)} {_r(x)},{_r(y + r * 1.2)} {_r(x - r * 1.2)},{_r(y)}"
        return f'<polygon class="g-shape" points="{pts}"/>'
    return f'<circle class="g-shape" cx="{_r(x)}" cy="{_r(y)}" r="{_r(r)}"/>'


def ego_svg(graph: dict | None, width: int = 640, height: int = 480) -> Markup:
    """Server-rendered ego graph: SVG (role=img) plus a visually-hidden list with the same data and real links.

    Shapes by type (contact circle, company rounded square, job diamond, "me" ring). Tone classes for stage and
    warmth; `.g-inferred` dashes inferred edges; stroke width carries edge strength. Everything is escaped, and
    there are no style attributes (CSP): styling lives in graph.css. SVG anchors are tabindex=-1 because a
    role=img subtree is presentational; the list is the keyboard / screen-reader path.
    """
    graph = graph or {"focus": None, "nodes": [], "edges": []}
    nodes, edges = graph.get("nodes", []), graph.get("edges", [])
    width, height = max(240, int(width)), max(200, int(height))
    byid = {n["id"]: n for n in nodes}
    focus_n = byid.get(graph.get("focus"))
    name = f"Connection graph around {focus_n['label']}" if focus_n else "Connection graph"
    aria = f"{name}: {len(nodes)} nodes, {len(edges)} connections" + (", truncated" if graph.get("truncated") else "")
    if not nodes:
        return Markup(f'<div class="graph-ego-wrap"><svg class="graph-ego" viewBox="0 0 {width} {height}" role="img" '
                      f'aria-label="{escape(aria)}" focusable="false"><title>{escape(aria)}</title></svg></div>')
    pos = ego_layout(graph, width, height)
    parts = [f'<div class="graph-ego-wrap"><svg class="graph-ego" viewBox="0 0 {width} {height}" width="{width}" '
             f'height="{height}" role="img" aria-label="{escape(aria)}" focusable="false"><title>{escape(aria)}</title>']
    for e in edges:
        if e["source"] not in pos or e["target"] not in pos:
            continue
        (x1, y1), (x2, y2) = pos[e["source"]], pos[e["target"]]
        cls = f'g-edge g-kind-{_cls(e["kind"])}' + (" g-inferred" if e.get("inferred") else "") \
            + f' g-str-{strength_bucket(e.get("strength"))}'
        parts.append(f'<line class="{cls}" x1="{_r(x1)}" y1="{_r(y1)}" x2="{_r(x2)}" y2="{_r(y2)}">'
                     f'<title>{escape(e.get("label") or e["kind"])}'
                     f'{" (inferred)" if e.get("inferred") else ""}</title></line>')
    for n in nodes:
        if n["id"] not in pos:
            continue
        x, y = pos[n["id"]]
        hop = n.get("hop", 0)
        is_focus = n["id"] == graph.get("focus")
        r = 15.0 if is_focus else 10.0 if hop == 1 else 7.0
        cls = [f"g-node g-{_cls(n['type'])} g-hop{int(hop)}"]
        if is_focus:
            cls.append("g-focus")
        if n.get("stage"):
            cls.append(f"g-stage-{_cls(n['stage'])}")
        if n.get("warmth"):
            cls.append(f"g-warm-{_cls(n['warmth'])}")
        if n.get("due"):
            cls.append("g-due")
        desc = f"{n['type']}: {n['label']}" + (f", {n['sub']}" if n.get("sub") else "") \
            + (f", stage {_label(n['stage'])}" if n.get("stage") else "") + (f", {n['warmth']}" if n.get("warmth") else "")
        right = x >= width / 2
        tx, anchor = (x + r + 4, "start") if right else (x - r - 4, "end")
        if is_focus:
            tx, anchor, ty = x, "middle", y + r + 16
            room = 2 * min(x, width - x) - 8
        else:
            ty = y + 4
            room = (width - tx if right else tx) - 4
        # labels are truncated to the room left inside the viewBox (never clipped); ~6.4 user units per char at the label size
        fit = max(5, min(20 if hop <= 1 else 15, int(room / _LABEL_CH)))
        label = (f'<text class="g-label" x="{_r(tx)}" y="{_r(ty)}" text-anchor="{anchor}">{escape(_short(n["label"], fit))}</text>'
                 if hop <= 1 or len(nodes) <= 24 else "")
        parts.append(
            f'<a class="{" ".join(cls)}" href="{escape(n["href"])}" tabindex="-1" aria-label="{escape(desc)}">'
            f'<title>{escape(desc)}</title>{_node_shape(n, x, y, r)}'
            f'<circle class="g-hit" cx="{_r(x)}" cy="{_r(y)}" r="{_r(max(r, 22))}"/>{label}</a>')
    parts.append("</svg>")
    parts.append(f'<ul class="g-list" aria-label="{escape(name)}: connections">')
    for n in sorted(nodes, key=lambda n: (n.get("hop", 0), n["type"], str(n["label"]).lower())):
        rel = [e for e in edges if n["id"] in (e["source"], e["target"])]
        via = "; ".join(
            f'{e.get("label") or e["kind"]} {byid[e["target" if e["source"] == n["id"] else "source"]]["label"]}'
            for e in rel if e["source"] in byid and e["target"] in byid)
        hop = n.get("hop", 0)
        where = "focus" if n["id"] == graph.get("focus") else f"{hop} hop{'s' if hop != 1 else ''} away"
        parts.append(f'<li><a href="{escape(n["href"])}">{escape(n["label"])}</a> ({escape(n["type"])}'
                     f'{", " + escape(_label(n["stage"])) if n.get("stage") else ""}; {where}'
                     f'{"; " + escape(via) if via else ""})</li>')
    parts.append("</ul></div>")
    return Markup("".join(parts))


def _label(v: Any) -> str:
    return str(v).replace("_", " ") if v not in (None, "") else ""


def register(env) -> None:
    """Install filters/globals on a Jinja environment (called from create_app)."""
    env.globals.update(
        sparkline=sparkline, delta_view=delta_view, badge_tone=badge_tone, fit_tier=fit_tier, width_class=width_class,
        pct_of=pct_of, ego_svg=ego_svg, funnel_rows=funnel_rows, group_days=group_days, seconds_since=seconds_since,
    )
    env.filters.update(clock=clock, initials=initials, wclass=width_class)
