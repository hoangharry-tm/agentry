from __future__ import annotations

import pytest

from .conftest import cli, make_settings

PAGES = ["/", "/contacts", "/contacts?view=due", "/contacts?view=hot&sort=name&dir=asc&page=1", "/contacts?layout=board",
         "/contacts?stage=replied&warmth=hot&has_email=1&tag=ml", "/contacts/1", "/jobs", "/jobs?view=table",
         "/jobs?view=table&min_fit=80&sort=deadline&dir=asc", "/jobs/1", "/ops", "/ops?task=t3", "/ops/task/t1",
         "/activity", "/activity?source=kanban", "/activity?actor=career-scout&entity=job", "/companies", "/companies/1",
         "/search?q=ada", "/counters"]


@pytest.mark.parametrize("path", PAGES)
async def test_pages_render_with_seed(client, path):
    r = await client.get(path)
    assert r.status_code == 200, r.text[:300]
    assert "Career Ops" in r.text or path == "/counters" or path.startswith("/ops/task")


@pytest.mark.parametrize("path", [p for p in PAGES if not p.startswith(("/ops?task", "/ops/task"))])
async def test_pages_render_without_kanban(env, path):
    from httpx import ASGITransport, AsyncClient

    from careerops.app import create_app
    s = make_settings(env, kanban_db=env / "nope" / "kanban.db", hermes_home=env / "nohome")
    application = create_app(s)
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="https://testserver") as http:
            r = await http.get(path, headers={"Tailscale-User-Login": "operator@example.com"})
            assert r.status_code == 200, r.text[:300]


async def test_unknown_records_404(client):
    for p in ("/contacts/9999", "/jobs/9999", "/companies/9999", "/ops/task/nope"):
        assert (await client.get(p)).status_code == 404


async def test_seed_content_visible(client):
    r = await client.get("/contacts?q=Lovelace")
    assert "Ada Lovelace" in r.text
    r = await client.get("/ops")
    assert "Tailor resume for Shopify" in r.text and "blocked" in r.text
    assert "https://discord.com/channels/200000000000000000/3000000000000000001" in r.text
    r = await client.get("/")
    assert "quota governor" in r.text.lower() or "Quota governor" in r.text


async def test_csv_export_and_formula_escape(client, settings):
    cli(settings, "contact", "add", "--name=@evil", "--company=Stripe")
    r = await client.get("/contacts.csv?q=evil")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "'@evil" in r.text


async def test_autoescape(client, settings):
    cli(settings, "contact", "add", "--name=<script>alert(1)</script>", "--company=Stripe")
    r = await client.get("/contacts?q=script")
    assert "<script>alert(1)" not in r.text and "&lt;script&gt;" in r.text


async def test_empty_database_pages(tmp_path):
    from httpx import ASGITransport, AsyncClient

    from careerops.app import create_app
    cli_settings = make_settings(tmp_path)
    cli(cli_settings, "init")
    application = create_app(cli_settings)
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="https://testserver") as http:
            for p in ("/", "/contacts", "/contacts?layout=board", "/jobs", "/jobs?view=table", "/ops", "/activity", "/companies", "/search?q=x"):
                r = await http.get(p, headers={"Tailscale-User-Login": "operator@example.com"})
                assert r.status_code == 200, (p, r.text[:200])


async def test_healthz_no_auth(client):
    r = await client.http.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True, "career_db": True, "kanban_db": True}


async def test_overview_dashboard_sections(client):
    r = await client.get("/")
    assert r.status_code == 200
    for needle in ('class="att-strip"', "Overdue follow-ups", "Do next", "What changed", "This week", "Pipeline",
                   "Going cold", "Deadlines at risk", "Quota governor", 'id="live"', "sse:overview"):
        assert needle in r.text, needle
    assert "style=" not in r.text


async def test_ops_summary_lanes_and_drawer(client):
    r = await client.get("/ops?task=t3")
    assert r.status_code == 200
    assert "Lanes this week" in r.text and 'id="lane-apps"' in r.text and "Failing crons" in r.text
    assert 'role="dialog"' in r.text and "Tailor resume for Shopify" in r.text
    # problem lanes open first, in the page order
    assert r.text.index('id="lane-scout"') < r.text.index('id="lane-exec"')


async def test_overview_empty_state(env):
    from httpx import ASGITransport, AsyncClient

    from careerops.app import create_app
    s = make_settings(env, careerdb_dir=env / "none", kanban_db=env / "nope" / "kanban.db", hermes_home=env / "nohome")
    application = create_app(s)
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="https://testserver") as http:
            r = await http.get("/", headers={"Tailscale-User-Login": "operator@example.com"})
            assert r.status_code == 200 and "No jobs or contacts yet" in r.text and "Quota governor" in r.text


@pytest.mark.parametrize("path,base", [("/contacts?sort=company&dir=desc&stage=replied", "/contacts"),
                                       ("/jobs?view=table&sort=fit&dir=asc&min_fit=50", "/jobs")])
async def test_phone_sort_control(client, path, base):
    r = await client.get(path)
    html = r.text
    assert f'class="filters sort-ctl" method="get" action="{base}"' in html
    form = html.split('class="filters sort-ctl"')[1].split("</form>")[0]
    assert 'name="sort"' in form and 'name="dir"' in form and 'type="submit"' in form
    key = path.split("sort=")[1].split("&")[0]
    assert f'<option value="{key}" selected>' in form
    assert 'name="page"' not in form and 'name="sort" value' not in form
    if "stage=replied" in path:
        assert 'name="stage" value="replied"' in form
    else:
        assert 'name="view" value="table"' in form and 'name="min_fit" value="50"' in form


async def test_board_marks_empty_columns(client):
    r = await client.get("/jobs")
    assert 'class="col"' in r.text and "style=" not in r.text
    assert 'class="col is-empty"' in r.text or 'class="col col-exits"' in r.text


@pytest.mark.parametrize("path", ["/contacts", "/jobs", "/activity", "/companies", "/search?q=a"])
async def test_filter_bar_uses_real_labels_and_htmx(client, path):
    html = (await client.get(path)).text
    assert 'hx-get="/' in html and 'hx-push-url="true"' in html and 'class="btn filter-submit" type="submit"' in html
    assert "field--inline" in html and 'class="field-label" for="ff-' in html
    assert 'id="page-sub"' in html or "page-title" in html


async def test_job_detail_rebuilt(client):
    r = await client.get("/jobs/1")
    h = r.text
    for needle in ('class="stepper"', 'popovertarget="job-status-pop"', 'data-edit="/jobs/1/edit"', 'class="graph-ego-host"',
                   "/graph/ego?focus=job:1", "Linked contacts", "Timeline", "Package and approval"):
        assert needle in h, needle
    assert "agent + Discord only" not in h and "style=" not in h


async def test_job_edit_fragment_and_post(client, settings):
    r = await client.get("/jobs/1/edit")
    assert r.status_code == 200 and 'hx-post="/jobs/1/edit"' in r.text and 'name="notes"' in r.text
    assert (await client.get("/jobs/9999/edit")).status_code == 404
    ok = await client.post("/jobs/1/edit", {"status": "shortlisted", "note": "x", "notes": "hello", "o_notes": ""})
    assert ok.status_code == 200 and "Saved" in ok.text
    none = await client.post("/jobs/1/edit", {"status": "", "notes": "hello", "o_notes": "hello"})
    assert none.status_code == 200 and "No changes to save" in none.text  # closes quietly, like the contact drawer
    bad = await client.post("/jobs/1/edit", {"status": "applied"})
    assert bad.status_code == 422


async def test_company_detail_names_and_connections(client):
    h = (await client.get("/companies/1")).text
    assert "focus=company:1" in h and "Drafts" in h and "Draft for contact 2 " not in h


async def test_counters_menu_and_ops_folds(client):
    h = (await client.get("/counters")).text
    assert 'popovertarget="needs-pop"' in h and "Follow-ups due" in h
    o = (await client.get("/ops")).text
    assert 'class="ops-fold"' in o and "Recent careerdb writes" in o and " #" not in o.split("Recent careerdb writes")[1][:300]


async def test_activity_day_groups_and_search_rows(client):
    h = (await client.get("/activity")).text
    assert 'class="feed-day-h"' in h
    s = (await client.get("/search?q=a")).text
    assert 'class="result-type"' in s and 'class="result-sub"' in s
    assert "No matches" in (await client.get("/search?q=zzzzqq")).text


async def test_funnel_conversion_only_on_weak_steps(client):
    h = (await client.get("/")).text
    assert h.count("fnl-conv\"") < 6 and "biggest drop" in h


# ---- wave E (QA fixes) regression tests ----

_PAGE_PATHS = [p for p in PAGES if not p.startswith(("/ops/task", "/counters"))]
_VOID = {"input", "br", "img", "hr", "meta", "link", "source", "path", "circle", "rect", "line", "polygon"}


def _primaries(html: str) -> list[str]:
    """Primary buttons on the page surface: popovers and dialogs are their own surfaces and are skipped."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack: list[bool] = []
            self.found: list[str] = []

        def handle_starttag(self, tag, attrs):
            if tag in _VOID:
                return
            a = dict(attrs)
            surface = tag == "dialog" or "popover" in a
            self.stack.append(surface)
            if not any(self.stack) and "primary" in (a.get("class") or "").split() and "btn" in (a.get("class") or "").split():
                self.found.append(a.get("class") or "")

        def handle_endtag(self, tag):
            if tag not in _VOID and self.stack:
                self.stack.pop()

    p = P()
    p.feed(html)
    return p.found


@pytest.mark.parametrize("path", _PAGE_PATHS)
async def test_one_primary_per_page(client, path):
    found = _primaries((await client.get(path)).text)
    assert len(found) <= 1, f"{path}: {len(found)} primary buttons on the page surface"


async def test_contact_page_primary_is_the_composer(client):
    html = (await client.get("/contacts/1")).text
    assert len(_primaries(html)) == 1
    head = html.split("ct-actions")[1].split("</div>")[0]
    assert "btn primary" not in head and "Log interaction" in head


@pytest.mark.parametrize("path,keep", [("/jobs?view=table&status=applied", "/jobs?view=table"),
                                       ("/contacts?layout=board&stage=replied", "/contacts?layout=board")])
async def test_reset_keeps_the_view(client, path, keep):
    html = (await client.get(path)).text
    assert f'href="{keep}">Reset</a>' in html


async def test_reset_without_view_goes_to_default(client):
    assert 'href="/jobs">Reset</a>' in (await client.get("/jobs")).text


async def test_first_sort_click_direction(client):
    html = (await client.get("/jobs?view=table&sort=fit&dir=desc")).text
    assert "sort=title&amp;dir=asc" in html and "sort=company&amp;dir=asc" in html  # text: A-Z first
    assert "sort=updated&amp;dir=desc" in html                                     # recency: newest first
    assert "sort=fit&amp;dir=asc" in html                                          # active column toggles
    assert "sort=deadline&amp;dir=asc" in html                                     # due date: soonest first
