"""Pure helpers behind the component macros (viz.py) + macro rendering smoke tests."""

from __future__ import annotations

import datetime as dt
import re

import pytest
from jinja2 import Environment, FileSystemLoader, select_autoescape

from careerops import viz
from careerops.settings import PKG


def test_width_class_buckets():
    assert viz.width_class(0) == "w-0"
    assert viz.width_class(37) == "w-35"
    assert viz.width_class(38) == "w-40"
    assert viz.width_class(250) == "w-100"
    assert viz.width_class(-4) == "w-0"
    assert viz.width_class(None) == "w-0"
    assert viz.width_class("x") == "w-0"


def test_pct_of():
    assert viz.pct_of(5, 10) == 50.0
    assert viz.pct_of(5, 0) == 0.0
    assert viz.pct_of(None, 10) == 0.0
    assert viz.pct_of(20, 10) == 100.0


def test_sparkline_line_has_emphasised_endpoint_and_accessible_name():
    svg = str(viz.sparkline([1, 2, 3, 5, 4, 6, 7, 9], "Outreach"))
    assert svg.startswith("<svg") and svg.endswith("</svg>")
    assert "role=\"img\"" in svg
    assert "Outreach: last 8 weeks, oldest to newest: 1, 2, 3, 5, 4, 6, 7, 9" in svg
    assert "<title>" in svg
    assert svg.count("<circle") == 1 and "spark-cur" in svg
    assert "style=" not in svg


def test_sparkline_bars_scale_and_current():
    svg = str(viz.sparkline([0, 2, 4], "x", kind="bars", width=30, height=20))
    rects = re.findall(r"<rect [^>]*>", svg)
    assert len(rects) == 3
    assert "spark-cur" in rects[-1] and "spark-cur" not in rects[0]
    heights = [float(re.search(r'height="([\d.]+)"', r).group(1)) for r in rects]
    assert heights[0] == 1.0 and heights[1] < heights[2]  # zero -> 1px stub, bars proportional


def test_sparkline_gaps_empty_and_escaping():
    gap = str(viz.sparkline([1, None, 3], "r", unit="%"))
    assert "n/a" in gap and gap.count("<polyline") == 0  # single points have no line
    assert "<line" in str(viz.sparkline([], "r")) and "no data" in str(viz.sparkline([], "r"))
    assert "n/a, n/a" in str(viz.sparkline([None, None], "r"))
    evil = str(viz.sparkline([1, 2], '"><script>x</script>'))
    assert "<script>" not in evil
    flat = str(viz.sparkline([3, 3, 3, 3], "flat"))
    assert "nan" not in flat.lower()


def test_delta_view_directions_and_tone():
    up = {"current": 8, "previous": 5, "delta": 3, "pct": 60.0, "direction": "up", "unit": ""}
    v = viz.delta_view(up)
    assert v["glyph"] == "▲" and v["text"] == "+3 (+60%)" and v["tone"] == "positive"
    assert viz.delta_view(up, good="down")["tone"] == "negative"
    assert viz.delta_view(up, good=None)["tone"] == "neutral"
    down = {"current": 2, "previous": 5, "delta": -3, "pct": -60.0, "direction": "down", "unit": ""}
    assert viz.delta_view(down)["text"] == "−3 (−60%)" and viz.delta_view(down)["tone"] == "negative"
    flat = {"current": 5, "previous": 5, "delta": 0, "pct": 0.0, "direction": "flat", "unit": ""}
    fv = viz.delta_view(flat)
    assert fv["glyph"] == "▬" and fv["tone"] == "neutral" and fv["text"] == "0"
    pct = {"current": 40.0, "previous": 25.0, "delta": 15.0, "pct": 60.0, "direction": "up", "unit": "%"}
    assert viz.delta_view(pct)["text"] == "+15%"  # unit already %, no duplicate percentage
    nopct = {"current": 3, "previous": 0, "delta": 3, "pct": None, "direction": "up", "unit": ""}
    assert viz.delta_view(nopct)["text"] == "+3"


def test_delta_view_empty():
    assert viz.delta_view(None)["empty"]
    assert viz.delta_view({})["empty"]
    assert viz.delta_view({"direction": "up", "current": None, "delta": None, "pct": None, "unit": "%"})["empty"]


@pytest.mark.parametrize(
    ("value", "tone"),
    [("hot", "life-3"), ("warm", "life-2"), ("cold", "life-1"), ("offer", "positive"), ("rejected", "negative"),
     ("awaiting_approval", "warning"), ("running", "agent"), ("closed", "muted"), ("zzz", "none"), (None, "none"), ("", "none")],
)
def test_badge_tone(value, tone):
    assert viz.badge_tone(value) == tone


def test_fit_tier():
    assert [viz.fit_tier(v) for v in (None, 10, 50, 69, 70, 100)] == ["none", "low", "mid", "mid", "high", "high"]


def test_funnel_rows_widths_and_bottleneck():
    stages = [
        {"stage": "new", "current": 10, "reached": 40, "conversion_pct": None},
        {"stage": "shortlisted", "current": 8, "reached": 20, "conversion_pct": 50.0},
        {"stage": "applied", "current": 2, "reached": 4, "conversion_pct": 20.0},
    ]
    rows = viz.funnel_rows(stages, bottleneck={"from": "shortlisted", "to": "applied"})
    assert [r["width"] for r in rows] == ["w-100", "w-50", "w-10"]
    assert [r["bottleneck"] for r in rows] == [False, False, True]
    assert rows[0]["first"] and not rows[1]["first"]
    assert viz.funnel_rows([]) == []


def test_group_days_labels_order_and_undated():
    today = dt.date(2026, 11, 24)
    items = [
        {"at": "2026-11-24T09:30:00Z", "t": 1}, {"at": "2026-11-24T08:00:00Z", "t": 2},
        {"at": "2026-11-23T20:00:00Z", "t": 3}, {"at": "2026-11-20T10:00:00Z", "t": 4},
        {"at": "2026-03-02", "t": 5}, {"at": "2025-01-05", "t": 6}, {"at": None, "t": 7},
    ]
    g = viz.group_days(items, today=today)
    assert [x["label"] for x in g] == ["Today", "Yesterday", "Friday", "Mar 2", "Jan 5, 2025", "Undated"]
    assert [i["t"] for i in g[0]["entries"]] == [1, 2]
    assert viz.group_days([], today=today) == []


def test_clock_and_initials():
    assert viz.clock("2026-11-24T09:30:00Z") == "09:30"
    assert viz.clock("2026-11-24") == ""
    assert viz.clock(None) == ""
    assert viz.initials("career-exec") == "CE" and viz.initials("") == "?" and viz.initials("hermes") == "H"


@pytest.fixture(scope="module")
def env():
    e = Environment(loader=FileSystemLoader(str(PKG / "templates")), autoescape=select_autoescape(["html"]))
    e.filters.update(ago=lambda v: "2h ago", dtfmt=lambda v: str(v), label=lambda v: str(v).replace("_", " "), duration=str)
    e.globals.update(qurl=lambda base, params, **o: base + "?" + "&".join(f"{k}={v}" for k, v in {**params, **o}.items() if v))
    viz.register(e)
    return e


def render(env, src, **ctx):
    return env.from_string('{% from "_macros.html" import badge, stat, meter, fit, funnel, th, timeline, empty, drawer, button, field, attention, stale_banner, delta, dot, kbd, ranked with context %}' + src).render(**ctx)


def test_macros_render_without_inline_style_and_escape(env):
    out = render(env, '{{ badge("offer") }}{{ badge("hot") }}{{ badge("<b>x</b>") }}{{ meter(72) }}{{ fit(None) }}'
                      '{{ stat("Out", 12, "7 d", dlt, series, good="up") }}{{ attention(3, "due", "critical", "/c") }}'
                      '{{ dot("live", "Live") }}{{ kbd("g", "o") }}{{ empty("Nothing", "Try X", "/x", "Go") }}',
                 dlt={"current": 3, "previous": 1, "delta": 2, "pct": 200.0, "direction": "up", "unit": ""}, series=[1, 2, 3])
    assert 'data-tone="positive"' in out and 'data-tone="life-3"' in out
    assert "<b>x</b>" not in out and "&lt;b&gt;x&lt;/b&gt;" in out
    assert 'role="meter"' in out and "w-70" in out and 'aria-valuenow="72"' in out
    assert "style=" not in out and "onclick" not in out and "<script" not in out
    assert 'data-sev="critical"' in out and "<kbd" in out


def test_th_aria_sort_and_drawer_dialog(env):
    out = render(env, '{{ th("Name", "name", "name", "asc", "/c", {}) }}{{ th("Fit", "fit", "name", "asc", "/c", {}, num=True) }}{{ th("Tags") }}')
    assert 'aria-sort="ascending"' in out and 'aria-sort="none"' in out and "sort=name&amp;dir=desc" in out
    assert out.count("scope=\"col\"") == 3
    dr = render(env, '{% call drawer("d1", "Title", "/ops", subtitle="sub") %}body{% endcall %}')
    for needle in ('role="dialog"', 'aria-modal="true"', 'aria-labelledby="d1-title"', 'data-drawer-close', "body"):
        assert needle in dr


def test_form_macros_validation_and_attrs(env):
    out = render(env, '{{ field("Email", "email", "a@b.c", type="email", error="Bad address", required=True, attrs={"hx-post": "/v"}) }}'
                      '{{ button("Save", "primary", "submit") }}')
    assert 'aria-invalid="true"' in out and 'role="alert"' in out and 'hx-post="/v"' in out
    assert 'aria-describedby="f-email-msg"' in out and 'type="submit"' in out and "btn primary" in out


def test_timeline_groups_and_empty(env):
    out = render(env, '{{ timeline(items) }}', items=[{"at": "2026-11-24T09:00:00Z", "kind": "interaction", "direction": "in", "channel": "email", "title": "Reply"}])
    assert "tl-day" in out and "inbound" in out and "09:00" in out
    assert "empty-title" in render(env, '{{ timeline([]) }}')


def test_stale_banner_server_side(env):
    old = (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=20)).isoformat()
    new = dt.datetime.now(dt.UTC).isoformat()
    assert " hidden" not in render(env, '{{ stale_banner(t, 300) }}', t=old).split(">")[0]
    assert render(env, '{{ stale_banner(t, 300) }}', t=new).split(">")[0].endswith("hidden")
