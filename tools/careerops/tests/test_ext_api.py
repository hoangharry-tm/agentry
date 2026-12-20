"""Chrome extension API: identity + Origin allowlist + CORS, fill plans, PDFs, snapshots, submitted."""
from __future__ import annotations

import json
import os

import httpx
import pytest

from careerops.app import create_app

from .conftest import LOGIN, cli, event_rows, make_settings

EXT = "chrome-extension://" + "a" * 32
EVIL = "chrome-extension://" + "b" * 32
PDF = b"%PDF-1.4\n%fake\n"


def plan(job_id=1, **over):
    p = {"schema": "fill_plan/v1", "job_id": job_id, "company": "Acme", "title": "SWE Intern",
         "apply_url": "https://boards.example.test/acme/1", "generated_at": "2026-11-25T14:03:00Z",
         "files": [{"role": "resume", "filename": "Resume.pdf"}],
         "answers": [{"key": "why", "label": "Why Acme?", "aliases": [], "type": "textarea", "value": "Because <b>x</b>",
                      "options_hint": [], "source": "package", "confidence": "high"}],
         "standard": {"first_name": "Ada", "last_name": "L", "email": "a@example.test"},
         "unanswered": [{"label": "Veteran?", "reason": "unknown"}], "notes": ""}
    p.update(over)
    return p


@pytest.fixture
def packages(env):
    d = env / "packages"
    d.mkdir()
    return d


def make_pkg(packages, name="acme-1", job_plan=None, pdf=PDF):
    d = packages / name
    d.mkdir()
    (d / "fill_plan.json").write_text(json.dumps(job_plan or plan()))
    (d / "Resume.pdf").write_bytes(pdf)
    return d


@pytest.fixture
async def x(env, packages, settings):
    s = make_settings(env, ext_origins=EXT, packages_dir=packages)
    app = create_app(s)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as http:
            http.s = s
            yield http


def H(**kw):
    return {"Tailscale-User-Login": LOGIN, "Origin": EXT, **kw}


def setpkg(s, jid, path, status="ready_to_submit"):
    cli(s, "job", "update", str(jid), f"--package-path={path}")
    cli(s, "job", "status", str(jid), status)


async def test_auth_matrix(x):
    assert (await x.get("/api/ext/jobs", headers=H())).status_code == 200
    assert (await x.get("/api/ext/jobs", headers={"Origin": EXT})).status_code == 403  # no identity
    assert (await x.get("/api/ext/jobs", headers={**H(), "Tailscale-User-Login": "m@example.com"})).status_code == 403
    assert (await x.get("/api/ext/jobs", headers={"Tailscale-User-Login": LOGIN})).status_code == 403  # no Origin
    # Chrome omits Origin on extension GETs: accepted only with the custom header (pages cannot send it cross-origin)
    ok = await x.get("/api/ext/jobs", headers={"Tailscale-User-Login": LOGIN, "X-CareerOps-Ext": "1"})
    assert ok.status_code == 200
    assert (await x.get("/api/ext/jobs", headers={"Tailscale-User-Login": LOGIN, "X-CareerOps-Ext": "0"})).status_code == 403
    assert (await x.get("/api/ext/jobs", headers={"X-CareerOps-Ext": "1"})).status_code == 403  # header but no identity
    assert (await x.get("/api/ext/jobs", headers=H(Origin=EVIL, **{"X-CareerOps-Ext": "1"}))).status_code == 403  # bad Origin wins
    assert (await x.get("/api/ext/jobs", headers=H(Origin=EVIL))).status_code == 403
    assert (await x.get("/api/ext/jobs", headers=H(Origin="https://evil.example"))).status_code == 403
    assert (await x.get("/api/ext/jobs", headers=H(Origin="null"))).status_code == 403


async def test_disabled_without_env(env, packages):
    app = create_app(make_settings(env, packages_dir=packages))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as http:
            assert (await http.get("/api/ext/jobs", headers=H())).status_code == 403


async def test_cors_headers_and_preflight(x):
    r = await x.get("/api/ext/jobs", headers=H())
    h = r.headers
    assert h["access-control-allow-origin"] == EXT and "access-control-allow-credentials" not in h
    assert h["cache-control"] == "no-store" and "set-cookie" not in h and "default-src" in h["content-security-policy"]
    pre = await x.options("/api/ext/jobs/1/submitted", headers={"Origin": EXT, "Access-Control-Request-Method": "POST"})
    assert pre.status_code == 204 and pre.headers["access-control-allow-origin"] == EXT
    bad = await x.options("/api/ext/jobs/1/submitted", headers={"Origin": EVIL})
    assert bad.status_code == 403 and "access-control-allow-origin" not in bad.headers
    # the HTML app never grants CORS
    r = await x.get("/", headers=H())
    assert "access-control-allow-origin" not in r.headers


async def test_html_app_unchanged_for_ext_origin_post(x):
    # an extension origin does not bypass CSRF on the HTML routes
    r = await x.post("/jobs/1/notes", data={"notes": "x"}, headers=H())
    assert r.status_code == 403


async def test_job_list(x):
    cli(x.s, "job", "status", "1", "ready_to_submit")
    cli(x.s, "job", "status", "2", "package_ready")
    r = await x.get("/api/ext/jobs?status=ready_to_submit,package_ready", headers=H())
    rows = r.json()["jobs"]
    assert {j["id"] for j in rows} >= {1, 2} and set(rows[0]) == {"id", "company", "title", "apply_url", "status"}
    assert all(j["status"] in ("ready_to_submit", "package_ready") for j in rows)
    assert (await x.get("/api/ext/jobs?status=applied", headers=H())).status_code == 422
    assert (await x.get("/api/ext/jobs?status=new%27%20OR%201=1", headers=H())).status_code == 422


async def test_fill_plan_ok(x, packages):
    d = make_pkg(packages)
    setpkg(x.s, 1, d)
    r = await x.get("/api/ext/jobs/1/fill-plan", headers=H())
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["schema"] == "fill_plan/v1" and b["answers"][0]["value"] == "Because <b>x</b>"
    assert "path" not in b["files"][0] and b["status"] == "ready_to_submit"


async def test_fill_plan_invalid(x, packages):
    setpkg(x.s, 1, make_pkg(packages))
    bad = [plan(schema="fill_plan/v2"), plan(job_id="1"), plan(job_id=2), plan(answers=[{"key": "k"}]),
           plan(files=[{"role": "evil", "filename": "Resume.pdf"}]), plan(files=[{"role": "resume", "filename": "../x.pdf"}]),
           plan(notes="x" * 6000), plan(apply_url="javascript:alert(1)")]
    for p in bad:
        (packages / "acme-1" / "fill_plan.json").write_text(json.dumps(p))
        assert (await x.get("/api/ext/jobs/1/fill-plan", headers=H())).status_code == 422, p
    (packages / "acme-1" / "fill_plan.json").write_text("not json")
    assert (await x.get("/api/ext/jobs/1/fill-plan", headers=H())).status_code == 422
    (packages / "acme-1" / "fill_plan.json").write_text(" " * 300_000)
    assert (await x.get("/api/ext/jobs/1/fill-plan", headers=H())).status_code == 413


async def test_fill_plan_drops_unknown_keys(x, packages):
    setpkg(x.s, 1, make_pkg(packages, job_plan={**plan(), "token": "SECRET"}))
    assert "SECRET" not in (await x.get("/api/ext/jobs/1/fill-plan", headers=H())).text


async def test_path_traversal_and_symlinks(x, packages, env):
    outside = env / "outside"
    outside.mkdir()
    (outside / "fill_plan.json").write_text(json.dumps(plan()))
    # package path outside the packages root, with dotdot, relative, nested, root itself
    for pp in (str(outside), f"{packages}/../outside", "acme-1", str(packages), f"{packages}/a/b", f"{packages}/..", ""):
        cli(x.s, "job", "update", "1", f"--package-path={pp}")
        assert (await x.get("/api/ext/jobs/1/fill-plan", headers=H())).status_code == 404, pp
    # package folder is a symlink to elsewhere
    os.symlink(outside, packages / "link-pkg")
    cli(x.s, "job", "update", "1", f"--package-path={packages}/link-pkg")
    assert (await x.get("/api/ext/jobs/1/fill-plan", headers=H())).status_code == 404
    # fill_plan.json itself is a symlink out of the package
    d = packages / "real"
    d.mkdir()
    os.symlink(outside / "fill_plan.json", d / "fill_plan.json")
    cli(x.s, "job", "update", "1", f"--package-path={d}")
    assert (await x.get("/api/ext/jobs/1/fill-plan", headers=H())).status_code == 404
    # PDF symlinked to a secret
    d2 = make_pkg(packages, "p2")
    (d2 / "Resume.pdf").unlink()
    secret = outside / "secret.pdf"
    secret.write_bytes(PDF)
    os.symlink(secret, d2 / "Resume.pdf")
    cli(x.s, "job", "update", "1", f"--package-path={d2}")
    assert (await x.get("/api/ext/jobs/1/file/resume", headers=H())).status_code == 404


async def test_file_download(x, packages):
    setpkg(x.s, 1, make_pkg(packages))
    r = await x.get("/api/ext/jobs/1/file/resume", headers=H())
    assert r.status_code == 200 and r.content == PDF and r.headers["content-type"] == "application/pdf"
    assert (await x.get("/api/ext/jobs/1/file/cover_letter", headers=H())).status_code == 404  # not in the plan
    assert (await x.get("/api/ext/jobs/1/file/..%2Ffill_plan.json", headers=H())).status_code == 404
    assert (await x.get("/api/ext/jobs/1/file/passwd", headers=H())).status_code == 404
    assert (await x.get("/api/ext/jobs/999/file/resume", headers=H())).status_code == 404


async def test_file_not_pdf_and_too_large(x, packages):
    d = make_pkg(packages, pdf=b"<html>nope</html>")
    setpkg(x.s, 1, d)
    assert (await x.get("/api/ext/jobs/1/file/resume", headers=H())).status_code == 415
    (d / "Resume.pdf").write_bytes(b"%PDF-" + b"0" * (5 * 1024 * 1024))
    assert (await x.get("/api/ext/jobs/1/file/resume", headers=H())).status_code == 413


def snap(n=2, **over):
    s = {"url_origin": "https://boards.example.test", "fields": [
        {"label": f"Q{i}", "name": f"q{i}", "id": f"id{i}", "type": "text", "required": True, "options": ["a"], "section": "S"}
        for i in range(n)]}
    s.update(over)
    return s


def post(x, path, body, **hdr):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return x.post(path, content=raw, headers=H(**{"Content-Type": "application/json", **hdr}))


async def test_snapshot_ok_and_stored(x):
    r = await post(x, "/api/ext/jobs/1/form-snapshot", snap())
    assert r.status_code == 200 and r.json()["fields"] == 2
    latest = cli(x.s, "form-snapshot", "show", "1")
    assert latest["captured_by"] == "operator-extension" and latest["fields"][0]["label"] == "Q0"
    assert any(e["actor"] == "operator-extension" and e["entity"] == "form_snapshot" for e in event_rows(x.s))


async def test_snapshot_rejections(x):
    p = "/api/ext/jobs/1/form-snapshot"
    big = snap(301)
    assert (await post(x, p, big)).status_code == 422
    withvalue = snap()
    withvalue["fields"][0]["value"] = "the operator"
    assert (await post(x, p, withvalue)).status_code == 422  # values are never accepted
    assert (await post(x, p, snap(extra=1))).status_code == 422
    long = snap()
    long["fields"][0]["label"] = "x" * 301
    assert (await post(x, p, long)).status_code == 422
    assert (await post(x, p, snap(url_origin="https://h.test/path?q=1"))).status_code == 422
    assert (await post(x, p, snap(url_origin="javascript:alert(1)"))).status_code == 422
    assert (await post(x, p, b"{not json")).status_code == 422
    assert (await post(x, "/api/ext/jobs/999/form-snapshot", snap())).status_code == 404
    huge = snap()
    huge["fields"][0]["label"] = "x" * 300_000
    assert (await post(x, p, huge)).status_code == 413  # body cap before parsing
    r = await x.post(p, content=json.dumps(snap()), headers=H(**{"Content-Type": "text/plain"}))
    assert r.status_code == 415
    r = await x.post(p, content=b"a=b", headers=H(**{"Content-Type": "application/x-www-form-urlencoded"}))
    assert r.status_code == 415
    assert (await x.post(p, content=json.dumps(snap()), headers={"Tailscale-User-Login": LOGIN,
            "Origin": EVIL, "Content-Type": "application/json"})).status_code == 403


async def test_submitted(x):
    p = "/api/ext/jobs/1/submitted"
    cli(x.s, "job", "status", "1", "new")
    assert (await post(x, p, {})).status_code == 409
    cli(x.s, "job", "status", "1", "ready_to_submit")
    r = await post(x, p, {})
    assert r.status_code == 200 and cli(x.s, "job", "show", "1")["status"] == "applied"
    assert any(e["actor"] == "operator-extension" and e["entity"] == "job" for e in event_rows(x.s))
    assert (await post(x, p, {})).status_code == 409
    assert (await post(x, "/api/ext/jobs/999/submitted", {})).status_code == 404
    assert (await x.post(p, content=b"{}", headers={"Origin": EXT, "Content-Type": "application/json"})).status_code == 403


async def test_ext_rate_limit(env, packages):
    app = create_app(make_settings(env, ext_origins=EXT, packages_dir=packages, ext_rate_limit=3))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as http:
            codes = [(await http.get("/api/ext/jobs", headers=H())).status_code for _ in range(5)]
    assert codes[:3] == [200] * 3 and 429 in codes


async def test_unknown_and_method(x):
    assert (await x.get("/api/ext/nope", headers=H())).status_code == 404
    assert (await x.put("/api/ext/jobs", headers=H())).status_code == 405
    assert (await x.get("/api/ext/jobs/abc/fill-plan", headers=H())).status_code == 422
