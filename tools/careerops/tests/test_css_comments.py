"""A `*/` inside a CSS comment (e.g. "--space-*/--gap-*") closes it early and the browser silently drops the next rule."""
import re
from pathlib import Path

CSS = Path(__file__).resolve().parents[1] / "src" / "careerops" / "static" / "css"


def test_css_comments_balanced():
    bad = []
    for p in sorted(CSS.rglob("*.css")):
        s = re.sub(r'"[^"\n]*"|\'[^\'\n]*\'', "", p.read_text())
        outside = re.sub(r"/\*.*?\*/", "", s, flags=re.S)  # what the browser parses as CSS
        if "*/" in outside or "/*" in outside:
            bad.append(p.name)
    assert not bad, f"unbalanced /* */ in {bad}"
