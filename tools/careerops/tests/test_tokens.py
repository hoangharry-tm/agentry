"""Design-token lint (wave 7). Scans static/css/*.css (NOT static/css/tokens/) and fails on values that should be tokens.

Categories (what is flagged):
  color      raw #hex / rgb() / hsl() / oklch() / oklab() / lab() literals in any declaration
  zindex     z-index with a number (use --z-*)
  space      px/rem lengths in margin*, padding*, gap, row-gap, column-gap, inset* (use --space-*, --gap-*, --pad-*, --nudge)
  fontsize   px/rem lengths in font-size (use --fs-*)
  radius     px/rem lengths in border-radius (use --radius-*)
  tracking   letter-spacing lengths (use --ls-*)
  duration   raw times in transition/animation (use --dur-*)
  opacity    opacity other than 0 / 1 (use --op-*)
  fallback   var(--x, fallback): tokens are always defined, fallbacks drift (only JS-set names are exempt)
  undefined  var(--x) where --x is defined nowhere (catches the --dur-fast class of bug), except JS-set names
  primitive  var(--n-*/--a-*/--pos-*...) outside tokens/semantic.css (primitives are private)

Ratchet: tests/token_allowlist.txt holds the known debt, one `file|category|detail` line per occurrence (detail is the
property plus the offending literal, e.g. `padding: 6px`). A violation not in the allowlist FAILS. An allowlist line that no
longer matches anything is reported (`TOKENS_STRICT=1` makes that a failure: use it when a wave lands, then delete the line).
The allowlist may only shrink. Regenerate the baseline only with `python tests/test_tokens.py --baseline` (coordinator).

Baseline after wave A (88 lines): color 1, zindex 4, space 31, fontsize 17, radius 5, tracking 6, duration 7, opacity 17; fallback/undefined/primitive 0 (never allowlisted).
"""
from __future__ import annotations

import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "src" / "careerops"
CSS = ROOT / "static" / "css"
ALLOW = Path(__file__).resolve().parent / "token_allowlist.txt"
JS_SET = {"--gk"}  # custom properties set at runtime from JS (CSSOM write, CSP-safe)

LEN = re.compile(r"(?<![\w.-])-?\d*\.?\d+(?:px|rem)\b")
SPACE_PROPS = re.compile(r"^(margin|padding)(-[a-z-]+)?$|^(gap|row-gap|column-gap)$|^inset(-[a-z-]+)?$")
COLOR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch|oklab|lab|lch)\(")
DECL = re.compile(r"([a-zA-Z-]+)\s*:\s*([^;{}]+)")


def _strip(css: str) -> str:
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return re.sub(r"@font-face\s*\{[^}]*\}", "", css)


def _strip_vars(value: str) -> str:
    """Remove var(...) groups (balanced) so lengths inside token references are not seen."""
    out, i = [], 0
    while True:
        j = value.find("var(", i)
        if j < 0:
            out.append(value[i:])
            return "".join(out)
        out.append(value[i:j])
        depth, k = 1, j + 4
        while depth and k < len(value):
            depth += {"(": 1, ")": -1}.get(value[k], 0)
            k += 1
        i = k


def _var_refs(text: str):
    """Yield (name, has_fallback) for every var(--x[, fallback])."""
    for m in re.finditer(r"var\(\s*(--[\w-]+)\s*(,)?", text):
        yield m.group(1), bool(m.group(2))


def css_files() -> list[Path]:
    return sorted(CSS.glob("*.css"))


def token_files() -> list[Path]:
    return sorted((CSS / "tokens").glob("*.css"))


def defined_names() -> set[str]:
    names: set[str] = set()
    for f in css_files() + token_files():
        names |= set(re.findall(r"(--[\w-]+)\s*:", _strip(f.read_text())))
    return names


def scan() -> list[tuple[str, str, str]]:
    """Return (file, category, detail) for every violation in static/css/*.css and primitive leaks in tokens/."""
    out: list[tuple[str, str, str]] = []
    defined = defined_names()
    prim = re.compile(r"^--(?:n|a|pos|neg|warn|info|agent)-\d")
    for f in css_files():
        name = f.name
        css = _strip(f.read_text())
        for prop, value in DECL.findall(css):
            prop = prop.lower()
            v = value.strip()
            plain = _strip_vars(v)
            if prop.startswith("--"):
                continue
            if COLOR.search(plain):
                out.append((name, "color", f"{prop}: {COLOR.search(plain).group(0)}"))
            if prop == "z-index" and re.search(r"-?\d", plain):
                out.append((name, "zindex", f"z-index: {plain.strip()}"))
            if SPACE_PROPS.match(prop):
                out += [(name, "space", f"{prop}: {x}") for x in LEN.findall(plain)]
            if prop == "font-size":
                out += [(name, "fontsize", f"font-size: {x}") for x in LEN.findall(plain)]
            if prop == "border-radius" or re.match(r"^border-[a-z]+-[a-z]+-radius$", prop):
                out += [(name, "radius", f"{prop}: {x}") for x in LEN.findall(plain)]
            if prop == "letter-spacing":
                out += [(name, "tracking", f"letter-spacing: {x}") for x in re.findall(r"-?\d*\.?\d+(?:px|rem|em)\b", plain)]
            if prop in ("transition", "transition-duration", "transition-delay", "animation", "animation-duration", "animation-delay"):
                out += [(name, "duration", f"{prop}: {x}") for x in re.findall(r"(?<![\w.-])\d*\.?\d+m?s\b", plain) if float(re.sub(r"[a-z]", "", x)) != 0]
            if prop == "opacity" and re.fullmatch(r"-?\d*\.?\d+", plain.strip()) and plain.strip() not in ("0", "1"):
                out.append((name, "opacity", f"opacity: {plain.strip()}"))
        for var, has_fb in _var_refs(css):
            if has_fb and var not in JS_SET:
                out.append((name, "fallback", var))
            if var not in defined and var not in JS_SET:
                out.append((name, "undefined", var))
    # primitives are private to tokens/semantic.css (and defined in primitives.css)
    for f in css_files() + token_files():
        if f.name == "semantic.css" and f.parent.name == "tokens":
            continue
        for var, _ in _var_refs(_strip(f.read_text())):
            if prim.match(var):
                out.append((f.name, "primitive", var))
    return out


def load_allow() -> Counter:
    c: Counter = Counter()
    if ALLOW.exists():
        for line in ALLOW.read_text().splitlines():
            if line.strip() and not line.startswith("#"):
                c[line.strip()] += 1
    return c


def _key(v: tuple[str, str, str]) -> str:
    return "|".join(v)


def test_no_new_token_violations():
    found = Counter(_key(v) for v in scan())
    allow = load_allow()
    new = {k: n - allow.get(k, 0) for k, n in found.items() if n > allow.get(k, 0)}
    assert not new, "new raw values / bad token use (add a token, or fix the value):\n" + "\n".join(f"  {n}x {k}" for k, n in sorted(new.items()))


def test_allowlist_has_no_stale_entries():
    found = Counter(_key(v) for v in scan())
    stale = {k: n - found.get(k, 0) for k, n in load_allow().items() if n > found.get(k, 0)}
    if stale:
        msg = "allowlist entries that no longer match (delete them, the ratchet only shrinks):\n" + "\n".join(f"  {n}x {k}" for k, n in sorted(stale.items()))
        if os.environ.get("TOKENS_STRICT"):
            raise AssertionError(msg)
        print("WARNING:", msg)


def test_hard_rules_have_no_debt():
    """Fallbacks, undefined tokens and primitive leaks are never allowlisted."""
    bad = [v for v in scan() if v[1] in ("fallback", "undefined", "primitive")]
    assert not bad, "\n".join(map(str, bad))


def test_print_counts_per_category(capsys):
    counts = Counter(v[1] for v in scan())
    with capsys.disabled():
        print("\ntoken debt per category:", dict(sorted(counts.items())))


def test_token_files_and_link_order():
    assert not (CSS / "tokens.css").exists(), "tokens.css is replaced by tokens/*.css"
    assert [f.name for f in token_files()] == ["density.css", "primitives.css", "scale.css", "semantic.css"]
    html = (ROOT / "templates" / "base.html").read_text()
    links = re.findall(r'''href="\{\{ asset\('css/([\w/.-]+)'\) \}\}"''', html)   # wave 9: versioned asset() URLs
    assert links[:4] == ["tokens/primitives.css", "tokens/semantic.css", "tokens/scale.css", "tokens/density.css"]
    assert all(link in {p.relative_to(CSS).as_posix() for p in css_files() + token_files()} for link in links)


def test_single_semantic_block_driven_by_color_scheme():
    sem = (CSS / "tokens" / "semantic.css").read_text()
    assert "@media" not in sem, "one light-dark() block; no per-scheme media copies"
    assert "color-scheme: light dark" in sem
    assert re.search(r':root\[data-theme="light"\]\s*\{\s*color-scheme: light', sem)
    assert re.search(r':root\[data-theme="dark"\]\s*\{\s*color-scheme: dark', sem)
    assert sem.count("light-dark(") > 50


def test_paper_direction_is_gone():
    for p in [*CSS.rglob("*.css"), ROOT / "templates" / "base.html", ROOT / "static" / "theme-boot.js", *(ROOT / "static" / "js").rglob("*.js")]:
        t = p.read_text()
        assert "data-direction" not in t and "careerops-direction" not in t and "?direction" not in t, p


def test_unified_names_have_no_losers():
    losers = r"--(?:radius-[123]|elev-\d|target-min|prose-max|dur-fast|row-h-compact|space-half|hairline|ring-w)(?![\w-])"
    for p in [*CSS.rglob("*.css"), *(ROOT / "templates").rglob("*.html"), *(ROOT / "static" / "js").rglob("*.js")]:
        assert not re.search(losers, p.read_text()), p


def test_defined_semantic_tokens_exist():
    names = defined_names()
    for n in ["--surface-0", "--surface-3", "--text-tertiary", "--border-strong", "--accent", "--state-hover", "--state-selected",
              "--viz-1", "--viz-6", "--viz-dash-long", "--viz-w-bold", "--gap-related", "--gap-page", "--pad-card", "--gutter-page",
              "--nudge", "--radius-lg", "--bw-1", "--shadow-2", "--z-drawer", "--dur-1", "--op-muted", "--bp-wide", "--touch-min", "--measure"]:
        assert n in names, n


def test_deprecated_aliases_are_gone():
    forbidden = r"--(?:gap|section-gap|card-pad|page-px|cell-px|cell-py)(?![\w-])"
    for p in [*CSS.rglob("*.css"), *(ROOT / "templates").rglob("*.html"), *(ROOT / "static" / "js").rglob("*.js"), ROOT / "viz.py"]:
        assert not re.search(forbidden, p.read_text()), p


def test_breakpoints_use_only_the_three_values():
    for p in CSS.rglob("*.css"):
        for m in re.findall(r"@media[^{]*", p.read_text()):
            if "prefers-" in m:
                continue
            assert set(re.findall(r"(\d+)px", m)) <= {"640", "960", "1280"}, (p, m)
            assert "max-width" not in m and "min-width" not in m, (p, m)


def baseline() -> None:
    lines = sorted(_key(v) for v in scan() if v[1] not in ("fallback", "undefined", "primitive"))
    ALLOW.write_text("# Known token debt (file|category|detail). May only shrink. See tests/test_tokens.py.\n" + "\n".join(lines) + "\n")
    print(dict(sorted(Counter(k.split("|")[1] for k in lines).items())))


if __name__ == "__main__":
    if "--baseline" in sys.argv:
        baseline()
