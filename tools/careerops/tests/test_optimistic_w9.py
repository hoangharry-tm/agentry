"""Wave 9 optimistic layer: every data-opt form has a valid target/template on the rendered page; slots are textContent only."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

JS = Path(__file__).resolve().parents[1] / "src/careerops/static/js/features/optimistic.js"
VOID = {"input", "br", "img", "hr", "meta", "link", "path", "circle"}


class Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict]] = []
        self.forms: list[tuple[dict, list[dict], set[str]]] = []  # attrs, ancestors' attrs, field names
        self.ids: dict[str, dict] = {}
        self.classes: set[str] = set()
        self.attrs: set[tuple[str, str]] = set()
        self.templates: dict[str, list[tuple[str, dict]]] = {}
        self._tpl: str | None = None
        self._form: tuple[dict, set[str]] | None = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if self._tpl is not None:
            self.templates[self._tpl].append((tag, a))
        for c in a.get("class", "").split():
            self.classes.add(c)
        for k, v in a.items():
            self.attrs.add((k, v))
        if "id" in a:
            self.ids[a["id"]] = a
        if tag == "template" and a.get("id"):
            self._tpl = a["id"]
            self.templates[self._tpl] = []
        if tag == "form" and a.get("data-opt"):
            self._form = (a, set())
            self.forms.append((a, [x[1] for x in self.stack], self._form[1]))
        if self._form and tag in ("input", "select", "textarea") and a.get("name"):
            self._form[1].add(a["name"])
        if tag not in VOID:
            self.stack.append((tag, a))

    def handle_endtag(self, tag):
        if tag == "template":
            self._tpl = None
        if tag == "form":
            self._form = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def parse(html: str) -> Page:
    p = Page()
    p.feed(html)
    return p


def selector_tokens_exist(page: Page, sel: str) -> bool:
    for cls in re.findall(r"\.([\w-]+)", sel):
        if cls not in page.classes:
            return False
    for i in re.findall(r"#([\w-]+)", sel):
        if i not in page.ids:
            return False
    for k, v in re.findall(r"\[([\w-]+)=\"?([\w-]+)\"?\]", sel):
        if (k, v) not in page.attrs:
            return False
    return True


async def _pages(client):
    out = []
    for path in ["/jobs/1", "/companies/1"] + [f"/contacts/{i}" for i in range(1, 9)]:
        r = await client.get(path)
        if r.status_code == 200:
            out.append((path, parse(r.text)))
    return out


async def test_every_opt_form_has_valid_target_or_template(client):
    pages = await _pages(client)
    modes = set()
    for path, p in pages:
        for attrs, ancestors, fields in p.forms:
            mode = attrs["data-opt"]
            modes.add(mode)
            assert mode in ("set", "remove", "insert"), (path, attrs)
            assert attrs.get("hx-sync"), f"{path}: opt form must guard double submits"
            if mode == "insert":
                tpl = attrs["data-opt-template"].lstrip("#")
                assert tpl in p.templates, f"{path}: missing template {tpl}"
                assert attrs["data-opt-into"].lstrip("#") in p.ids, f"{path}: missing insert container"
                for tag, a in p.templates[tpl]:
                    assert tag not in ("script", "style", "iframe") and "style" not in a and not any(k.startswith("on") for k in a)
                    if "data-slot" in a:
                        assert a["data-slot"] in fields, f"{path}: slot {a['data-slot']} has no form field"
                    if "data-slot-attr" in a:
                        assert a["data-slot-attr"].split(":")[1] in fields
            elif attrs.get("data-opt-target", "").startswith("closest:"):
                want = attrs["data-opt-target"][8:]
                assert any(selector_tokens_exist(p, want) and (want.lstrip(".") in a.get("class", "").split() or want == "li")
                           for a in ancestors), f"{path}: no ancestor {want}"
            else:
                sel = attrs["data-opt-target"]
                assert all(selector_tokens_exist(p, part) for part in sel.split(",")), f"{path}: target {sel} not on page"
            if mode == "set":
                assert attrs.get("data-opt-field") in fields, (path, attrs)
    assert {"set", "insert", "remove"} <= modes


async def test_known_forms_present(client):
    r = await client.get("/jobs/1")
    assert 'data-opt="set"' in r.text and 'data-opt-field="status"' in r.text
    c = (await client.get("/contacts/1")).text
    assert 'id="tpl-log-entry"' in c and 'id="log-pending"' in c and 'data-opt="insert"' in c
    assert 'data-opt-field="stage"' in c and 'data-opt-field="warmth"' in c


def test_js_uses_text_content_only():
    s = JS.read_text()
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", ".style.", "setAttribute(\"style\"", "eval("):
        assert bad not in s, bad
    assert "textContent" in s


@pytest.mark.parametrize("name", ["toast.js", "requests.js"])
def test_no_innerhtml_in_touched_js(name):
    assert "innerHTML" not in (JS.parent / name).read_text()
