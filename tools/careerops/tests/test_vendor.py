import hashlib
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "src" / "careerops" / "static"
VENDOR = STATIC / "vendor"
DOCS = {"SHA256SUMS", "VENDOR.md"}


def _listed() -> dict[str, str]:
    out = {}
    for line in (VENDOR / "SHA256SUMS").read_text().splitlines():
        if line.strip():
            digest, name = line.split(None, 1)
            out[name.strip().lstrip("*")] = digest
    return out


def test_vendor_checksums():
    listed = _listed()
    assert len(listed) >= 2
    for name, digest in listed.items():
        assert hashlib.sha256((VENDOR / name).read_bytes()).hexdigest() == digest, name


def test_every_vendored_file_is_listed():
    files = {p.relative_to(VENDOR).as_posix() for p in VENDOR.rglob("*") if p.is_file() and p.name not in DOCS}
    assert files == set(_listed()), "static/vendor and SHA256SUMS must list exactly the same files"


def test_vendor_md_documents_each_file():
    doc = (VENDOR / "VENDOR.md").read_text()
    for name, digest in _listed().items():
        if name in ("htmx.min.js", "sse.js"):
            continue  # predate the provenance record
        assert name in doc and digest in doc, f"VENDOR.md must record {name} with its sha256"


def test_no_eval_in_scripts():
    files = [p for p in list(VENDOR.rglob("*.js")) + list((STATIC / "js").rglob("*.js")) + [STATIC / "theme-boot.js"]]
    assert any("vendor" in str(p) for p in files) and any("/js/" in str(p) for p in files)
    for p in files:
        if p.name == "htmx.min.js":
            continue  # upstream htmx keeps eval() paths for hx-on/hx-vals js:, disabled by htmx-config allowEval:false (see test_csp)
        src = p.read_text()
        for bad in ("eval(", "new Function", "document.write("):
            assert bad not in src, f"{p.name} contains {bad}"
        assert "importmap" not in src
