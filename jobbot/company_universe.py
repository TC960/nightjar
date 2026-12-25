"""A company universe beyond VC portfolios, and which ATS each company hires on.

Why
---
Board slugs came from two places: job URLs in community feeds (Simplify et
al., `board_discovery`) and VC / accelerator portfolios
(`portfolio_discovery`). Both skew to startups and to companies that already
post where the feeds look. Established companies — and above all the ones
that demonstrably sponsor H-1B for software / data / ML roles — were
under-covered.

Sources (see docs/company-universe.md)
--------------------------------------
  dol_lca     DOL OFLC LCA disclosure data, certified H-1B LCAs in tech SOC
              codes (`jobbot.lca`). Employers with >= MIN_LCA filings. This is
              the sponsorship evidence as well as the list.
  sp500       S&P 500 constituents (Wikipedia, snapshot in company_lists.json)
  curated     hand list of big tech, large tech, fintech, banks and quant
              firms with their domains (company_lists.json)
  uscis       USCIS H-1B petition approvals FY2021-23 (jobbot/data_h1b.json),
              attached as a second count, not a source of companies

Detection, per company, cheapest first; every request goes through `_http`
(≤3 concurrent per host, jitter, 429 back-off, refused under a test runner):
  1. feed     the company's own postings in the local feeds (data/simplify_*,
              ambicuity, zshah) name its ATS host outright
  2. api      Greenhouse / Ashby / Lever public APIs, slug candidates from the
              name and domain, accepted only when the board identifies as
              the company (portfolio_discovery's validation rules)
  3. careers  the company's careers page (domain from the curated list or the
              LCA point-of-contact email) scanned for ATS links; a Workday
              site found there is confirmed through its public CXS endpoint

Outputs (versioned, under jobbot/, because data/ is gitignored):
  jobbot/company_universe.json      every company, sources, LCA counts, ATS
  jobbot/universe_slugs.json        {"gh","lv","as": [...]} — board_discovery
                                    merges these into the nightly crawl
  jobbot/workday_tenants.json       Workday sites found here are merged into
                                    the direct Workday discovery's registry
                                    (workday_source.add_tenants; existing
                                    entries are never changed)

Run it:
  .venv/bin/python -m jobbot.lca LCA_Disclosure_Data_FY2026_Q3.xlsx --out data/lca_FY2026Q3.json --label FY2026Q3
  .venv/bin/python -m jobbot.company_universe build --lca data/lca_FY2026Q3.json
  .venv/bin/python -m jobbot.company_universe detect            # probes; resumable, cached
  .venv/bin/python -m jobbot.company_universe report
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import random
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

import requests

from .portfolio_discovery import Company, candidates, registrable_domain

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("JOBBOT_ROOT") or HERE.parent)
DATA = ROOT / "data"
UNIVERSE_PATH = HERE / "company_universe.json"
LISTS_PATH = HERE / "company_lists.json"
SLUGS_PATH = HERE / "universe_slugs.json"
PROBE_CACHE_PATH = DATA / "universe_probe_cache.json"

MIN_LCA = 3
PROBE_TTL_SEC = 14 * 24 * 3600
TIMEOUT = 12
WORKERS = 8
PER_HOST = 3

_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/126 Safari/537.36",
       "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
       "Accept-Language": "en-US,en;q=0.9"}

# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------

_CORP = {"inc", "incorporated", "llc", "llp", "lp", "corp", "corporation", "co", "company", "ltd",
         "limited", "plc", "pllc", "pc", "pa", "na", "sa", "ag", "gmbh", "bv", "nv", "the", "pbc", "opco"}
#: Trailing words that name a legal entity rather than the brand: "Amazon.com
#: Services", "Meta Platforms", "Capital One Services", "Oracle America".
#: Deliberately NOT here: software, group, technologies, systems, labs,
#: financial... -- "Lucid Software" and "Lucid Group" are two companies.
#: Curated names still reach "Palantir Technologies" through the token-prefix
#: merge in `build`.
_GENERIC = _CORP | {"services", "service", "com", "platforms", "platform", "america", "americas",
                    "usa", "us", "north", "development", "center", "centre", "data", "web",
                    "operations", "shared", "resources", "associates", "national", "association",
                    "holdings", "holding", "and", "of", "hq"}
_KEEP_WHOLE = {"bank of america", "capital one", "general motors", "general electric",
               "general dynamics", "state street", "charles schwab", "american express"}
#: Words that may follow a curated / S&P name in an LCA legal name without
#: making it a different company ("Palantir" -> "Palantir Technologies").
_SAFE_EXTRA = {"technologies", "technology", "tech", "systems", "group", "markets", "labs", "lab",
               "international", "global", "enterprise", "enterprises", "companies", "investments", "bank",
               "semiconductor", "interactive", "wholesale", "financial", "inc", "corporation"} | _GENERIC
_DBA = re.compile(r"\b(?:d\s*/\s*b\s*/\s*a|dba|doing business as)\b[\s.:]*", re.I)


def _tokens(name: str) -> list[str]:
    s = (name or "").lower()
    # "People Center, Inc. d/b/a Rippling": the trade name is the brand.
    parts = _DBA.split(s, maxsplit=1)
    if len(parts) == 2 and re.search(r"[a-z0-9]", parts[1]):
        s = parts[1]
    s = re.split(r"\b(?:f/?k/?a|a/?k/?a)\b", s)[0]
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r"\b(?:[a-z]\.){2,}(?:[a-z]\b)?", lambda m: m.group(0).replace(".", ""), s)
    s = s.replace("&", " and ")
    return [t for t in re.split(r"[^a-z0-9]+", s) if t]


def brand_tokens(name: str) -> list[str]:
    toks = _tokens(name)
    joined = " ".join(toks)
    for whole in _KEEP_WHOLE:
        if joined.startswith(whole):
            return whole.split()
    while toks and toks[0] == "the":
        toks = toks[1:]
    while len(toks) > 1 and toks[-1] in _GENERIC and len("".join(toks[:-1])) >= 3:
        toks.pop()
    return toks


def brand_key(name: str) -> str:
    """"Amazon.com Services LLC", "AMAZON WEB SERVICES, INC." -> "amazon".

    Trailing entity words are dropped, never below one token, and never down
    to a token shorter than 3 characters ("X Corp" stays "x corp" -> "xcorp").
    """
    return "".join(brand_tokens(name))


def lookup_keys(e: dict) -> list[str]:
    """Keys under which other sources may name this company: its own key,
    its aliases, and each shorter leading-word form whose dropped words only
    name an entity ("Uber Technologies" is "Uber" in the feeds, "Visa
    Technology & Operations" is "Visa")."""
    keys = [e.get("key", ""), *e.get("aliases", [])]
    toks = brand_tokens(e.get("name", ""))
    for n in range(len(toks) - 1, 0, -1):
        if set(toks[n:]) <= _SAFE_EXTRA and len("".join(toks[:n])) >= 4:
            keys.append("".join(toks[:n]))
    return [k for i, k in enumerate(keys) if k and k not in keys[:i]]


def same_company(e: dict, other_name: str, other_site: str = "") -> bool:
    """Does a board that calls itself `other_name` (website `other_site`)
    belong to universe company `e`?

    Stricter than portfolio_discovery.name_matches, because the universe is
    full of generic legal names ("Genesis Corp", a staffing firm, is not the
    Genesis on Ashby): when both sides have a website, the domains decide.
    """
    want = e.get("domain") or ""
    if other_site and want:
        return registrable_domain(other_site) == registrable_domain(want)
    keys = {e.get("key", "")} | set(e.get("aliases") or [])
    k = brand_key(other_name)
    if k and k in keys:
        return True
    # "Crusoe" for "Crusoe Energy Systems": a distinctive leading word that
    # is also the company's own domain label.
    ot, et = brand_tokens(other_name), _tokens(e.get("name", ""))
    compact = "".join(ot)
    label = want.split(".")[0].replace("-", "") if want else ""
    return bool(ot) and len(compact) >= 5 and et[: len(ot)] == ot and label == compact


def display_name(legal: str) -> str:
    toks = re.split(r"\s+", re.split(r"(?i)\b(?:d/?b/?a|dba)\b", legal or "")[0].strip(" ,."))
    while len(toks) > 1 and re.sub(r"[^a-z]", "", toks[-1].lower()) in _CORP:
        toks.pop()
    name = " ".join(toks).strip(" ,.")
    if name.isupper() and len(name) > 4:
        name = " ".join(w if len(w) <= 3 and w.isalpha() and w not in ("THE",) else w.title()
                        for w in name.split())
    return name


# ---------------------------------------------------------------------------
# HTTP: polite, cached by the caller, never under a test runner
# ---------------------------------------------------------------------------

_host_locks: dict[str, threading.BoundedSemaphore] = defaultdict(lambda: threading.BoundedSemaphore(PER_HOST))
_host_guard = threading.Lock()
_session = requests.Session()


def _under_test_runner() -> bool:
    return "unittest" in sys.modules or "_pytest" in sys.modules


def _http(method: str, url: str, **kw) -> requests.Response | None:
    """One polite request. None on any failure. Never raises.

    Under a test runner the real network is refused: tests patch
    `company_universe._session`, and an unpatched session is a bug.
    """
    if _under_test_runner() and isinstance(_session, requests.Session):
        return None
    host = urlparse(url).hostname or ""
    with _host_guard:
        sem = _host_locks[host]
    headers = {**_UA, **kw.pop("headers", {})}
    for attempt in range(3):
        with sem:
            time.sleep(random.uniform(0.05, 0.3))
            try:
                r = _session.request(method, url, headers=headers, timeout=TIMEOUT, **kw)
            except Exception:
                r = None
        if r is None:
            if attempt == 0:
                continue
            return None
        if r.status_code in (429, 503) and attempt < 2:
            time.sleep(2 + 4 * attempt)
            continue
        return r
    return None


def _json(r: requests.Response | None):
    if r is None or r.status_code != 200:
        return None
    try:
        return r.json()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# ATS signatures in page HTML / job URLs
# ---------------------------------------------------------------------------

WORKDAY_RE = re.compile(
    r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)")
WORKDAYSITE_RE = re.compile(r"https?://(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/"
                            r"([a-z0-9_-]+)/([A-Za-z0-9_-]+)", re.I)
_WD_NOT_SITE = {"job", "jobs", "wday", "login", "userHome", "en-US", "fr-FR", "details", "apply"}

SIGNATURES: tuple[tuple[str, re.Pattern], ...] = (
    ("gh", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=)?"
                      r"([a-z0-9_-]{2,})", re.I)),
    ("gh", re.compile(r"boards-api\.greenhouse\.io/v1/boards/([a-z0-9_-]{2,})", re.I)),
    ("as", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]{2,})", re.I)),
    ("lv", re.compile(r"jobs\.(?:eu\.)?lever\.co/([a-z0-9_.-]{2,})", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]{2,})", re.I)),
    ("icims", re.compile(r"([a-z0-9-]+)\.icims\.com", re.I)),
    ("oracle", re.compile(r"([a-z0-9]+)\.fa\.(?:[a-z0-9]+\.)*oraclecloud\.com", re.I)),
    ("successfactors", re.compile(r"((?:career|jobs)[0-9a-z.]*\.successfactors\.(?:com|eu)|jobs\.sap\.com)", re.I)),
    ("taleo", re.compile(r"([a-z0-9-]+)\.taleo\.net", re.I)),
    ("eightfold", re.compile(r"([a-z0-9-]+)\.eightfold\.ai", re.I)),
    ("jobvite", re.compile(r"jobs\.jobvite\.com/([a-z0-9-]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/([a-z0-9-]+)", re.I)),
    ("rippling", re.compile(r"ats\.rippling\.com/([a-z0-9-]+)", re.I)),
    ("bamboohr", re.compile(r"([a-z0-9-]+)\.bamboohr\.com", re.I)),
    ("avature", re.compile(r"([a-z0-9-]+)\.avature\.net", re.I)),
    ("ultipro", re.compile(r"recruiting2?\.ultipro\.com/([A-Za-z0-9_-]+)", re.I)),
    ("adp", re.compile(r"(workforcenow\.adp\.com|myjobs\.adp\.com)", re.I)),
    ("paylocity", re.compile(r"recruiting\.paylocity\.com", re.I)),
    ("dayforce", re.compile(r"jobs\.dayforcehcm\.com/([A-Za-z0-9_-]+)", re.I)),
    ("phenom", re.compile(r"(cdn\.phenompeople\.com|phenompeople)", re.I)),
)

#: ATSes the pipeline crawls today (Workday is the direct-discovery branch).
CRAWLED = {"gh", "lv", "as"}
#: ATSes ats_client can fetch but nobody can apply through yet (off by default).
DISCOVERY_ONLY = {"smartrecruiters": "sr", "workable": "wk"}

_NOT_SLUG = {"embed", "js", "job_board", "jobs", "v1", "boards", "api", "static", "assets", "www",
             "j", "oneclick-ui", "sr-jobs"}


def workday_from_url(url: str) -> dict | None:
    m = WORKDAY_RE.search(url or "")
    if m and m.group(3) not in _WD_NOT_SITE:
        return {"tenant": m.group(1).lower(), "host": f"{m.group(1).lower()}.{m.group(2)}.myworkdayjobs.com",
                "site": m.group(3)}
    m = WORKDAYSITE_RE.search(url or "")
    if m:
        return {"tenant": m.group(2).lower(), "host": f"{m.group(1)}.myworkdaysite.com", "site": m.group(3)}
    return None


#: The literal each signature needs. Patterns are only run in a window
#: around an occurrence of it: a leading `([a-z0-9-]+)\.` is quadratic over a
#: long alphanumeric run, and one careers page with a megabyte of inline
#: base64 held the GIL for 20 minutes on 2026-09-27 and stalled every worker.
_NEEDLES = {"workday": ("myworkdayjobs.com", "myworkdaysite.com"), "gh": ("greenhouse.io",),
            "as": ("ashbyhq.com",), "lv": ("lever.co",), "smartrecruiters": ("smartrecruiters.com",),
            "icims": ("icims.com",), "oracle": ("oraclecloud.com",),
            "successfactors": ("successfactors", "jobs.sap.com"), "taleo": ("taleo.net",),
            "eightfold": ("eightfold.ai",), "jobvite": ("jobvite.com",), "workable": ("workable.com",),
            "rippling": ("rippling.com",), "bamboohr": ("bamboohr.com",), "avature": ("avature.net",),
            "ultipro": ("ultipro.com",), "adp": ("adp.com",), "paylocity": ("paylocity.com",),
            "dayforce": ("dayforcehcm.com",), "phenom": ("phenompeople",)}
_WINDOW = 120
_MAX_OCCURRENCES = 200


def _windows(text: str, low: str, needles: tuple[str, ...]):
    """(offset, snippet) around each occurrence of any needle; linear time."""
    for needle in needles:
        start, n = 0, 0
        while n < _MAX_OCCURRENCES:
            i = low.find(needle, start)
            if i < 0:
                break
            lo = max(0, i - _WINDOW)
            yield lo, text[lo: i + len(needle) + _WINDOW]
            start, n = i + len(needle), n + 1


def scan_ats(text: str) -> list[tuple[str, str]]:
    """Every (ats, board-or-host) signature in a page or URL, most frequent first."""
    text = text or ""
    low = text.lower()
    hits: Counter = Counter()
    seen: set[tuple[str, int]] = set()

    def add(kind: str, pos: int, key: tuple[str, str]) -> None:
        if (kind, pos) not in seen:
            seen.add((kind, pos))
            hits[key] += 1

    for off, win in _windows(text, low, _NEEDLES["workday"]):
        for m in WORKDAY_RE.finditer(win):
            if m.group(3) not in _WD_NOT_SITE:
                add("wd", off + m.start(),
                    ("workday", f"{m.group(1).lower()}.{m.group(2)}.myworkdayjobs.com/{m.group(3)}"))
        for m in WORKDAYSITE_RE.finditer(win):
            add("wds", off + m.start(), ("workday", f"{m.group(1)}.myworkdaysite.com/{m.group(2).lower()}/{m.group(3)}"))
    for idx, (ats, pat) in enumerate(SIGNATURES):
        for off, win in _windows(text, low, _NEEDLES[ats]):
            for m in pat.finditer(win):
                board = m.group(1) if pat.groups else m.group(0)
                if ats in CRAWLED:
                    board = board.lower() if ats != "as" else board
                if board.lower() in _NOT_SLUG:
                    continue
                add(f"s{idx}", off + m.start(), (ats, board))
    return [k for k, _n in hits.most_common()]


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def _load_json(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _uscis_by_brand() -> dict[str, int]:
    raw = _load_json(HERE / "data_h1b.json", {}).get("employers", {})
    out: dict[str, int] = defaultdict(int)
    for v in raw.values():
        out[brand_key(v.get("matched_name", ""))] += int(v.get("filings") or 0)
    return out


def _domain_fits(domain: str, name: str) -> bool:
    """Is this POC-email domain plausibly the employer's own?"""
    if not domain:
        return False
    label = domain.split(".")[0].replace("-", "")
    toks = [t for t in _tokens(name) if t not in _GENERIC and len(t) >= 3]
    compact = "".join(_tokens(name))
    return bool(label) and (label in compact or any(t in label for t in toks) or
                            (len(label) >= 2 and label == "".join(t[0] for t in _tokens(name))[:len(label)]))


def build(lca: dict, lists: dict, *, min_lca: int = MIN_LCA, lca_label: str = "") -> list[dict]:
    """Merge LCA employers, the S&P 500 and the curated list by brand key."""
    src_lca = f"dol_lca_{lca_label.lower()}" if lca_label else "dol_lca"
    by: dict[str, dict] = {}

    def entry(key: str, name: str) -> dict:
        e = by.get(key)
        if e is None:
            e = by[key] = {"name": name, "key": key, "domain": "", "sources": [], "legal_names": [],
                           "h1b_lca_tech": 0, "h1b_lca_level12": 0, "third_party_share": 0.0,
                           "staffing_like": False}
        return e

    # LCA employers first, summed by brand (Amazon.com Services + AWS + ADC).
    grouped: dict[str, list[dict]] = defaultdict(list)
    for v in (lca.get("employers") or {}).values():
        grouped[brand_key(v.get("name", ""))].append(v)
    for key, rows in grouped.items():
        total = sum(r["lca_tech"] for r in rows)
        if not key or total < min_lca:
            continue
        rows.sort(key=lambda r: -r["lca_tech"])
        top = rows[0]
        e = entry(key, display_name(top["name"]))
        e["sources"].append(src_lca)
        e["legal_names"] = [r["name"] for r in rows[:3]]
        e["h1b_lca_tech"] = total
        e["h1b_lca_level12"] = sum(r.get("lca_tech_level12", 0) for r in rows)
        e["third_party_share"] = round(sum(r["third_party_share"] * r["lca_tech"] for r in rows) / total, 3)
        e["staffing_like"] = e["third_party_share"] >= 0.35
        for r in rows:
            if _domain_fits(r.get("domain", ""), r["name"]):
                e["domain"] = r["domain"]
                break
        e["state"] = top.get("state", "")
        e["naics"] = top.get("naics", "")

    # Index lists (sp500, curated) join an LCA employer by brand key, or by
    # token prefix: "Palantir" -> "Palantir Technologies", "Cisco" -> "Cisco
    # Systems". Prefix joins need a distinctive name (>= 5 chars) and pick the
    # employer with the most filings.
    by_first: dict[str, list[dict]] = defaultdict(list)
    for e in by.values():
        toks = brand_tokens(e["legal_names"][0]) if e["legal_names"] else []
        if toks:
            by_first[toks[0]].append(e)

    def fits(e: dict, toks: list[str], domain: str) -> bool:
        # "Millennium" (the fund, mlp.com) is not "Millennium Software", and
        # "Harvey" is not "Harvey Nash": the domains must agree, or the words
        # after the shared prefix must be the kind that only name an entity.
        if domain and e.get("domain"):
            return registrable_domain(domain) == registrable_domain(e["domain"])
        return any(brand_tokens(n)[: len(toks)] == toks and set(brand_tokens(n)[len(toks):]) <= _SAFE_EXTRA
                   for n in e["legal_names"])

    def join(name: str, domain: str = "") -> dict | None:
        key = brand_key(name)
        if not key:
            return None
        if key in by:
            return by[key]
        toks = brand_tokens(name)
        if len("".join(toks)) < 5:
            return None
        hits = [e for e in by_first.get(toks[0], [])
                if any(brand_tokens(n)[: len(toks)] == toks for n in e["legal_names"]) and fits(e, toks, domain)]
        if not hits:
            return None
        hit = max(hits, key=lambda e: e["h1b_lca_tech"])
        hit.setdefault("aliases", [])
        if key not in hit["aliases"]:
            hit["aliases"].append(key)
        by[key] = hit
        return hit

    for row in lists.get("sp500", []):
        e = join(row["name"]) or entry(brand_key(row["name"]), row["name"])
        if e is not None and e.get("key"):
            e["sources"].append("sp500")
            e["sector"] = row.get("sector", "")
    for row in lists.get("curated", []):
        if not brand_key(row["name"]):
            continue
        e = join(row["name"], row.get("domain", "")) or entry(brand_key(row["name"]), row["name"])
        e["name"] = row["name"]          # the curated spelling reads best
        if row.get("domain"):
            e["domain"] = row["domain"]
        e["sources"].append(f"curated:{row.get('category', 'other')}")

    uscis = _uscis_by_brand()
    out = []
    seen: set[int] = set()
    for e in by.values():
        if id(e) in seen:
            continue
        seen.add(id(e))
        e["sources"] = sorted(set(e["sources"]))
        e["uscis_approvals_fy21_23"] = max(uscis.get(k, 0) for k in [e["key"], *e.get("aliases", [])])
        out.append(e)
    out.sort(key=lambda e: (-e["h1b_lca_tech"], e["name"].lower()))
    return out


# ---------------------------------------------------------------------------
# Feed evidence
# ---------------------------------------------------------------------------

FEEDS = ("simplify_listings.json", "simplify_internships.json", "ambicuity_jobs.json", "zshah_jobs.json")


def _feed_rows(path: Path) -> list[dict]:
    raw = _load_json(path, [])
    if isinstance(raw, dict):
        for k in ("jobs", "listings", "data"):
            if isinstance(raw.get(k), list):
                return raw[k]
        vals = [v for v in raw.values() if isinstance(v, list)]
        return vals[0] if vals else []
    return raw if isinstance(raw, list) else []


_FEED_AGGREGATORS = {"internshiplist2000", "internshiplist"}


def feed_names(data_dir: Path = DATA) -> set[str]:
    """Brand keys of every company named in the local feeds, whatever its ATS."""
    out: set[str] = set()
    for fname in FEEDS:
        for r in _feed_rows(data_dir / fname):
            if isinstance(r, dict):
                k = brand_key(r.get("company_name") or r.get("company") or "")
                if k:
                    out.add(k)
    return out


def feed_evidence(data_dir: Path = DATA) -> dict[str, Counter]:
    """brand key -> Counter[(ats, board)] from the companies' own postings."""
    ev: dict[str, Counter] = defaultdict(Counter)
    for fname in FEEDS:
        for r in _feed_rows(data_dir / fname):
            if not isinstance(r, dict):
                continue
            name = r.get("company_name") or r.get("company") or ""
            url = r.get("url") or r.get("apply_url") or ""
            key = brand_key(name)
            if not key or not url:
                continue
            for hit in scan_ats(url)[:1]:
                if hit[1].lower() in _FEED_AGGREGATORS:
                    continue  # an aggregator's board, not the company's
                ev[key][hit] += 1
    return ev


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------

_ASHBY_ORG_Q = ("query ApiOrganizationFromHostedJobsPageName($organizationHostedJobsPageName: String!) "
                "{ organization: organizationFromHostedJobsPageName(organizationHostedJobsPageName: "
                "$organizationHostedJobsPageName) { name publicWebsite } }")


def gh_jobs(slug: str) -> int:
    body = _json(_http("GET", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"))
    return len(body.get("jobs") or []) if isinstance(body, dict) else 0


def probe_gh(slug: str, e: dict, *, trust: bool = False) -> int:
    meta = _json(_http("GET", f"https://boards-api.greenhouse.io/v1/boards/{slug}"))
    if not isinstance(meta, dict):
        return 0
    if not trust and not same_company(e, meta.get("name") or ""):
        return 0
    return gh_jobs(slug)


def probe_as(slug: str, e: dict, *, trust: bool = False) -> int:
    body = _json(_http("GET", f"https://api.ashbyhq.com/posting-api/job-board/{slug}"))
    jobs = body.get("jobs") if isinstance(body, dict) else None
    if not jobs:
        return 0
    if trust:
        return len(jobs)
    org = _json(_http("POST", "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiOrganizationFromHostedJobsPageName",
                      json={"operationName": "ApiOrganizationFromHostedJobsPageName",
                            "variables": {"organizationHostedJobsPageName": slug}, "query": _ASHBY_ORG_Q}))
    try:
        org = org["data"]["organization"] or {}
    except Exception:
        org = {}
    return len(jobs) if same_company(e, org.get("name") or "", org.get("publicWebsite") or "") else 0


def probe_lv(slug: str, e: dict, *, trust: bool = False) -> int:
    from .portfolio_discovery import norm
    if not trust and (norm(slug) not in (norm(e["name"]), e["key"]) or len(norm(slug)) < 5):
        return 0
    # A known domain must agree with the slug: "Genesis Corp" (genesis10.com)
    # is not jobs.lever.co/genesis, although "genesis" is in that board's text.
    label = (e.get("domain") or "").split(".")[0].replace("-", "")
    if not trust and label and label != norm(slug):
        return 0
    jobs = _json(_http("GET", f"https://api.lever.co/v0/postings/{slug}?mode=json"))
    if not isinstance(jobs, list) or not jobs:
        return 0
    if trust:
        return len(jobs)
    # Lever postings carry no org name: the company must name itself in them.
    text = " ".join((p.get("descriptionPlain") or "") + " " + (p.get("additionalPlain") or "")
                    for p in jobs[:5]).lower()
    names = {e["name"].lower(), " ".join(brand_tokens(e["name"]))}
    return len(jobs) if any(n and n in text for n in names) else 0


PROBES = {"gh": probe_gh, "as": probe_as, "lv": probe_lv}


def workday_total(host: str, tenant: str, site: str) -> int:
    """Open postings on a Workday site via its public CXS endpoint; 0 if not a site."""
    body = _json(_http("POST", f"https://{host}/wday/cxs/{tenant}/{site}/jobs",
                       json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
                       headers={"Content-Type": "application/json", "Accept": "application/json"}))
    try:
        return int(body.get("total") or 0) if isinstance(body, dict) else 0
    except (TypeError, ValueError):
        return 0


def careers_urls(domain: str) -> list[str]:
    d = domain.strip().lower()
    return [f"https://www.{d}/careers", f"https://careers.{d}", f"https://{d}/careers",
            f"https://www.{d}/jobs", f"https://jobs.{d}"]


def scan_careers(domain: str, max_pages: int = 3) -> tuple[list[tuple[str, str]], str]:
    """(ATS signatures, url that answered) from the company's careers page."""
    answered = ""
    for url in careers_urls(domain)[:max_pages]:
        r = _http("GET", url, allow_redirects=True)
        if r is None or r.status_code >= 400:
            continue
        answered = answered or r.url
        text = r.text[:3_000_000] + " " + r.url
        hits = scan_ats(text)
        if hits:
            return hits, r.url
    return [], answered


#: The largest sponsors run their own career sites, which a careers-page
#: scan cannot classify (Microsoft's /careers even redirects to Bing). Known
#: by hand, 2026-09-27; each would need its own integration.
KNOWN_CUSTOM: dict[str, tuple[str, str]] = {
    "amazon": ("custom", "amazon.jobs"),
    "google": ("custom", "google.com/about/careers"),
    "meta": ("custom", "metacareers.com"),
    "apple": ("custom", "jobs.apple.com"),
    "microsoft": ("eightfold", "apply.careers.microsoft.com"),
    "tesla": ("custom", "tesla.com/careers"),
    "bytedance": ("custom", "jobs.bytedance.com"),
    "tiktok": ("custom", "lifeattiktok.com"),
    "netflix": ("eightfold", "explore.jobs.netflix.net"),
}


def detect(e: dict, feed: dict[str, Counter], known: dict[str, set[str]]) -> dict:
    """ATS for one universe company. Never raises."""
    company = Company(e["name"], f"https://{e['domain']}" if e.get("domain") else "")
    res = {"ats": "unknown", "board": "", "evidence": "", "jobs": 0}
    if e.get("key") in KNOWN_CUSTOM:
        ats, board = KNOWN_CUSTOM[e["key"]]
        return {"ats": ats, "board": board, "evidence": "known", "jobs": 0}
    try:
        fe: Counter = Counter()
        for k in lookup_keys(e):
            fe.update(feed.get(k) or {})
        feed_top = fe.most_common(1)[0][0] if fe else None
        # 1) API probes (validated by name) -- skipped when the feed already
        #    shows a non-crawled ATS carrying the company's postings.
        if not feed_top or feed_top[0] in CRAWLED:
            order = ["gh", "as", "lv"]
            if feed_top:
                order.remove(feed_top[0])
                order.insert(0, feed_top[0])
            cands = candidates(company)
            if feed_top and feed_top[0] in CRAWLED and feed_top[1].lower() not in [c.lower() for c in cands]:
                cands = [feed_top[1]] + cands
            for kind in order:
                for slug in cands:
                    trusted = bool(feed_top and feed_top == (kind, slug))
                    n = PROBES[kind](slug, e, trust=trusted)
                    if n:
                        return {"ats": kind, "board": slug, "evidence": "feed" if trusted else "api", "jobs": n}
        if feed_top:
            ats, board = feed_top
            res = {"ats": ats, "board": board, "evidence": "feed", "jobs": 0}
            if ats == "workday":
                host, site = board.split("/", 1)[0], board.split("/")[-1]
                tenant = host.split(".")[0] if "myworkdayjobs" in host else board.split("/")[1]
                res["jobs"] = workday_total(host, tenant, site)
            return res
        # 3) careers page
        if e.get("domain"):
            hits, url = scan_careers(e["domain"])
            for ats, board in hits:
                if ats in CRAWLED:
                    n = PROBES[ats](board, e, trust=True)
                    if n:
                        return {"ats": ats, "board": board, "evidence": "careers", "jobs": n}
                    continue
                if ats == "workday":
                    host, site = board.split("/", 1)[0], board.split("/")[-1]
                    tenant = host.split(".")[0] if "myworkdayjobs" in host else board.split("/")[1]
                    n = workday_total(host, tenant, site)
                    if n:
                        return {"ats": "workday", "board": board, "evidence": "careers", "jobs": n}
                    continue
                if ats == "phenom":
                    continue  # a front end; keep looking for the ATS behind it
                return {"ats": ats, "board": board, "evidence": "careers", "jobs": 0}
            if url:
                res = {"ats": "custom_or_unknown", "board": url, "evidence": "careers", "jobs": 0}
    except Exception as exc:  # pragma: no cover - defensive
        res["error"] = f"{type(exc).__name__}: {exc}"[:200]
    return res


def known_slugs() -> dict[str, set[str]]:
    """Boards the crawl already reads: feed caches, config, portfolio, universe."""
    from .portfolio_discovery import known_slugs as pk
    try:
        return pk()
    except Exception:
        return {"gh": set(), "lv": set(), "as": set()}


def _load_cache() -> dict:
    raw = _load_json(PROBE_CACHE_PATH, {})
    now = time.time()
    return {k: v for k, v in raw.items() if now - v.get("at", 0) < PROBE_TTL_SEC}


def run_detect(universe: list[dict], *, limit: int | None = None, workers: int = WORKERS,
               data_dir: Path = DATA, save_every: int = 200, probe: bool = True) -> list[dict]:
    feed = feed_evidence(data_dir)
    named = feed_names(data_dir)
    known = known_slugs()
    cache = _load_cache()
    todo = [] if not probe else [e for e in universe if e["key"] not in cache]
    # Staffing-like employers last: their careers pages are slow and rarely
    # name an ATS. Everyone is still probed; this only orders the work, so a
    # run cut short loses the least.
    todo.sort(key=lambda e: bool(e.get("staffing_like")))
    if limit is not None:
        todo = todo[:limit]
    print(f"[universe] detect: {len(todo)} to probe, {len(universe) - len(todo)} cached", file=sys.stderr)
    lock = threading.Lock()
    done = 0

    def one(e):
        return e, detect(e, feed, known)

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for fut in cf.as_completed([ex.submit(one, e) for e in todo]):
            e, res = fut.result()
            with lock:
                cache[e["key"]] = {**res, "at": time.time()}
                done += 1
                if done % save_every == 0:
                    _save_cache(cache)
                    print(f"[universe] {done}/{len(todo)}", file=sys.stderr)
    _save_cache(cache)
    for e in universe:
        # Named in a community feed at all: the pipeline already sees its
        # postings there, whichever ATS they are on.
        e["in_feeds"] = any(k in named for k in lookup_keys(e))
        hit = cache.get(e["key"])
        if hit:
            e["ats"], e["board"], e["ats_evidence"], e["ats_jobs"] = (
                hit.get("ats", "unknown"), hit.get("board", ""), hit.get("evidence", ""), hit.get("jobs", 0))
            if e["ats"] in CRAWLED:
                e["already_crawled"] = e["board"].lower() in known.get(e["ats"], set())
    return universe


def _save_cache(cache: dict) -> None:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = PROBE_CACHE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache), encoding="utf-8")
        tmp.replace(PROBE_CACHE_PATH)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Outputs
# ---------------------------------------------------------------------------


def write_universe(universe: list[dict], meta: dict) -> None:
    lines = [json.dumps(e, separators=(",", ":"), ensure_ascii=False) for e in universe]
    UNIVERSE_PATH.write_text('{"_meta":' + json.dumps(meta) + ',\n"companies":[\n' + ",\n".join(lines) + "\n]}\n",
                             encoding="utf-8")


def load_universe() -> tuple[dict, list[dict]]:
    raw = _load_json(UNIVERSE_PATH, {})
    return raw.get("_meta", {}), raw.get("companies", [])


def derived_outputs(universe: list[dict]) -> tuple[dict[str, list[str]], list[dict]]:
    slugs: dict[str, list[str]] = {"gh": [], "lv": [], "as": [], "sr": [], "wk": []}
    wd: list[dict] = []
    seen_wd: set[str] = set()
    for e in universe:
        ats, board = e.get("ats"), e.get("board") or ""
        if ats in CRAWLED and board and e.get("ats_jobs", 0) > 0 and board not in slugs[ats]:
            slugs[ats].append(board)
        elif ats in DISCOVERY_ONLY and board and board not in slugs[DISCOVERY_ONLY[ats]]:
            slugs[DISCOVERY_ONLY[ats]].append(board)
        elif ats == "workday" and board:
            host, site = board.split("/", 1)[0], board.split("/")[-1]
            tenant = host.split(".")[0] if "myworkdayjobs" in host else board.split("/")[1]
            k = f"{host}/{site}".lower()
            if k in seen_wd:
                continue
            seen_wd.add(k)
            wd.append({"tenant": tenant, "host": host, "site": site, "company": e["name"],
                       "source": f"company_universe:{e.get('ats_evidence') or 'feed'}",
                       "h1b_lca_tech": e.get("h1b_lca_tech", 0), "jobs_total": e.get("ats_jobs", 0)})
    for k in slugs:
        slugs[k].sort(key=str.lower)
    return slugs, wd


def merge_workday(rows: list[dict], path: Path | None = None) -> int:
    """Add Workday sites to jobbot/workday_tenants.json. Returns how many were new.

    A site whose CXS endpoint answered with postings during detection is
    recorded as verified (status ok, jobs_total); one that answered 0 is left
    `unchecked` so the Workday crawler verifies it itself.
    """
    from . import workday_source as wd

    today = time.strftime("%Y-%m-%d")
    # Skip sites already registered: add_tenants would otherwise replace a
    # prettified company name with our LCA legal name on entries we did not add.
    have = {wd.entry_key(e) for e in wd.load_registry(path)}
    entries = []
    for r in rows:
        if (r["host"].lower(), r["site"].lower()) in have:
            continue
        e = wd.make_entry(r["host"], site=r["site"], company=r["company"], source=r["source"],
                          tenant=r["tenant"])
        if not e:
            continue
        if r.get("jobs_total"):
            e.update({"status": "ok", "checked": today, "jobs_total": r["jobs_total"]})
        entries.append(e)
    _reg, added = wd.add_tenants(entries, path=path)
    return added


def load_universe_slugs() -> dict[str, list[str]]:
    """{'gh','lv','as','sr','wk'} boards found through the universe. Never raises."""
    raw = _load_json(SLUGS_PATH, {})
    return {k: [s for s in raw.get(k, []) if isinstance(s, str)] for k in ("gh", "lv", "as", "sr", "wk")}


def report(universe: list[dict], known_before: dict[str, set[str]] | None = None) -> dict:
    by_src: Counter = Counter()
    for e in universe:
        for s in e.get("sources", []):
            by_src[s.split(":")[0] if not s.startswith("curated") else s] += 1
    ats: Counter = Counter(e.get("ats", "undetected") for e in universe)
    lca_weight: Counter = Counter()
    for e in universe:
        lca_weight[e.get("ats", "undetected")] += e.get("h1b_lca_tech", 0)
    new_boards = {k: sum(1 for e in universe if e.get("ats") == k and e.get("ats_jobs", 0) > 0
                         and not e.get("already_crawled")) for k in CRAWLED}
    # New to the pipeline: not in any community feed and not on a board the
    # crawl already reads. LCA counts order this list for the report only;
    # nothing in the pipeline filters or ranks on them.
    fresh = [e for e in universe if not e.get("in_feeds") and not e.get("already_crawled")]
    top = sorted(fresh, key=lambda e: -e.get("h1b_lca_tech", 0))
    fresh_ats: Counter = Counter(e.get("ats", "undetected") for e in fresh)
    return {
        "companies": len(universe),
        "by_source": dict(by_src.most_common()),
        "ats": dict(ats.most_common()),
        "ats_by_lca_weight": dict(lca_weight.most_common()),
        "new_crawlable_boards": new_boards,
        "new_to_pipeline": len(fresh),
        "new_to_pipeline_ats": dict(fresh_ats.most_common()),
        "in_feeds": sum(1 for e in universe if e.get("in_feeds")),
        "top_new": [f"{e['name']} | LCA {e.get('h1b_lca_tech', 0)} (L1/2 {e.get('h1b_lca_level12', 0)}) | "
                    f"{e.get('ats', '?')}:{e.get('board', '')}" + (" | staffing-like" if e.get("staffing_like") else "")
                    for e in top[:40]],
        "top_new_crawlable": [f"{e['name']} | LCA {e.get('h1b_lca_tech', 0)} | {e['ats']}:{e['board']} "
                              f"({e.get('ats_jobs', 0)} jobs)" for e in sorted(
                                  (e for e in universe if e.get("ats") in CRAWLED and e.get("ats_jobs", 0) > 0
                                   and not e.get("already_crawled")), key=lambda e: -e.get("h1b_lca_tech", 0))[:40]],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jobbot.company_universe")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--lca", required=True, help="output of `python -m jobbot.lca`")
    b.add_argument("--min-lca", type=int, default=MIN_LCA)
    d = sub.add_parser("detect")
    d.add_argument("--limit", type=int)
    d.add_argument("--workers", type=int, default=WORKERS)
    d.add_argument("--offline", action="store_true",
                   help="no requests: apply the probe cache and rewrite the output files")
    sub.add_parser("report")
    args = ap.parse_args(argv)

    if args.cmd == "build":
        lca = _load_json(Path(args.lca), {})
        label = (lca.get("_meta") or {}).get("label", "")
        lists = _load_json(LISTS_PATH, {})
        prior = {e["key"]: e for e in load_universe()[1]}
        uni = build(lca, lists, min_lca=args.min_lca, lca_label=label)
        for e in uni:  # keep detection results across rebuilds
            for f in ("ats", "board", "ats_evidence", "ats_jobs", "already_crawled"):
                if f in prior.get(e["key"], {}):
                    e[f] = prior[e["key"]][f]
        meta = {"built": time.strftime("%Y-%m-%d"), "lca": lca.get("_meta", {}), "min_lca": args.min_lca,
                "lists": {k: len(v) for k, v in lists.items() if isinstance(v, list)}}
        write_universe(uni, meta)
        print(json.dumps(report(uni), indent=1))
        return 0
    meta, uni = load_universe()
    if args.cmd == "detect":
        run_detect(uni, limit=args.limit, workers=args.workers, probe=not args.offline)
        meta["detected"] = time.strftime("%Y-%m-%d")
        write_universe(uni, meta)
        slugs, wd = derived_outputs(uni)
        SLUGS_PATH.write_text(json.dumps(slugs, indent=0) + "\n", encoding="utf-8")
        added = merge_workday(wd)
        print(f"[universe] workday: {len(wd)} sites found, {added} new to jobbot/workday_tenants.json",
              file=sys.stderr)
    print(json.dumps(report(uni), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
