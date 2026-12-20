import json
import re

import pytest

PAGES = ["/", "/contacts", "/jobs", "/ops", "/activity", "/companies", "/search?q=a"]
INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>", re.I)
STYLE_ATTR = re.compile(r"\sstyle\s*=", re.I)
INLINE_HANDLER = re.compile(r"\son[a-z]+\s*=\s*[\"']", re.I)


async def test_csp_header_has_no_unsafe(client):
    r = await client.get("/")
    csp = r.headers["content-security-policy"]
    assert "unsafe-" not in csp and "nonce" not in csp
    assert "script-src 'self'" in csp and "style-src 'self'" in csp


@pytest.mark.parametrize("path", PAGES)
async def test_pages_have_no_inline_script_or_style(client, path):
    r = await client.get(path)
    assert r.status_code == 200
    html = r.text
    assert not INLINE_SCRIPT.search(html), "inline <script> without src"
    assert not STYLE_ATTR.search(html), 'style="" attribute'
    assert not INLINE_HANDLER.search(html), "inline event handler"


async def test_base_loads_one_module_entry(client):
    html = (await client.get("/")).text
    assert re.search(r'<script type="module" src="/static/v/[0-9a-f]{10}/js/main\.js">', html)
    assert "/static/app.js" not in html
    assert 'id="edit-drawer"' in html


async def test_htmx_eval_paths_disabled(client):
    html = (await client.get("/")).text
    assert '"allowEval":false' in html and '"allowScriptTags":false' in html


async def test_htmx_never_settles_style_attributes(client):
    # htmx copies attributesToSettle from the old node to the new one with setAttribute(); a `style` attribute (even style=""
    # added by a browser extension, autofill or Playwright's screenshot) then trips style-src-attr and spams the console.
    html = (await client.get("/")).text
    m = re.search(r'name="htmx-config" content=\'([^\']*)\'', html)
    assert m
    cfg = json.loads(m.group(1))
    assert "style" not in cfg["attributesToSettle"] and "class" in cfg["attributesToSettle"]
