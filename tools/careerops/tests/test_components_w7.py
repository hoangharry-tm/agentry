"""Wave 7 B1: component contracts (button tiers, busy text, badges, segmented, state layers)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from careerops import viz

CSS = Path(__file__).resolve().parent.parent / "src" / "careerops" / "static" / "css"
PKG = Path(__file__).resolve().parent.parent / "src" / "careerops"
JS = Path(__file__).resolve().parent.parent / "src" / "careerops" / "static" / "js"


@pytest.fixture(scope="module")
def env():
    e = Environment(loader=FileSystemLoader(str(PKG / "templates")), autoescape=select_autoescape(["html"]))
    e.filters.update(ago=lambda v: "2h ago", dtfmt=lambda v: str(v), label=lambda v: str(v).replace("_", " "), duration=str)
    e.globals.update(qurl=lambda base, params, **o: base)
    viz.register(e)
    return e


def render(env, src, **ctx):
    return env.from_string('{% from "_macros.html" import badge, button with context %}' + src).render(**ctx)


def _css() -> str:
    return (CSS / "components.css").read_text() + (CSS / "elements.css").read_text()


def test_busy_text_is_not_in_idle_accessible_name(env):
    out = render(env, '{{ button("Edit", "secondary", "button", None, None, "Saving…") }}')
    m = re.search(r'<span class="sr-only btn-status"([^>]*)></span>', out)
    assert m, out                                  # the status slot is EMPTY while idle
    assert 'data-busy="Saving…"' in m.group(1)
    assert "Saving…</span>" not in out
    js = (JS / "features" / "requests.js").read_text()
    assert ".btn-status" in js and "dataset.busy" in js and 'textContent = ""' in js


def test_tier_macro_and_alias(env):
    assert "btn tertiary" in render(env, '{{ button("Skip", "tertiary") }}')
    css = _css()
    assert ".btn.tertiary, .btn.ghost" in css and ".btn.danger" in css and ".btn.primary" in css
    assert "var(--c-hover)" in css and "var(--state-hover)" in css


def test_badge_quiet_by_default_loud_opt_in(env):
    assert " loud" not in render(env, '{{ badge("offer") }}')
    assert " loud" in render(env, '{{ badge("overdue", "negative", loud=True) }}')
    css = _css()
    assert ".badge.loud[" in css and "\\25B2" in css and "\\25C6" in css      # glyphs: shape, not hue alone


def test_segmented_macro_and_styles(env):
    out = render(env, '{% from "_macros.html" import segmented with context %}{{ segmented([("Board", "/a", True), ("Table", "/b", False)], "View") }}')
    assert 'class="seg"' in out and 'aria-current="page"' in out
    css = _css()
    assert ".seg-item:focus-visible" in css and ".seg-item[aria-current=\"page\"]" in css


def test_state_layers_selected_bar_and_float_borders():
    css = _css()
    assert "var(--c-selected)" in css and "--c-bar: inset var(--bw-2) 0 0 var(--accent)" in css
    assert "--border-strong" in css and ".ct-pop" in css


def test_no_deprecated_aliases_in_b1_files():
    files = [CSS / "components.css", CSS / "elements.css", CSS.parent.parent / "templates" / "_macros.html"]
    for f in files:
        txt = f.read_text()
        for alias in ("--gap)", "--section-gap", "--card-pad", "--page-px", "--cell-px", "--cell-py"):
            assert alias not in txt, (f.name, alias)


def test_table_rows_hit_the_density_token_and_edit_footer_is_sticky():
    css = (CSS / "components.css").read_text()
    td = [ln for ln in css.splitlines() if ln.startswith(".dt tbody td {")][0]
    assert "box-sizing: border-box" in td and "height: var(--dt-row)" in td  # padding is inside the 36/44px row
    el = (CSS / "elements.css").read_text()
    assert "dialog.edit-drawer :is(.ct-form-actions, .drawer-actions) { position: sticky" in el
    lay = (CSS / "layout.css").read_text()
    hidden = [ln for ln in lay.splitlines() if ln.strip().startswith(".counters, .cmd-label")]
    assert hidden and ".tools" not in hidden[0]  # theme + density stay in the top bar at tablet widths


def test_one_toast_style_for_every_flash():
    js = (JS / "features" / "requests.js").read_text()
    assert "flashOf" in js and "toast(flash.text" in js
    assert ".flashbox .flash.ok { display: none; }" in (CSS / "components.css").read_text()
