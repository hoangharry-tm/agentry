from __future__ import annotations

import re
from pathlib import Path

from httpx import ASGITransport, AsyncClient

from careerops.app import create_app
from careerops.routes.design import reference

from .conftest import make_settings

LOGIN = {"Tailscale-User-Login": "operator@example.com"}


async def _get(env, path, **over):
    app = create_app(make_settings(env, **over))
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as http:
            return await http.get(path, headers=LOGIN)


async def test_design_is_404_without_dev(env):
    assert (await _get(env, "/_design", dev=False)).status_code == 404


async def test_design_renders_in_dev_without_inline_styles(env):
    r = await _get(env, "/_design", dev=True)
    assert r.status_code == 200
    assert "Design tokens" in r.text and "style=" not in r.text and "--surface-0" in r.text


def test_every_listed_swatch_has_a_class():
    css = (Path(__file__).resolve().parent.parent / "src/careerops/static/css/design.css").read_text()
    ref = reference()
    for n, _ in ref["surfaces"] + ref["accents"] + ref["states"]:
        assert f".bg-{n[2:]} " in css, n
    for n, _ in ref["texts"]:
        assert f".fg-{n[2:]} " in css, n
    for s, _ in ref["signals"] + ref["lives"]:
        assert re.search(rf"\.sg-{s} ", css), s


async def test_favicon(client):
    r = await client.get("/favicon.ico")
    assert r.status_code == 200 and "svg" in r.headers["content-type"]
    assert (await client.get("/static/favicon.svg")).status_code == 200
