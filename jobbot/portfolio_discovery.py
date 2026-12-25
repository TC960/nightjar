"""Find startup job boards through VC and accelerator portfolios.

Why
---
Board slugs used to come from one place: job-posting URLs in Simplify's
feeds (`board_discovery`). That only finds companies that already post to
Simplify, which skews toward big tech and mid-size companies. Startups are
under-covered, and they are exactly the ones in YC, a16z, Founders Inc,
Lightspeed and similar portfolios; most of them hire through Ashby,
Greenhouse or Lever.

What this does
--------------
1. Fetch company lists from portfolio pages and the yc-oss API. Each source
   is fail-soft and cached for 7 days under data/.
2. Turn each company into a few board-slug candidates, from its name and its
   domain.
3. Probe Ashby first (the easiest portal to apply through), then Greenhouse,
   then Lever. Stop at the first hit whose board **identifies as that
   company**. A slug that merely exists is not enough: short slugs like
   "loop" or "reach" belong to someone else as often as not.
4. Write the accepted slugs to data/portfolio_slugs.json. `board_discovery`
   merges that file into the boards the ATS crawl reads, so the startups
   flow through the normal classify → rank → apply pipeline with nothing
   special-cased. data/startup_companies.json records provenance.

Validation, per portal:
  ashby       non-user GraphQL `organizationFromHostedJobsPageName` returns the
              org's name and public website; the website domain or the name
              must match
  greenhouse  /v1/boards/<slug> returns the board's company name; it must match
  lever       postings carry no org name, so the company name must appear in
              posting text, and the slug must be the company's own name

Run it:
    .venv/bin/python -m jobbot.portfolio_discovery               # all sources
    .venv/bin/python -m jobbot.portfolio_discovery --sources yc,a16z --dry-run

Sources that returned nothing usable when this was written (2026-09-23):
Neo (client-rendered, no names in the HTML) and Conviction (portfolio 404).
Sequoia's page exposes only ~20 headline names; EF only as image filenames.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import requests

#: JOBBOT_ROOT lets a run from another checkout (a worktree has no
#: gitignored data/) read and write the live repo's state.
ROOT = Path(os.environ.get("JOBBOT_ROOT") or Path(__file__).resolve().parent.parent)
DATA = ROOT / "data"
SLUGS_PATH = DATA / "portfolio_slugs.json"
COMPANIES_PATH = DATA / "startup_companies.json"
PROBE_CACHE_PATH = DATA / "portfolio_probe_cache.json"
LOCK = ROOT / "out" / ".overnight.lock"

SOURCE_TTL_SEC = 7 * 24 * 3600
PROBE_TTL_SEC = 7 * 24 * 3600
TIMEOUT = 10
WORKERS = 16
MAX_CANDIDATES = 4

_UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/126 Safari/537.36"}

_YC = "https://yc-oss." + "github.io/api/companies/hiring.json"

#: name -> (url, extractor). Order is value order: YC and a16z first.
SOURCES: dict[str, tuple[str, str]] = {
    "yc": (_YC, "yc_json"),
    "a16z": ("https://a16z.com/portfolio/", "domains"),
    "ef": ("https://www.joinef.com/portfolio/", "ef_images"),
    "foundersinc": ("https://f.inc/portfolio", "headings"),
    "spc": ("https://www.southparkcommons.com/companies", "paths"),
    "sequoia": ("https://www.sequoiacap.com/our-companies/", "headings"),
    "greylock": ("https://greylock.com/portfolio/", "paths"),
    "accel": ("https://www.accel.com/relationships", "domains"),
    "lightspeed": ("https://lsvp.com/portfolio/", "paths"),
    "generalcatalyst": ("https://www.generalcatalyst.com/portfolio", "paths"),
    "index": ("https://www.indexventures.com/companies/", "paths"),
    "kleiner": ("https://www.kleinerperkins.com/partnerships/", "domains"),
    "khosla": ("https://www.khoslaventures.com/portfolio", "domains"),
    "pear": ("https://pear.vc/companies/", "paths"),
    "aigrant": ("https://aigrant.com/", "domains"),
    "foundersfund": ("https://www.foundersfund.com/portfolio", "domains"),
    "felicis": ("https://www.felicis.com/companies", "domains"),
}


@dataclass
class Company:
    name: str
    website: str = ""
    sources: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Normalisation and slug candidates
# ---------------------------------------------------------------------------

_SUFFIXES = {"inc", "labs", "lab", "ai", "hq", "technologies", "technology", "tech",
             "co", "corp", "corporation", "the", "llc", "ltd", "app", "io", "systems", "health"}
_DOMAIN_PREFIXES = ("get", "try", "use", "join", "with", "hello", "go")


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", (text or "").lower()) if w]


def registrable_domain(url_or_host: str) -> str:
    raw = (url_or_host or "").strip().lower()
    if not raw:
        return ""
    host = urlparse(raw if "://" in raw else f"https://{raw}").hostname or ""
    host = host.removeprefix("www.")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def candidates(company: Company) -> list[str]:
    """A handful of plausible board slugs, most likely first."""
    out: list[str] = []

    def add(s: str) -> None:
        s = s.strip("-")
        if len(s) >= 3 and s not in out:
            out.append(s)

    words = _words(company.name)
    core = [w for w in words if w not in _SUFFIXES] or words
    domain = registrable_domain(company.website)
    if domain:
        label, _, tld = domain.partition(".")
        add(label)
        for p in _DOMAIN_PREFIXES:
            if label.startswith(p) and len(label) > len(p) + 2:
                add(label[len(p):])
        if tld in ("ai", "io", "co", "dev", "so", "sh", "xyz", "app"):
            add(label + tld)
    add("".join(words))
    add("".join(core))
    add("-".join(words))
    add("-".join(core))
    return out[:MAX_CANDIDATES]


def name_matches(company: Company, other_name: str) -> bool:
    a, b = norm(company.name), norm(other_name)
    if not a or not b:
        return False
    if a == b:
        return True
    # Otherwise the shorter name must be the longer one's leading WORDS, and
    # distinctive enough: "Anthropic" matches "Anthropic PBC", but "Loop"
    # does not match "Loop Returns" (too short to trust) and "Reach" does not
    # match "Reachdesk" (not a word boundary).
    wa, wb = _words(company.name), _words(other_name)
    short, long_ = sorted((wa, wb), key=len)
    return (len("".join(short)) >= 5 and len(short) < len(long_)
            and long_[: len(short)] == short)


# ---------------------------------------------------------------------------
# Source extraction
# ---------------------------------------------------------------------------

_NOISE_DOMAINS = {
    "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com",
    "github.com", "medium.com", "crunchbase.com", "wikipedia.org", "google.com", "apple.com",
    "googleapis.com", "gstatic.com", "googletagmanager.com", "google-analytics.com", "w3.org",
    "schema.org", "cloudfront.net", "sanity.io", "website-files.com", "framerusercontent.com",
    "framer.com", "webflow.com", "jsdelivr.net", "cloudflare.com", "unpkg.com", "typekit.net",
    "fontawesome.com", "hotjar.com", "plausible.io", "usefathom.com", "clarity.ms", "posthog.com",
    "yoast.com", "wp.org", "wordpress.org", "vimeo.com", "spotify.com", "apple.co", "bit.ly",
    "notion.site", "tally.so", "lu.ma", "angellist.com", "substack.com", "ogp.me", "bubble.io",
    "amazonaws.com", "xano.io", "pathfix.com", "cookieyes.com", "plyr.io", "slater.app",
    "intellimize.co", "marker.io", "sentry-cdn.com", "altareturn.com", "businessinsider.com",
    "techcrunch.com", "forbes.com", "bloomberg.com", "nytimes.com", "wsj.com", "ycombinator.com",
    "fiscloudservices.com", "tiktok.com", "threads.net", "discord.gg", "discord.com", "t.co",
}

_URL = re.compile(r"https?:(?:\\?/){2}((?:[a-z0-9-]+\.)+[a-z]{2,})", re.I)
_PATH = re.compile(r'(?:href=["\']|\\?")(?:https?://[^/"\']+)?/(?:companies|company|portfolio|our-companies)/'
                   r'([a-z0-9][a-z0-9-]{1,60})/?["\'?#\\]', re.I)
_HEADING = re.compile(r"<h[2-4][^>]*>([^<]{2,40})</h[2-4]>", re.I)
_EF_IMG = re.compile(r"(?:Team|Headshots?)_([A-Za-z0-9]+)_Halftone", re.I)
_PATH_SKIP = {"all", "portfolio", "companies", "company", "page", "category", "filter", "search",
              "applications", "entrepreneurs-first", "foundersinc", "about", "news", "team"}


def _fetch(url: str) -> requests.Response | None:
    try:
        r = requests.get(url, headers=_UA, timeout=30)
        r.raise_for_status()
        return r
    except Exception as exc:
        print(f"[portfolio] fetch failed ({url}): {exc}", file=sys.stderr)
        return None


def _extract(kind: str, body: str, source_url: str) -> list[Company]:
    own = registrable_domain(source_url)
    out: list[Company] = []
    if kind == "yc_json":
        try:
            rows = json.loads(body)
        except Exception:
            return []
        for r in rows if isinstance(rows, list) else []:
            if r.get("status", "Active") != "Active" or not r.get("isHiring", True):
                continue
            if r.get("name"):
                out.append(Company(r["name"], r.get("website") or ""))
    elif kind == "domains":
        seen: set[str] = set()
        for m in _URL.finditer(body):
            dom = registrable_domain(m.group(1))
            if not dom or dom in seen or dom == own or dom.split(".")[0] in own:
                continue
            if dom in _NOISE_DOMAINS or any(dom.endswith("." + n) for n in _NOISE_DOMAINS):
                continue
            seen.add(dom)
            out.append(Company(dom.split(".")[0], f"https://{dom}"))
    elif kind == "paths":
        seen = set()
        for slug in _PATH.findall(body):
            s = re.sub(r"-\d+$", "", slug.lower())
            if s in _PATH_SKIP or s in seen or s.isdigit():
                continue
            seen.add(s)
            out.append(Company(s.replace("-", " ")))
    elif kind == "headings":
        seen = set()
        for h in _HEADING.findall(body):
            name = re.sub(r"\s+", " ", h).strip()
            if not name or norm(name) in seen or len(name.split()) > 4:
                continue
            seen.add(norm(name))
            out.append(Company(name))
    elif kind == "ef_images":
        seen = set()
        for name in _EF_IMG.findall(body):
            if norm(name) not in seen:
                seen.add(norm(name))
                out.append(Company(name))
    return out


def load_source(name: str, *, refresh: bool = False) -> list[Company]:
    """One source's companies, from a 7-day cache when fresh. Never raises."""
    url, kind = SOURCES[name]
    cache = DATA / f"portfolio_{name}.json"
    if not refresh and cache.exists() and time.time() - cache.stat().st_mtime < SOURCE_TTL_SEC:
        try:
            return [Company(**c) for c in json.loads(cache.read_text(encoding="utf-8"))]
        except Exception:
            pass
    resp = _fetch(url)
    if resp is None:
        return []
    try:
        companies = _extract(kind, resp.text, url)
    except Exception as exc:
        print(f"[portfolio] parse failed ({name}): {exc}", file=sys.stderr)
        return []
    for c in companies:
        c.sources = [name]
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps([asdict(c) for c in companies]), encoding="utf-8")
    except Exception:
        pass
    return companies


def merge_companies(lists: list[list[Company]]) -> list[Company]:
    by_key: dict[str, Company] = {}
    for companies in lists:
        for c in companies:
            key = registrable_domain(c.website) or norm(c.name)
            if not key:
                continue
            alt = norm(c.name)
            hit = by_key.get(key) or by_key.get(alt)
            if hit:
                hit.sources = sorted(set(hit.sources) | set(c.sources))
                if not hit.website and c.website:
                    hit.website = c.website
                continue
            by_key[key] = c
            if alt and alt != key:
                by_key.setdefault(alt, c)
    unique: list[Company] = []
    seen_ids: set[int] = set()
    for c in by_key.values():
        if id(c) not in seen_ids:
            seen_ids.add(id(c))
            unique.append(c)
    return unique


# ---------------------------------------------------------------------------
# Probing
# ---------------------------------------------------------------------------

_ASHBY_ORG_Q = ("query ApiOrganizationFromHostedJobsPageName($organizationHostedJobsPageName: String!) "
                "{ organization: organizationFromHostedJobsPageName(organizationHostedJobsPageName: "
                "$organizationHostedJobsPageName) { name publicWebsite } }")


def _get(url: str, **kw) -> requests.Response | None:
    for attempt in range(2):
        try:
            r = requests.get(url, headers=_UA, timeout=TIMEOUT, **kw)
            if r.status_code == 429:
                time.sleep(2 + attempt * 3)
                continue
            return r
        except Exception:
            time.sleep(1)
    return None


def probe_ashby(slug: str, company: Company) -> list[dict] | None:
    r = _get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    if r is None or r.status_code != 200:
        return None
    try:
        jobs = r.json().get("jobs")
    except Exception:
        return None
    if not jobs:
        return None
    try:
        org = requests.post(
            "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiOrganizationFromHostedJobsPageName",
            json={"operationName": "ApiOrganizationFromHostedJobsPageName",
                  "variables": {"organizationHostedJobsPageName": slug}, "query": _ASHBY_ORG_Q},
            headers=_UA, timeout=TIMEOUT,
        ).json()["data"]["organization"] or {}
    except Exception:
        org = {}
    site = registrable_domain(org.get("publicWebsite") or "")
    want = registrable_domain(company.website)
    if (want and site and want == site) or name_matches(company, org.get("name") or ""):
        return [{"title": j.get("title", ""), "location": j.get("location", "")} for j in jobs]
    return None


def probe_greenhouse(slug: str, company: Company) -> list[dict] | None:
    r = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
    if r is None or r.status_code != 200:
        return None
    try:
        board_name = r.json().get("name") or ""
    except Exception:
        return None
    if not name_matches(company, board_name):
        return None
    j = _get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    try:
        jobs = j.json().get("jobs", []) if j is not None and j.status_code == 200 else []
    except Exception:
        jobs = []
    if not jobs:
        return None
    return [{"title": x.get("title", ""), "location": (x.get("location") or {}).get("name", "")} for x in jobs]


def probe_lever(slug: str, company: Company) -> list[dict] | None:
    if norm(slug) != norm(company.name) or len(norm(slug)) < 5:
        return None
    r = _get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
    if r is None or r.status_code != 200:
        return None
    try:
        jobs = r.json()
    except Exception:
        return None
    if not isinstance(jobs, list) or not jobs:
        return None
    name = company.name.lower()
    text = " ".join((p.get("descriptionPlain") or "") + " " + (p.get("additionalPlain") or "")
                    for p in jobs[:5]).lower()
    if name not in text:
        return None
    return [{"title": p.get("text", ""), "location": (p.get("categories") or {}).get("location", "")}
            for p in jobs]


PROBES = (("as", probe_ashby), ("gh", probe_greenhouse), ("lv", probe_lever))

_ENG = re.compile(r"engineer|software|developer|data|machine learning|\bml\b|\bai\b|research|scien", re.I)


def us_engineering_count(jobs: list[dict]) -> int:
    try:
        from .classifier import is_us_location
    except Exception:  # pragma: no cover
        def is_us_location(_loc: str) -> bool:
            return True
    n = 0
    for j in jobs:
        loc = j.get("location") or ""
        if _ENG.search(j.get("title") or "") and (not loc or is_us_location(loc) or "remote" in loc.lower()):
            n += 1
    return n


def known_slugs() -> dict[str, set[str]]:
    known: dict[str, set[str]] = {"as": set(), "gh": set(), "lv": set()}
    for kind in known:
        try:
            known[kind] |= {s.lower() for s in json.loads((DATA / f"{kind}_slugs.json").read_text())}
        except Exception:
            pass
    try:
        from . import config
        known["as"] |= {s.lower() for s in config.ATS_ASHBY_BOARDS}
        known["gh"] |= {s.lower() for s in config.ATS_GREENHOUSE_BOARDS}
        known["lv"] |= {s.lower() for s in config.ATS_LEVER_BOARDS}
    except Exception:
        pass
    for kind, slugs in load_portfolio_slugs().items():
        known[kind] |= {s.lower() for s in slugs}
    return known


def _load_probe_cache() -> dict[str, dict]:
    try:
        raw = json.loads(PROBE_CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    now = time.time()
    return {k: v for k, v in raw.items() if now - v.get("at", 0) < PROBE_TTL_SEC}


def probe_company(company: Company, known: dict[str, set[str]], cache: dict[str, dict]) -> dict | None:
    """First validated board for this company, or None. Never raises."""
    cands = candidates(company)
    # Already crawled under any candidate: nothing new to find.
    for kind in known:
        if any(c.lower() in known[kind] for c in cands):
            return None
    ck = norm(company.name) + "|" + registrable_domain(company.website)
    if ck in cache:
        return cache[ck].get("hit")
    hit = None
    try:
        for kind, fn in PROBES:
            for slug in cands:
                jobs = fn(slug, company)
                if jobs:
                    hit = {"ats": kind, "slug": slug, "jobs": len(jobs),
                           "us_eng_jobs": us_engineering_count(jobs)}
                    break
            if hit:
                break
    except Exception:
        hit = None
    cache[ck] = {"hit": hit, "at": time.time()}
    return hit


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def load_portfolio_slugs() -> dict[str, list[str]]:
    """{'as': [...], 'gh': [...], 'lv': [...]}; empty lists when absent. Never raises."""
    try:
        raw = json.loads(SLUGS_PATH.read_text(encoding="utf-8"))
        return {k: list(raw.get(k, [])) for k in ("as", "gh", "lv")}
    except Exception:
        return {"as": [], "gh": [], "lv": []}


def startup_boards() -> set[tuple[str, str]]:
    """(kind, slug) pairs found through a portfolio -- provenance for callers
    that want to prefer startups. Never raises."""
    try:
        rows = json.loads(COMPANIES_PATH.read_text(encoding="utf-8"))
        return {(r["ats"], r["slug"].lower()) for r in rows if r.get("ats") and r.get("slug")}
    except Exception:
        return set()


def run(sources: list[str], *, dry_run: bool = False, refresh: bool = False) -> dict:
    lists = []
    per_source: dict[str, int] = {}
    for name in sources:
        companies = load_source(name, refresh=refresh)
        per_source[name] = len(companies)
        lists.append(companies)
        print(f"[portfolio] {name}: {len(companies)} companies", file=sys.stderr)
    companies = merge_companies(lists)
    known = known_slugs()
    cache = _load_probe_cache()

    hits: list[tuple[Company, dict]] = []
    with cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(probe_company, c, known, cache): c for c in companies}
        for f in cf.as_completed(futs):
            try:
                hit = f.result()
            except Exception:
                hit = None
            if hit:
                hits.append((futs[f], hit))

    new = {"as": [], "gh": [], "lv": []}
    for _c, h in hits:
        if h["slug"] not in new[h["ats"]]:
            new[h["ats"]].append(h["slug"])
    summary = {
        "companies_per_source": per_source,
        "companies_unique": len(companies),
        "new_boards": {k: len(v) for k, v in new.items()},
        "new_boards_with_us_eng": sum(1 for _c, h in hits if h["us_eng_jobs"] > 0),
    }
    if dry_run:
        summary["sample"] = [f"{c.name} -> {h['ats']}:{h['slug']} ({h['us_eng_jobs']} US eng)"
                             for c, h in hits[:25]]
        return summary

    if LOCK.exists():
        summary["written"] = False
        summary["note"] = "run lock held; data/ not written"
        return summary

    existing = load_portfolio_slugs()
    for k in existing:
        existing[k] = sorted(set(existing[k]) | set(new[k]))
    DATA.mkdir(parents=True, exist_ok=True)
    SLUGS_PATH.write_text(json.dumps(existing, indent=1), encoding="utf-8")
    try:
        prior = json.loads(COMPANIES_PATH.read_text(encoding="utf-8"))
    except Exception:
        prior = []
    seen = {(r.get("ats"), r.get("slug")) for r in prior}
    for c, h in hits:
        if (h["ats"], h["slug"]) not in seen:
            prior.append({"company": c.name, "sources": c.sources, "website": c.website,
                          "ats": h["ats"], "slug": h["slug"], "jobs": h["jobs"],
                          "us_eng_jobs": h["us_eng_jobs"]})
    COMPANIES_PATH.write_text(json.dumps(prior, indent=1), encoding="utf-8")
    PROBE_CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")
    summary["written"] = True
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jobbot.portfolio_discovery")
    ap.add_argument("--sources", default=",".join(SOURCES))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--refresh", action="store_true", help="ignore the 7-day source cache")
    args = ap.parse_args(argv)
    sources = [s.strip() for s in args.sources.split(",") if s.strip() in SOURCES]
    print(json.dumps(run(sources, dry_run=args.dry_run, refresh=args.refresh), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
