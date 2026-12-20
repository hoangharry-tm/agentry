"""Dev-only design reference (/_design): renders every design token and the component tiers from the real CSS.

Registered only when CAREEROPS_DEV=1 (see app.create_app); the route does not exist otherwise, so it 404s in production.
Token names and declared values are parsed from static/css/tokens/*.css, swatches are painted by classes in static/css/design.css
(CSP: no inline styles), so the page cannot drift from the stylesheet.
"""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Request

from .pages import render

router = APIRouter()

TOKENS = Path(__file__).resolve().parent.parent / "static" / "css" / "tokens"
DECL = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;]+);")


def declared() -> dict[str, str]:
    """name -> declared value from semantic/scale/density (primitives are private and not listed)."""
    out: dict[str, str] = {}
    for f in ("semantic.css", "scale.css", "density.css"):
        css = re.sub(r"/\*.*?\*/", "", (TOKENS / f).read_text(), flags=re.S)
        for name, val in DECL.findall(css):
            out.setdefault(name, " ".join(val.split()))
    return out


def _pick(tokens: dict[str, str], prefix: str, names: list[str] | None = None) -> list[tuple[str, str]]:
    return [(n, v) for n, v in tokens.items() if (n in names if names is not None else n.startswith(prefix))]


def reference() -> dict:
    t = declared()
    sig = ["positive", "negative", "warning", "info", "agent", "neutral"]
    return {
        "surfaces": _pick(t, "", [f"--surface-{i}" for i in range(4)]),
        "texts": _pick(t, "", ["--text-primary", "--text-secondary", "--text-tertiary", "--text-disabled"]),
        "borders": _pick(t, "", ["--border-subtle", "--border-default", "--border-strong"]),
        "accents": _pick(t, "", ["--accent", "--accent-text", "--accent-wash"]),
        "states": _pick(t, "", ["--state-hover", "--state-active", "--state-selected"]),
        "signals": [(s, [(f"--{s}-{k}", t.get(f"--{s}-{k}", "")) for k in ("bg", "fg", "border")]) for s in sig],
        "lives": [(f"life-{i}", [(f"--life-{i}-{k}", t.get(f"--life-{i}-{k}", "")) for k in ("bg", "fg", "border")]) for i in (1, 2, 3)],
        "viz": [(f"--viz-{i}", t.get(f"--viz-{i}", ""), d, w) for i, d, w in
                [(1, "long", "bold"), (2, "short", "mid"), (3, "solid", "mid"), (4, "dot", "thin"), (5, "solid", "bold"), (6, "long", "thin")]],
        "dashes": _pick(t, "--viz-dash-"), "widths": _pick(t, "--viz-w-"),
        "types": [(n, t[n], role) for n, role in [("--fs-micro", "eyebrow, badge, axis tick"), ("--fs-meta", "meta, captions, th"),
                  ("--fs-ui", "table cells, buttons, nav"), ("--fs-body", "prose only"), ("--fs-title", "h2, card title"),
                  ("--fs-h1", "page title, KPI"), ("--fs-hero", "one hero number")]],
        "spaces": [(f"--space-{i}", t[f"--space-{i}"]) for i in range(9)],
        "gaps": [(n, t.get(n, "")) for n in ("--gap-related", "--gap-item", "--gap-group", "--gap-section", "--gap-page")],
        "pads": [(n, t.get(n, "")) for n in ("--pad-control-x", "--pad-cell-x", "--pad-card", "--pad-panel", "--pad-region", "--gutter-page")],
        "radii": _pick(t, "", ["--radius-sm", "--radius-md", "--radius-lg", "--radius-pill"]),
        "shadows": _pick(t, "", ["--shadow-1", "--shadow-2", "--shadow-sheet"]),
        "zs": _pick(t, "--z-"), "motion": _pick(t, "", ["--dur-1", "--dur-2", "--dur-3", "--ease-out"]),
        "opacities": _pick(t, "--op-"), "bps": _pick(t, "--bp-"),
    }


@router.get("/_design")
async def design(request: Request):
    return await render(request, "design.html", "", ref=reference())
