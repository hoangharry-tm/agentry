"""Wave 9 fix-pass guards (source-level; the behaviour was verified in a real browser, see design/wave9/qa.md)."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src/careerops"
JS = ROOT / "static/js/features"


def _src(p: str) -> str:
    return (ROOT / p).read_text()


def test_b5_boosted_nav_morphs_only_on_the_same_path():
    s = _src("static/js/features/nav.js")
    assert 'MAIN_SWAP_NEW = "outerHTML transition:true show:window:top"' in s
    assert 'MAIN_SWAP_SAME = "morph:outerHTML transition:true show:window:top"' in s
    assert "d.swapOverride = to === location.pathname" in s


def test_b5_no_settle_delay():
    assert '"defaultSettleDelay":0' in _src("templates/base.html")


def test_b1_retry_resends_the_submit_buttons_fields():
    s = _src("static/js/features/optimistic.js")
    assert "st.extra = submitterFields(" in s and "data-retry-field" in s


def test_b4_sse_echo_of_our_own_write_is_dropped():
    s = _src("static/js/features/live.js")
    assert 'type === "co-refresh"' in s and 'type.startsWith("sse:")' in s and "e.preventDefault()" in s and "ECHO_MS = 1500" in s


def test_b6_422_focus_looks_in_the_live_document():
    s = _src("static/js/features/requests.js")
    assert 'document.querySelector("dialog[open]")' in s and "setTimeout(focusBad, 0)" in s


def test_b2_b3_long_values_stay_inside_their_container():
    css = _src("static/css/components.css")
    assert ".dt td.cell-text" in css and ".empty > .btn" in css and "overflow-x: clip" in css
    assert 'class="cell-text" data-label="Company"' in _src("templates/contacts.html")
    assert "cell-text" in _src("templates/companies.html")
