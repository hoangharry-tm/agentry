#!/usr/bin/env python3
"""job-ingest: deterministic (no LLM) ingestion of Canadian software / AI-ML-data internships into career.db.

Sources: simplify (SimplifyJobs Summer2027 listings.json), canada-list (negarprh README table),
greenhouse / lever / ashby / workday (public ATS APIs for the companies in watchlist.json).
Writes ONLY through the careerdb CLI (`careerdb job add`, `careerdb company upsert`).
All fetched text is untrusted data: it is parsed, never executed; control chars stripped, lengths capped.
stdlib only. Quiet by design: stdout stays empty unless something needs attention; the summary goes to stderr.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = "job-ingest/0.1 (personal job search)"
TIMEOUT = 30
ACTOR = "job-ingest"
DEFAULT_STATE_DIR = "/home/hermes/shared/career/ingest"
SIMPLIFY_URL = ("https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/"
                ".github/scripts/listings.json")
CANADA_LIST_URL = "https://raw.githubusercontent.com/negarprh/Canadian-Tech-Internships-2027/main/README.md"
SOURCES = ["simplify", "canada-list", "greenhouse", "lever", "ashby", "workday"]
ATS_SOURCES = ["greenhouse", "lever", "ashby", "workday"]
MAX_RESPONSE = 40 * 1024 * 1024
REQ_MAX = 1500
INCLUDE_EARLY_2027 = False

# --------------------------------------------------------------------------- sanitising

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f  ​-‏‪-‮⁦-⁩﻿]")
_TAG = re.compile(r"<[^>]*>")
_WS = re.compile(r"\s+")


def clean(value, cap: int = 200) -> str:
    """One-line, control-char-free, length-capped text."""
    s = "" if value is None else str(value)
    s = _CTRL.sub(" ", s.replace("\r", " ").replace("\n", " ").replace("\t", " "))
    return _WS.sub(" ", s).strip()[:cap]


def strip_html(value, cap: int = REQ_MAX) -> str:
    s = "" if value is None else str(value)
    for _ in range(2):  # ATS APIs often return entity-escaped HTML
        s = html.unescape(s)
    s = re.sub(r"(?i)<\s*(br|/p|/li|/h\d|/div)\s*/?>", " ", s)
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", s)
    s = _TAG.sub(" ", s)
    return clean(s, cap)


def safe_url(value) -> str | None:
    u = clean(value, 1000)
    if not re.match(r"https?://", u, re.I):
        return None
    return u.replace(" ", "%20")


def iso_date(value) -> str | None:
    """epoch s / epoch ms / ISO string / 'Nov 17, 2026' -> YYYY-MM-DD."""
    if value in (None, "", 0):
        return None
    try:
        if isinstance(value, (int, float)) or re.fullmatch(r"\d{9,13}", str(value)):
            n = float(value)
            if n > 1e11:
                n /= 1000
            return dt.datetime.fromtimestamp(n, dt.timezone.utc).date().isoformat()
        s = str(value).strip()
        m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
        if m:
            return m.group(1)
        return dt.datetime.strptime(s.replace("Sept", "Sep"), "%b %d, %Y").date().isoformat()
    except (ValueError, OverflowError, OSError):
        return None


# --------------------------------------------------------------------------- scope filters

PROVINCES = r"ON|BC|QC|AB|MB|SK|NS|NB|NL|PE|PEI|YT|NT|NU"
CA_CITIES = ("toronto|vancouver|montreal|montréal|ottawa|waterloo|kitchener|calgary|edmonton|mississauga|markham|"
             "kanata|burnaby|victoria|winnipeg|halifax|quebec city|québec|hamilton|london, on|kingston|oakville|"
             "burlington|brampton|vaughan|richmond hill|laval|longueuil|gatineau|saskatoon|regina|fredericton|"
             "st\\. john's|guelph|surrey|north york|scarborough|etobicoke|concord, on|sherbrooke|cambridge, on")
_CA_RE = re.compile(rf"\bcanada\b|\bcan\b|,\s*({PROVINCES})\b|\b({PROVINCES})\s*(,|$|/)|\b({CA_CITIES})\b",
                    re.I)
_CA_STRICT_TAIL = re.compile(rf"(,\s*|\s)({PROVINCES})$|canada$|\bcan$", re.I)
_US_CITY_TRAPS = re.compile(r"\b(waterloo, ia|vancouver, wa|london, (ky|oh)|victoria, tx|kingston, (ny|pa|ma)|"
                            r"cambridge, ma|richmond, (va|ca)|burlington, (vt|ma|nc)|hamilton, (oh|nj)|"
                            r"kitchener, ?us|concord, (ca|nh|ma|nc))\b", re.I)


def is_canadian_location(loc: str) -> bool:
    loc = clean(loc, 400)
    if not loc or _US_CITY_TRAPS.search(loc):
        return False
    return bool(_CA_RE.search(loc))


def _simplify_ca_location(loc: str) -> bool:
    """Strict check for Simplify, whose US rows end in ', CA' (California) etc."""
    loc = clean(loc, 300)
    if _US_CITY_TRAPS.search(loc):
        return False
    if re.search(r"\bcanada\b|, CAN$", loc, re.I):
        return True
    last = loc.split(",")[-1].strip()
    return bool(re.fullmatch(PROVINCES, last))


INTERN_RE = re.compile(r"\b(intern|interns|internship|internships|co-?op|coop|summer student|student developer|"
                       r"new grad intern)\b", re.I)
TECH_RE = re.compile(r"\b(software|swe|sde|developer|development|web|front-?end|back-?end|full[- ]?stack|"
                     r"machine learning|ml|ai|a\.i\.|artificial intelligence|data|nlp|llm|deep learning|computer vision|"
                     r"research (scientist|engineer)|applied scientist|platform|devops|sre|cloud|mobile|ios|android|"
                     r"application|api|python|java|react|programmer|computer science|engineering|engineer)\b", re.I)
EXCLUDE_RE = re.compile(r"\b(hardware|mechanical|electrical|electronics?|firmware|asic|fpga|rtl|silicon|"
                        r"verification|manufacturing|civil|chemical|biomedical|supply chain|sales|marketing|"
                        r"account(ing|ant)?|finance|financial|audit|tax|legal|recruit(er|ing)?|human resources|"
                        r"customer success|customer support|business development|operations coordinator|"
                        r"senior|sr\.?|staff|principal|lead|manager|director|phd|ph\.d|postdoc|data entry|"
                        r"graphic|ux researcher|content|writer|buyer|procurement|warehouse|technician|"
                        r"network engineer|rf |antenna|photonic|optical|semiconductor|quantitative|quant|trader|hvp|"
                        r"business (operations )?analyst|energy analyst|market insights|analyst . market|"
                        r"manufacturing excellence|safety methodologies|industrialization|banking|commercial|rotational)\b", re.I)
# "engineer" alone is only accepted if not qualified by an excluded discipline (handled by EXCLUDE_RE above).


def title_in_scope(title: str) -> bool:
    t = clean(title, 300)
    if not INTERN_RE.search(t):
        return False
    if EXCLUDE_RE.search(t):
        return False
    return bool(TECH_RE.search(t))


def terms_ok(terms) -> tuple[bool, str | None]:
    """Keep 2027 terms and N/A / missing; drop terms clearly past (<=2026) or too far (2028+)."""
    if not terms:
        return True, None
    t27 = [t for t in terms if re.search(r"\b2027\b", str(t))]
    if t27:
        if not INCLUDE_EARLY_2027 and all(str(t).split()[0] in ("Winter", "Spring") for t in t27):
            return False, None  # Jan-Apr 2027 starts: too early for a May 2027 start (see --include-early-2027)
        order = {"Summer": 0, "Fall": 1, "Spring": 2, "Winter": 3}
        t27.sort(key=lambda t: order.get(str(t).split()[0], 9))
        return True, clean(", ".join(t27), 100)
    if any(str(t).strip().upper() == "N/A" for t in terms):
        return True, None
    return False, None


def season_from_title(title: str) -> str | None:
    m = re.search(r"\b(Summer|Fall|Winter|Spring)\s+2027\b", title, re.I)
    return f"{m.group(1).title()} 2027" if m else None


def early_term_title(title: str) -> bool:
    """Title names only a Winter/Spring 2027 term and early starts are not wanted."""
    return (not INCLUDE_EARLY_2027 and bool(re.search(r"\b(Winter|Spring)\s+2027\b", title))
            and not re.search(r"\b(Summer|Fall)\s+2027\b", title))


def bad_year_in_title(title: str) -> bool:
    return bool(re.search(r"\b(20(1\d|2[0-6]|2[89]))\b", title)) and not re.search(r"\b2027\b", title)


# --------------------------------------------------------------------------- HTTP (urllib, curl fallback)

class BotChallenge(Exception):
    """The site answered with a bot-protection challenge (e.g. Cloudflare `cf-mitigated: challenge`),
    typically because the request comes from a datacenter IP. Not a bug on our side and not something to
    work around: counted as `blocked`, logged, but not escalated as a failure."""


class FetchError(Exception):
    pass


def _curl(url: str, data: bytes | None, headers: dict) -> tuple[int, dict, bytes]:
    curl = shutil.which("curl")
    if not curl:
        raise FetchError("curl not available for TLS fallback")
    with tempfile.TemporaryDirectory(prefix="ji-") as d:
        hdr, body = Path(d, "h"), Path(d, "b")
        cmd = [curl, "-sS", "-m", str(TIMEOUT), "-A", UA, "-D", str(hdr), "-o", str(body), "-w", "%{http_code}"]
        for k, v in headers.items():
            cmd += ["-H", f"{k}: {v}"]
        if data is not None:
            cmd += ["--data-binary", "@-"]
        cmd.append(url)
        r = subprocess.run(cmd, input=data, capture_output=True, timeout=TIMEOUT + 10)
        if r.returncode != 0:
            raise FetchError(r.stderr.decode("utf-8", "replace")[:200].strip() or f"curl exit {r.returncode}")
        code = int(r.stdout.decode().strip() or 0)
        hdrs = {}
        for line in hdr.read_text("utf-8", "replace").splitlines():
            if ":" in line:
                k, _, v = line.partition(":")
                hdrs[k.strip().lower()] = v.strip()
        return code, hdrs, (body.read_bytes()[:MAX_RESPONSE] if body.exists() else b"")


def http(url: str, *, data: bytes | None = None, headers: dict | None = None) -> tuple[int, dict, bytes]:
    """Returns (status, lowercase headers, body). 304 is returned, not raised. Other 4xx/5xx raise FetchError."""
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    h.update(headers or {})
    if os.environ.get("JOB_INGEST_FETCHER") == "curl":
        code, hdrs, body = _curl(url, data, h)
    else:
        req = urllib.request.Request(url, data=data, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                code, hdrs, body = r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(MAX_RESPONSE)
        except urllib.error.HTTPError as e:
            code, hdrs, body = e.code, {k.lower(): v for k, v in e.headers.items()}, b""
        except (ssl.SSLError, urllib.error.URLError) as e:
            if isinstance(e, urllib.error.URLError) and not isinstance(e.reason, ssl.SSLError):
                raise FetchError(f"{url}: {e.reason}") from None
            code, hdrs, body = _curl(url, data, h)  # TLS trouble (seen on macOS python): fall back to curl
        except (TimeoutError, OSError) as e:
            raise FetchError(f"{url}: {e}") from None
    if code != 304 and not 200 <= code < 300:
        if hdrs.get("cf-mitigated", "").lower() == "challenge":
            raise BotChallenge(f"{url}: HTTP {code} bot challenge (cf-mitigated)")
        raise FetchError(f"{url}: HTTP {code}")
    return code, hdrs, body


def fetch_json(url: str, *, data: dict | None = None):
    body = json.dumps(data).encode() if data is not None else None
    hdrs = {"Content-Type": "application/json"} if data is not None else {}
    _, _, raw = http(url, data=body, headers=hdrs)
    try:
        return json.loads(raw)
    except ValueError:
        raise FetchError(f"{url}: not valid JSON") from None


# --------------------------------------------------------------------------- candidates

def candidate(company, title, url, **kw) -> dict | None:
    """Normalise one job; returns None if it fails basic validity."""
    company, title, url = clean(company, 120), clean(title, 200), safe_url(url)
    if not (company and title and url):
        return None
    c = {"company": company, "title": title, "url": url}
    for k, cap in (("location", 200), ("source", 40), ("ats_job_id", 120), ("season", 100)):
        v = clean(kw.get(k), cap)
        if v:
            c[k] = v
    for k in ("posted_at", "deadline"):
        if kw.get(k):
            c[k] = kw[k]
    if kw.get("remote") in ("remote", "hybrid", "onsite"):
        c["remote"] = kw["remote"]
    if kw.get("requirements"):
        c["requirements"] = clean(kw["requirements"], REQ_MAX)
    if kw.get("company_meta"):
        c["company_meta"] = kw["company_meta"]
    return c


# ----- simplify

def parse_simplify(listings) -> list[dict]:
    out = []
    if not isinstance(listings, list):
        raise FetchError("simplify: expected a JSON list")
    for x in listings:
        if not isinstance(x, dict) or not (x.get("active") and x.get("is_visible")):
            continue
        if clean(x.get("category")) not in ("Software", "AI/ML/Data", "Software Engineering",
                                            "Data Science, AI & Machine Learning"):
            continue
        locs = [clean(l, 150) for l in (x.get("locations") or []) if isinstance(l, str)]
        ca = [re.sub(r",\s*(Canada|CAN)$", "", l) for l in locs if _simplify_ca_location(l)]
        if not ca:
            continue
        ok, season = terms_ok(x.get("terms"))
        if not ok or EXCLUDE_RE.search(clean(x.get("title"), 300)) or bad_year_in_title(clean(x.get("title"), 300)):
            continue
        reqs = []
        if x.get("degrees"):
            reqs.append("Degrees: " + ", ".join(clean(d, 40) for d in x["degrees"][:5]))
        if x.get("sponsorship"):
            reqs.append("Sponsorship: " + clean(x["sponsorship"], 60))
        if x.get("terms"):
            reqs.append("Terms: " + ", ".join(clean(t, 30) for t in x["terms"][:6]))
        c = candidate(x.get("company_name"), x.get("title"), x.get("url"), location="; ".join(ca[:4]),
                      source="simplify", season=season, posted_at=iso_date(x.get("date_posted")),
                      remote="remote" if any(l.lower().startswith("remote") for l in ca) else None,
                      requirements="; ".join(reqs))
        if c:
            out.append(c)
    return out


# ----- canada-list

_LINK_MD = re.compile(r"\]\((https?://[^)\s]+)\)")
_LINK_HTML = re.compile(r"""href=["'](https?://[^"']+)["']""", re.I)
_IMG_HOST = re.compile(r"https?://(img\.shields\.io|shields\.io|badgen\.net)/", re.I)


def apply_link(cell: str) -> str | None:
    """First non-badge link in an Apply cell: `[![Apply](badge-url)](real-url)`, `[Apply](url)` or <a href>."""
    for m in [*_LINK_MD.finditer(cell), *_LINK_HTML.finditer(cell)]:
        if not _IMG_HOST.match(m.group(1)):
            return m.group(1)
    return None


def _split_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def parse_canada_list(md: str) -> list[dict]:
    rows = []  # (company, role, location, apply_cell, date)
    if re.search(r"<tr\b", md, re.I):
        for tr in re.findall(r"(?is)<tr\b.*?</tr>", md):
            cells = re.findall(r"(?is)<t[dh]\b[^>]*>(.*?)</t[dh]>", tr)
            if len(cells) >= 4 and not re.search(r"(?i)<th", tr):
                rows.append(cells[:5] + [""] * (5 - len(cells[:5])))
    for line in md.splitlines():
        if "|" not in line or not line.strip().startswith("|") or re.fullmatch(r"[\s|:\-]+", line):
            continue
        cells = _split_row(line)
        if len(cells) >= 4 and cells[0].lower() != "company":
            rows.append(cells[:5] + [""] * (5 - len(cells[:5])))
    out, prev = [], ""
    for company, role, loc, apply_cell, date in rows:
        company = strip_html(company, 120).replace("**", "").strip()
        if company in ("↳", "", "-"):
            company = prev
        else:
            prev = company
        link = apply_link(apply_cell)
        if not link:  # includes "Closed🔒" rows
            continue
        role = strip_html(role, 200)
        loc = strip_html(loc, 200)
        if not company or not role or not title_in_scope(role) or bad_year_in_title(role):
            continue
        if early_term_title(role):
            continue
        if not is_canadian_location(loc) and not re.search(r"remote", loc, re.I):
            continue
        c = candidate(company, role, link, location=loc, source="canada-list",
                      season=season_from_title(role) or "2027", posted_at=iso_date(strip_html(date, 40)),
                      remote="remote" if re.search(r"remote", loc, re.I) else None)
        if c:
            out.append(c)
    return out


# ----- ATS adapters. Each returns (candidates, total_jobs_seen).

def ca_part(loc: str) -> str:
    """Keep only the Canadian entries of a multi-location string ('A; B; Vancouver, Canada' -> 'Vancouver, Canada')."""
    parts = [p.strip() for p in re.split(r";|\s/\s", loc) if p.strip()]
    ca = [p for p in parts if is_canadian_location(p)]
    return "; ".join(ca) if ca else loc


def _ats_filter(company, title, loc) -> bool:
    return (title_in_scope(title) and not bad_year_in_title(title) and not early_term_title(title)
            and is_canadian_location(loc or ""))


def ats_greenhouse(entry) -> tuple[list[dict], int]:
    slug = entry["slug"]
    data = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(slug)}/jobs?content=true")
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise FetchError(f"greenhouse/{slug}: unexpected shape")
    out = []
    for j in jobs:
        loc = (j.get("location") or {}).get("name", "") if isinstance(j.get("location"), dict) else ""
        if not _ats_filter(entry["name"], j.get("title", ""), loc):
            continue
        c = candidate(entry["name"], j.get("title"), j.get("absolute_url"), location=ca_part(loc), source="greenhouse",
                      ats_job_id=j.get("id"), posted_at=iso_date(j.get("first_published") or j.get("updated_at")),
                      season=season_from_title(clean(j.get("title"))), requirements=strip_html(j.get("content")),
                      remote="remote" if re.search(r"remote", loc, re.I) else None)
        if c:
            out.append(c)
    return out, len(jobs)


def ats_lever(entry) -> tuple[list[dict], int]:
    slug = entry["slug"]
    jobs = fetch_json(f"https://api.lever.co/v0/postings/{urllib.parse.quote(slug)}?mode=json")
    if not isinstance(jobs, list):
        raise FetchError(f"lever/{slug}: unexpected shape")
    out = []
    for j in jobs:
        cats = j.get("categories") if isinstance(j.get("categories"), dict) else {}
        loc = clean(cats.get("location"), 200)
        locs = cats.get("allLocations")
        if isinstance(locs, list) and locs:
            loc = "; ".join(clean(l, 80) for l in locs[:4])
        if not _ats_filter(entry["name"], j.get("text", ""), loc):
            continue
        wt = clean(j.get("workplaceType")).lower()
        c = candidate(entry["name"], j.get("text"), j.get("hostedUrl"), location=ca_part(loc), source="lever",
                      ats_job_id=j.get("id"), posted_at=iso_date(j.get("createdAt")),
                      season=season_from_title(clean(j.get("text"))),
                      requirements=strip_html(j.get("descriptionPlain") or j.get("description")),
                      remote=wt if wt in ("remote", "hybrid", "onsite") else None)
        if c:
            out.append(c)
    return out, len(jobs)


def ats_ashby(entry) -> tuple[list[dict], int]:
    slug = entry["slug"]
    data = fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(slug)}")
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, list):
        raise FetchError(f"ashby/{slug}: unexpected shape")
    out = []
    for j in jobs:
        if j.get("isListed") is False:
            continue
        locs = [clean(j.get("location"), 100)] + [clean(l.get("location") if isinstance(l, dict) else l, 100)
                                                  for l in (j.get("secondaryLocations") or [])]
        country = ""
        addr = j.get("address")
        if isinstance(addr, dict) and isinstance(addr.get("postalAddress"), dict):
            country = clean(addr["postalAddress"].get("addressCountry"), 60)
        loc = "; ".join(l for l in locs if l)
        if country and country.lower() in ("canada", "ca") and "canada" not in loc.lower():
            loc = f"{loc}, Canada" if loc else "Canada"
        if not _ats_filter(entry["name"], j.get("title", ""), loc):
            continue
        c = candidate(entry["name"], j.get("title"), j.get("jobUrl") or j.get("applyUrl"), location=ca_part(loc),
                      source="ashby", ats_job_id=j.get("id"), posted_at=iso_date(j.get("publishedAt")),
                      season=season_from_title(clean(j.get("title"))),
                      requirements=strip_html(j.get("descriptionPlain") or j.get("descriptionHtml")),
                      remote="remote" if j.get("isRemote") else None)
        if c:
            out.append(c)
    return out, len(jobs)


WORKDAY_DETAIL_CAP = 15  # per company per run, for rows whose list entry only says "N Locations"


def ats_workday(entry) -> tuple[list[dict], int]:
    tenant, wd, site = entry["tenant"], entry["wd"], entry["site"]
    base = f"https://{tenant}.{wd}.myworkdayjobs.com"
    api = f"{base}/wday/cxs/{tenant}/{site}"
    seen, out, detail_calls, offset, total = 0, [], 0, 0, 0
    while offset < 60:  # at most 3 pages of 20 per company
        data = fetch_json(f"{api}/jobs", data={"limit": 20, "offset": offset, "searchText": "intern"})
        posts = data.get("jobPostings") if isinstance(data, dict) else None
        if not isinstance(posts, list):
            raise FetchError(f"workday/{tenant}: unexpected shape")
        seen += len(posts)
        for p in posts:
            title, path = clean(p.get("title"), 200), clean(p.get("externalPath"), 300)
            if not title or not path.startswith("/") or not title_in_scope(title) or bad_year_in_title(title) or early_term_title(title):
                continue
            loc = clean(p.get("locationsText"), 200)
            reqs, posted = "", None
            if not is_canadian_location(loc):
                if re.fullmatch(r"\d+ Locations?", loc) and detail_calls < WORKDAY_DETAIL_CAP:
                    detail_calls += 1
                    time.sleep(0.5)
                    try:
                        info = fetch_json(f"{api}{urllib.parse.quote(path)}").get("jobPostingInfo", {})
                    except (FetchError, BotChallenge):
                        continue
                    locs = [clean(info.get("location"), 100)] + [clean(l, 100) for l in info.get("additionalLocations") or []]
                    cty = clean((info.get("country") or {}).get("descriptor") if isinstance(info.get("country"), dict) else "", 40)
                    full = "; ".join(l for l in locs if l)
                    if cty.lower() == "canada" and "canada" not in full.lower():
                        full += ", Canada"
                    if not is_canadian_location(full):
                        continue
                    loc, reqs, posted = full, strip_html(info.get("jobDescription")), iso_date(info.get("startDate"))
                else:
                    continue
            m = re.search(r"_((?:R_|JR|J)?\d+(?:-\d+)?)$", path.rstrip("/"))
            tail = m.group(1) if m else path.rstrip("/").rsplit("/", 1)[-1]
            c = candidate(entry["name"], title, f"{base}/en-US/{site}{path}", location=loc, source="workday",
                          ats_job_id=f"{tenant}:{tail}", posted_at=posted, requirements=reqs,
                          season=season_from_title(title),
                          remote="remote" if re.search(r"remote", loc, re.I) else None)
            if c:
                out.append(c)
        if offset == 0:  # Workday reports `total` on the first page only
            total = data.get("total") if isinstance(data.get("total"), int) else 0
        offset += 20
        if offset >= total or not posts:
            break
        time.sleep(0.5)
    return out, seen


ADAPTERS = {"greenhouse": ats_greenhouse, "lever": ats_lever, "ashby": ats_ashby, "workday": ats_workday}


def company_meta(entry) -> dict:
    t = entry["ats"]
    if t == "workday":
        slug = f"{entry['tenant']}.{entry['wd']}/{entry['site']}"
    else:
        slug = entry["slug"]
    meta = {"ats_type": t, "ats_slug": slug}
    if entry.get("careers_url"):
        meta["careers_url"] = entry["careers_url"]
    return meta


# --------------------------------------------------------------------------- state

def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class State:
    def __init__(self, directory: Path):
        self.path = directory / "state.json"
        self.data = {"http": {}, "runs": {}}
        try:
            loaded = json.loads(self.path.read_text("utf-8"))
            if isinstance(loaded, dict):
                self.data.update({k: loaded.get(k, {}) for k in ("http", "runs")})
        except (OSError, ValueError):
            pass

    def conditional_headers(self, url: str) -> dict:
        e = self.data["http"].get(url, {})
        h = {}
        if e.get("etag"):
            h["If-None-Match"] = e["etag"]
        if e.get("last_modified"):
            h["If-Modified-Since"] = e["last_modified"]
        return h

    def remember(self, url: str, hdrs: dict) -> None:
        self.data["http"][url] = {"etag": hdrs.get("etag", ""), "last_modified": hdrs.get("last-modified", "")}

    def mark_run(self, source: str, stats: dict) -> None:
        self.data["runs"][source] = {"at": now_iso(), **stats}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o660)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)


# --------------------------------------------------------------------------- careerdb writer

def find_careerdb() -> list[str]:
    env = os.environ.get("CAREERDB_BIN")
    if env:
        return env.split()
    found = shutil.which("careerdb")
    if found:
        return [found]
    sibling = HERE.parent / "careerdb" / "careerdb.py"
    if sibling.exists():
        return [sys.executable, str(sibling)]
    raise SystemExit("job-ingest: careerdb not found (set CAREERDB_BIN)")


class Writer:
    def __init__(self, db_dir: str | None, dry: bool):
        self.base = find_careerdb()
        self.tail = ["--dir", db_dir] if db_dir else []  # --dir is a per-command flag in careerdb
        self.dry = dry
        self.companies_done: set[str] = set()
        self.errors: list[str] = []

    def _run(self, args: list[str]) -> dict | None:
        r = subprocess.run([*self.base, *args, "--json", "--actor", ACTOR, *self.tail], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            self.errors.append((r.stderr or r.stdout).strip().splitlines()[-1][:200] if (r.stderr or r.stdout).strip() else "careerdb failed")
            return None
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {}

    def company(self, name: str, meta: dict) -> None:
        if self.dry or not meta or name in self.companies_done:
            return
        self.companies_done.add(name)
        args = ["company", "upsert", f"--name={name}"]
        args += [f"--{k.replace('_', '-')}={v}" for k, v in meta.items()]
        self._run(args)

    def add(self, c: dict) -> str:
        """Returns 'new', 'dup', or 'error'."""
        if self.dry:
            return "new"
        if c.get("company_meta"):
            self.company(c["company"], c["company_meta"])
        args = ["job", "add", f"--company={c['company']}", f"--title={c['title']}", f"--url={c['url']}"]
        for k in ("location", "remote", "source", "ats_job_id", "posted_at", "deadline", "season", "requirements"):
            if c.get(k):
                args.append(f"--{k.replace('_', '-')}={c[k]}")
        res = self._run(args)
        if res is None:
            return "error"
        return "dup" if res.get("duplicate") else "new"


# --------------------------------------------------------------------------- orchestration

def log(msg: str) -> None:
    print(f"job-ingest: {msg}", file=sys.stderr)


def fetch_cached(url: str, state: State, force: bool) -> bytes | None:
    """None = 304 not modified."""
    hdrs = {} if force else state.conditional_headers(url)
    code, rh, body = http(url, headers=hdrs)
    if code == 304:
        return None
    state.remember(url, rh)
    return body


def gather(source: str, args, state: State, watch: list[dict]) -> tuple[list[dict], dict, list[str]]:
    """Returns (candidates, stats, problems)."""
    problems: list[str] = []
    if source == "simplify":
        url = args.simplify_file or SIMPLIFY_URL
        if args.simplify_file:
            body = Path(url).read_bytes()
        else:
            body = fetch_cached(url, state, args.force)
        if body is None:
            return [], {"unchanged": True}, problems
        return parse_simplify(json.loads(body)), {}, problems
    if source == "canada-list":
        url = args.canada_file or CANADA_LIST_URL
        body = Path(url).read_bytes() if args.canada_file else fetch_cached(url, state, args.force)
        if body is None:
            return [], {"unchanged": True}, problems
        return parse_canada_list(body.decode("utf-8", "replace")), {}, problems
    # ATS source
    cands, tried, failed, blocked, seen = [], 0, 0, 0, 0
    entries = [e for e in watch if e.get("ats") == source and not e.get("disabled")]
    if args.company:
        entries = [e for e in entries if e["name"].lower() == args.company.lower()]
    for i, e in enumerate(entries):
        if i:
            time.sleep(args.delay)
        tried += 1
        try:
            cs, n = ADAPTERS[source](e)
        except BotChallenge:
            blocked += 1
            continue
        except (FetchError, KeyError, ValueError, TypeError) as ex:
            failed += 1
            problems.append(f"{source}/{e.get('name')}: {clean(ex, 120)}")
            continue
        seen += n
        meta = company_meta(e)
        for c in cs:
            c["company_meta"] = meta
        cands.extend(cs)
    stats = {"companies": tried, "failed": failed, "jobs_seen": seen}
    if blocked:
        stats["blocked"] = blocked   # bot-challenged (datacenter IP); logged, not escalated
    return cands, stats, problems


EXPORT_FORMAT = "job-ingest-candidates/v1"
IMPORT_MAX_BYTES = 2 * 1024 * 1024
IMPORT_MAX_CANDIDATES = 1000
IMPORT_MAX_PROBLEMS = 20
META_KEYS = ("ats_type", "ats_slug", "careers_url")   # exactly what company_meta() can produce
STAT_KEYS = ("companies", "failed", "jobs_seen", "blocked")


class Run:
    """Everything the write/summary step shares between local gathering and --import-candidates."""

    def __init__(self, args, writer: Writer | None, state: State):
        self.args, self.writer, self.state = args, writer, state
        self.attention: list[str] = []
        self.seen_urls: set[str] = set()

    def ingest(self, label: str, cands: list[dict], stats: dict, problems: list[str]) -> None:
        args, writer = self.args, self.writer
        uniq = []
        for c in cands:
            if c["url"] not in self.seen_urls:
                self.seen_urls.add(c["url"])
                uniq.append(c)
        new = dup = err = 0
        for c in uniq:
            if args.dry_run:
                new += 1
                if args.verbose:
                    log(f"  would add [{label}] {c['company']} | {c['title']} | {c.get('location', '')} | {c['url']}")
                continue
            r = writer.add(c)
            new, dup, err = new + (r == "new"), dup + (r == "dup"), err + (r == "error")
        summary = {"parsed": len(cands), "candidates": len(uniq), **({"would_add": new} if args.dry_run else {"new": new, "dup": dup, "errors": err}), **stats}
        log(f"{label}: " + " ".join(f"{k}={v}" for k, v in summary.items()))
        if not args.dry_run:
            self.state.mark_run(label, summary)
        if problems:
            for p in problems:
                log(f"  problem: {p}")
            reachable = stats.get("companies", 0) - stats.get("blocked", 0)
            if reachable and stats.get("failed", 0) * 2 > reachable:
                self.attention.append(f"{label}: {stats['failed']}/{stats['companies']} watchlist entries failed: "
                                      + "; ".join(problems[:6]))
        if err:
            self.attention.append(f"{label}: {err} careerdb errors: {writer.errors[-1] if writer.errors else ''}")

    def finish(self) -> int:
        if not self.args.dry_run:
            try:
                self.state.save()
            except OSError as e:
                self.attention.append(f"cannot save state in {self.args.state_dir}: {e}")
        if self.attention:
            print("job-ingest needs attention:\n" + "\n".join("- " + a for a in self.attention))
            return 1
        return 0


def sanitize_meta(raw) -> dict | None:
    """Untrusted company_meta -> only the keys company_meta() produces, capped strings."""
    if not isinstance(raw, dict):
        return None
    meta = {}
    t = raw.get("ats_type")
    if isinstance(t, str) and t in ATS_SOURCES:
        meta["ats_type"] = t
    if isinstance(raw.get("ats_slug"), str) and clean(raw["ats_slug"], 200):
        meta["ats_slug"] = clean(raw["ats_slug"], 200)
    if isinstance(raw.get("careers_url"), str) and safe_url(raw["careers_url"]):
        meta["careers_url"] = safe_url(raw["careers_url"])[:500]
    return meta or None


def sanitize_candidate(raw, source: str) -> dict | None:
    """Untrusted candidate -> re-normalised through candidate(); None if invalid. Unknown fields are ignored."""
    if not isinstance(raw, dict):
        return None

    def txt(k):
        v = raw.get(k)
        return v if isinstance(v, str) else None
    try:
        return candidate(txt("company"), txt("title"), txt("url"), location=txt("location"), source=source,
                         ats_job_id=txt("ats_job_id"), season=txt("season"), requirements=txt("requirements"),
                         posted_at=iso_date(txt("posted_at")) if txt("posted_at") else None,
                         deadline=iso_date(txt("deadline")) if txt("deadline") else None,
                         remote=txt("remote"), company_meta=sanitize_meta(raw.get("company_meta")))
    except (ValueError, TypeError, OverflowError):
        return None


def read_untrusted(path: str) -> bytes:
    limit = IMPORT_MAX_BYTES
    if path == "-":
        data = sys.stdin.buffer.read(limit + 1)
    else:
        with open(path, "rb") as f:
            data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"input larger than {limit} bytes")
    return data


def parse_import(data: bytes) -> dict[str, tuple[list[dict], dict, list[str], int]]:
    """Returns {source: (candidates, stats, problems, dropped)}. Raises ValueError on a structurally bad document."""
    try:
        doc = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("not valid UTF-8 JSON") from None
    if not isinstance(doc, dict) or doc.get("format") != EXPORT_FORMAT:
        raise ValueError(f"unsupported format (want {EXPORT_FORMAT})")
    srcs, raw_cands = doc.get("sources"), doc.get("candidates")
    if not isinstance(srcs, dict) or not srcs or not isinstance(raw_cands, list):
        raise ValueError("missing sources/candidates")
    bad = [k for k in srcs if k not in ATS_SOURCES]
    if bad:
        raise ValueError(f"source not allowed: {clean(bad[0], 40)}")
    if len(raw_cands) > IMPORT_MAX_CANDIDATES:
        raise ValueError(f"more than {IMPORT_MAX_CANDIDATES} candidates")
    raw_problems = doc.get("problems")
    problems = [clean(p, 200) for p in (raw_problems if isinstance(raw_problems, list) else [])[:IMPORT_MAX_PROBLEMS]
                if isinstance(p, str)]
    out = {}
    for src, st in srcs.items():
        stats = {k: st[k] for k in STAT_KEYS if isinstance(st, dict) and type(st.get(k)) is int and 0 <= st[k] < 10**6}
        out[src] = ([], stats, [p for p in problems if p.startswith(f"{src}/")], 0)
    for raw in raw_cands:
        src = raw.get("source") if isinstance(raw, dict) else None
        src = src if isinstance(src, str) else None
        c = sanitize_candidate(raw, src) if src in out else None
        if c:
            out[src][0].append(c)
        elif src in out:
            out[src] = (out[src][0], out[src][1], out[src][2], out[src][3] + 1)
        # candidates with an unknown source are dropped silently
    return out


def run_import(args) -> int:
    run = Run(args, Writer(args.db, args.dry_run), State(Path(args.state_dir)))
    try:
        parsed = parse_import(read_untrusted(args.import_candidates))
    except (OSError, ValueError) as e:
        print(f"job-ingest needs attention:\n- import rejected: {clean(e, 200)}")
        log(f"import rejected: {clean(e, 200)}")
        return 1
    for src, (cands, stats, problems, dropped) in parsed.items():
        if dropped:
            log(f"{src}(import): dropped {dropped} invalid candidate(s)")
        run.ingest(f"{src}(import)", cands, stats, problems)
    return run.finish()


def run_export(args, sources: list[str], watch: list[dict]) -> int:
    state = State(Path(args.state_dir))   # read-only here: never saved
    doc = {"format": EXPORT_FORMAT, "generated_at": now_iso(),
           "sources": {}, "problems": [], "candidates": []}
    failed_sources = 0
    for source in sources:
        try:
            cands, stats, problems = gather(source, args, state, watch)
        except (FetchError, BotChallenge, OSError, ValueError) as e:
            failed_sources += 1
            log(f"{source}: FAILED {clean(e, 200)}")
            doc["problems"].append(f"{source}/: fetch/parse failed: {clean(e, 200)}")
            continue
        log(f"{source}: export parsed={len(cands)} " + " ".join(f"{k}={v}" for k, v in stats.items()))
        doc["sources"][source] = stats
        doc["problems"] += problems
        doc["candidates"] += cands
    payload = json.dumps(doc, indent=1, sort_keys=True)
    if args.export_candidates == "-":
        sys.stdout.write(payload + "\n")
        sys.stdout.flush()
    else:
        fd = os.open(args.export_candidates, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(payload + "\n")
    if sources and failed_sources == len(sources):
        log("every selected source failed")
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source", action="append", choices=SOURCES + ["ats", "all"],
                    help="repeatable; 'ats' = all four ATS sources; default all")
    ap.add_argument("--dry-run", action="store_true", help="print what would be inserted; write nothing")
    ap.add_argument("--db", help="careerdb directory override (careerdb --dir); default /home/hermes/shared/career/db")
    ap.add_argument("--state-dir", default=os.environ.get("JOB_INGEST_STATE_DIR", DEFAULT_STATE_DIR))
    ap.add_argument("--watchlist", default=str(HERE / "watchlist.json"))
    ap.add_argument("--company", help="only this watchlist company (ATS sources)")
    ap.add_argument("--force", action="store_true", help="ignore ETag/Last-Modified state")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between ATS companies (default 1)")
    ap.add_argument("--simplify-file", help="read Simplify listings.json from this file (tests)")
    ap.add_argument("--canada-file", help="read canada-list README from this file (tests)")
    ap.add_argument("--include-early-2027", action="store_true",
                    help="keep postings whose only 2027 terms are Winter/Spring (default: drop, target start is May 2027)")
    ap.add_argument("--verbose", "-v", action="store_true", help="with --dry-run also list every candidate (stderr)")
    ap.add_argument("--export-candidates", metavar="FILE|-",
                    help="gather the selected sources but write one JSON document of candidates instead of touching careerdb/state")
    ap.add_argument("--import-candidates", metavar="FILE|-",
                    help="read an --export-candidates document (untrusted), re-validate it and write it through careerdb")
    args = ap.parse_args(argv)
    global INCLUDE_EARLY_2027
    INCLUDE_EARLY_2027 = args.include_early_2027
    if args.export_candidates and args.import_candidates:
        ap.error("--export-candidates and --import-candidates are mutually exclusive")
    if args.import_candidates:
        return run_import(args)

    wanted = args.source or ["all"]
    sources: list[str] = []
    for s in wanted:
        sources += SOURCES if s == "all" else ATS_SOURCES if s == "ats" else [s]
    sources = [s for s in SOURCES if s in sources]

    watch = []
    if any(s in ATS_SOURCES for s in sources):
        try:
            watch = json.loads(Path(args.watchlist).read_text("utf-8")).get("companies", [])
        except (OSError, ValueError) as e:
            print(f"job-ingest: cannot read watchlist {args.watchlist}: {e}")
            return 1
    if args.export_candidates:
        return run_export(args, sources, watch)

    run = Run(args, Writer(args.db, args.dry_run), State(Path(args.state_dir)))
    for source in sources:
        try:
            cands, stats, problems = gather(source, args, run.state, watch)
        except (FetchError, BotChallenge, OSError, ValueError) as e:
            run.attention.append(f"{source}: fetch/parse failed: {clean(e, 200)}")
            log(f"{source}: FAILED {clean(e, 200)}")
            continue
        run.ingest(source, cands, stats, problems)
    return run.finish()


if __name__ == "__main__":
    sys.exit(main())
