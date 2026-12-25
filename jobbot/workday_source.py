"""Direct Workday discovery through Workday's public CXS JSON endpoints.

Added 2026-09-27. Until now Workday jobs reached the pipeline only through the
community lists (Simplify, SpeedyApply, zshah): company + title + link, no
description. The ranker then scored a posting at NVIDIA or Adobe on its title
alone. Workday postings are, if anything, the more reliable ones (large
established employers), they must not be ranked low for want of text, and
ranking happens only AFTER the full posting has been read.

So this module crawls the career sites directly. Every Workday career site
(`https://{tenant}.wd{N}.myworkdayjobs.com/{site}`) is backed by two public,
unauthenticated JSON endpoints, verified live 2026-09-27:

  search  POST https://{host}/wday/cxs/{tenant}/{site}/jobs
          {"appliedFacets": {}, "limit": 20, "offset": n, "searchText": "..."}
          -> {"total": N (first page only; 0 on later pages),
              "jobPostings": [{"title", "externalPath", "locationsText",
                               "postedOn", "bulletFields": [reqId]}]}
          Relevance-ordered when searchText is set; limit is capped at 20.
  detail  GET  https://{host}/wday/cxs/{tenant}/{site}{externalPath}
          -> {"jobPostingInfo": {"title", "jobDescription" (HTML), "location",
              "additionalLocations", "startDate" (ISO date), "timeType",
              "jobReqId", "externalUrl", "country": {"id", "descriptor"}, ...},
              "hiringOrganization": {"name"}}

  A wrong site answers 404; a wrong tenant or data-centre host answers 422.
  The `wd3.myworkdaysite.com/recruiting/{tenant}/{site}` shape uses the same
  API at `https://wd3.myworkdaysite.com/wday/cxs/{tenant}/{site}`.

Which sites to crawl lives in the versioned registry `jobbot/workday_tenants.json`
(format in docs/workday-discovery.md; other agents add tenants with
`add_tenants`). Job details are cached in data/workday_cache.jsonl so an
unchanged posting is not re-fetched every night.

Read-only: nothing here signs in, applies or submits. Never raises to the
pipeline -- a failed tenant costs that tenant's rows, nothing else.

CLI:
  python -m jobbot.workday_source crawl [--budget S] [--tenants N] [--out FILE]
  python -m jobbot.workday_source seed [--verify]   # mine URLs already on disk
  python -m jobbot.workday_source verify [--all]    # re-probe registry entries
  python -m jobbot.workday_source add HOST SITE COMPANY [--source S]
"""
from __future__ import annotations

import collections
import concurrent.futures as cf
import datetime as _dt
import hashlib
import html
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from . import ats_client, config, personal_config, portals

REPO = Path(__file__).resolve().parent.parent
REGISTRY_PATH = Path(__file__).resolve().parent / "workday_tenants.json"
CACHE_PATH = REPO / "data" / "workday_cache.jsonl"

REGISTRY_VERSION = 1
#: Workday's own id for the United States country object. The same id on every
#: tenant (it is a Workday reference id, not a per-tenant one).
US_COUNTRY_ID = "bc33aa3152ec42d4995f4791a106ed09"
DESCRIPTION_SOURCE = "workday_cxs"

_PAGE = 20                    # Workday refuses larger pages
_TIMEOUT = (10, 30)           # (connect, read) seconds
_RETRIES = 3                  # after the first try
_SPACING = (0.2, 0.6)         # jittered gap between request starts, per host

#: Printed summary of the last fetch_jobs() call, for the caller's log.
last_summary: dict = {}


def _log(msg: str) -> None:
    print(f"[workday] {msg}", file=sys.stderr)


def _under_test_runner() -> bool:
    return "unittest" in sys.modules or "_pytest" in sys.modules


# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

_LOCALE = re.compile(r"^[a-z]{2}(?:-[a-z0-9]{2,4})?$", re.I)
_NOT_SITE = {"wday", "job", "details", "login", "apply", "userhome", "recruiting", "cxs", "jobs"}


def parse_url(url: str) -> dict | None:
    """{tenant, host, site, path} for a Workday URL, or None.

    `path` is the CXS externalPath ("/job/<loc>/<slug>") when the URL names a
    posting, else "". Handles the locale prefix (`/en-US/`), both host shapes,
    and a trailing `/apply`.
    """
    raw = (url or "").strip()
    if portals.portal_of(raw) != "workday":
        return None
    p = urlsplit(raw)
    host = (p.hostname or "").lower()
    parts = [x for x in (p.path or "").split("/") if x]
    if parts and _LOCALE.match(parts[0]) and parts[0].lower() not in _NOT_SITE:
        parts = parts[1:]
    if host.endswith("myworkdaysite.com"):
        if len(parts) < 3 or parts[0].lower() != "recruiting":
            return None
        tenant, rest = parts[1].lower(), parts[2:]
    else:
        labels = host.split(".")
        if len(labels) < 4 or not labels[1].startswith("wd"):
            return None
        tenant, rest = labels[0], parts
    if not rest or rest[0].lower() in _NOT_SITE or _LOCALE.match(rest[0]):
        return None
    site = rest[0]
    path = ""
    tail = [x for x in rest[1:] if x.lower() != "apply"]
    if len(tail) >= 2 and tail[0].lower() == "job":
        path = "/" + "/".join(tail)
    return {"tenant": tenant, "host": host, "site": site, "path": path}


def cxs_base(entry: dict) -> str:
    return f"https://{entry['host']}/wday/cxs/{entry['tenant']}/{entry['site']}"


def public_url(entry: dict, external_path: str) -> str:
    """The public posting URL the Workday apply workers open."""
    if entry["host"].endswith("myworkdaysite.com"):
        return f"https://{entry['host']}/recruiting/{entry['tenant']}/{entry['site']}{external_path}"
    return f"https://{entry['host']}/{entry['site']}{external_path}"


def entry_key(entry: dict) -> tuple[str, str]:
    return (str(entry.get("host", "")).lower(), str(entry.get("site", "")).lower())


# ---------------------------------------------------------------------------
# Registry: jobbot/workday_tenants.json
# ---------------------------------------------------------------------------

#: Crawl order: tenants tied to real applications first, then curated large
#: employers, then everything mined from the community lists. A source this
#: map does not know sorts with "curated" (another agent's list is curated).
SOURCE_PRIORITY = {"accounts": 0, "sent": 0, "attempts": 0, "queue": 1, "seed": 1, "curated": 2,
                   "speedyapply": 3, "zshah": 3, "ambicuity": 3, "simplify": 4}


def _today() -> str:
    return _dt.date.today().isoformat()


def load_registry(path: Path | None = None) -> list[dict]:
    """Registry entries. Never raises: an unreadable file is an empty registry."""
    try:
        data = json.loads(Path(path or REGISTRY_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _log(f"registry unreadable ({exc}); no tenants")
        return []
    out = []
    for e in data.get("tenants", []) if isinstance(data, dict) else []:
        if isinstance(e, dict) and e.get("host") and e.get("tenant") and e.get("site"):
            out.append(e)
    return out


def save_registry(entries: list[dict], path: Path | None = None) -> None:
    entries = sorted(entries, key=lambda e: (e["tenant"], e["host"], e["site"].lower()))
    doc = {
        "version": REGISTRY_VERSION,
        "about": "Workday career sites crawled directly by jobbot/workday_source.py. "
                 "One entry per (host, site). Format: docs/workday-discovery.md.",
        "tenants": entries,
    }
    path = Path(path or REGISTRY_PATH)
    tmp = path.with_suffix(".json.tmp")
    # One entry per line: a readable, mergeable diff when agents add tenants.
    order = ("tenant", "host", "site", "company", "source", "added", "status", "checked", "jobs_total")
    tidy = [{**{k: e.get(k) for k in order}, **{k: v for k, v in e.items() if k not in order}}
            for e in doc["tenants"]]
    body = ",\n".join("  " + json.dumps(e, ensure_ascii=False) for e in tidy)
    text = (f'{{\n "version": {doc["version"]},\n "about": {json.dumps(doc["about"])},\n'
            f' "tenants": [\n{body}\n ]\n}}\n')
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def make_entry(url_or_host: str, site: str = "", company: str = "", source: str = "",
               tenant: str = "") -> dict | None:
    """A registry entry from a Workday URL, or from host + site. None if unusable."""
    if site:
        host = urlsplit(url_or_host if "//" in url_or_host else f"//{url_or_host}").hostname or ""
        host = host.lower()
        if not tenant:
            tenant = host.split(".")[0] if host.endswith("myworkdayjobs.com") else ""
        if not (host and tenant and portals.portal_of(f"https://{host}/") == "workday"):
            return None
        got = {"tenant": tenant.lower(), "host": host, "site": site}
    else:
        got = parse_url(url_or_host)
        if not got:
            return None
    return {"tenant": got["tenant"], "host": got["host"], "site": got["site"],
            "company": company.strip() or _prettify(got["tenant"]), "source": source or "manual",
            "added": _today(), "status": "unchecked", "checked": "", "jobs_total": None}


def add_tenants(new: list[dict], path: Path | None = None, save: bool = True) -> tuple[list[dict], int]:
    """Merge entries (from make_entry, or dicts with host/site/tenant/company/
    source) into the registry, keyed by (host, site) case-insensitively.
    Existing entries keep their fields, except that a real company name
    replaces a prettified tenant slug. Returns (registry, number added)."""
    reg = load_registry(path)
    index = {entry_key(e): e for e in reg}
    added = 0
    for e in new:
        if not (e and e.get("host") and e.get("site") and e.get("tenant")):
            continue
        k = entry_key(e)
        if k in index:
            old = index[k]
            if e.get("company") and old.get("company") == _prettify(old["tenant"]):
                old["company"] = e["company"]
            continue
        full = {"company": _prettify(e["tenant"]), "source": "manual", "added": _today(),
                "status": "unchecked", "checked": "", "jobs_total": None}
        full.update({k2: v for k2, v in e.items() if v not in (None, "")})
        index[k] = full
        reg.append(full)
        added += 1
    if save and (added or new):
        save_registry(reg, path)
    return reg, added


def _prettify(tenant: str) -> str:
    return " ".join(re.split(r"[-_.]+", tenant or "")).strip().title()


# ---------------------------------------------------------------------------
# HTTP: ats_client's per-host gate, backoff and retry policy (jittered gaps,
# <= WORKDAY_PER_HOST in flight per host, Retry-After honoured). Refuses the
# network under a test runner.
#
# The one thing not shared is the requests.Session object itself. ats_client's
# is pooled for three API hosts (pool_connections=8); the Workday crawl talks
# to ~1,600 hosts, 16 at a time, and through an 8-pool LRU every request would
# evict another tenant's connection and pay a fresh TLS handshake. Same
# settings otherwise: no cookies, no adapter-level retries, same User-Agent.
# ---------------------------------------------------------------------------

class WorkdayError(Exception):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


_lock = threading.Lock()
_gates: dict[str, "ats_client._HostGate"] = {}
_session: requests.Session | None = None


def _gate(host: str):
    with _lock:
        g = _gates.get(host)
        if g is None:
            g = _gates[host] = ats_client._HostGate(personal_config.WORKDAY_PER_HOST, _SPACING)
        return g


def _get_session() -> requests.Session:
    global _session
    with _lock:
        if _session is None:
            from http.cookiejar import DefaultCookiePolicy

            from requests.adapters import HTTPAdapter

            s = requests.Session()
            s.headers.update(ats_client._UA)
            s.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
            workers = max(1, personal_config.WORKDAY_WORKERS)
            adapter = HTTPAdapter(pool_connections=4 * workers,
                                  pool_maxsize=max(2, personal_config.WORKDAY_PER_HOST),
                                  max_retries=0)
            s.mount("https://", adapter)
            _session = s
        return _session


def _sleep(seconds: float) -> None:  # patched in tests
    ats_client._sleep(seconds)


def _http(method: str, url: str, body: dict | None = None) -> requests.Response:
    """The one real network call. Tests patch this (or `_request`)."""
    if _under_test_runner() and os.environ.get("JOBBOT_WORKDAY_ALLOW_NETWORK_IN_TESTS") != "1":
        raise RuntimeError(f"network disabled under a test runner ({method} {url})")
    s = _get_session()
    if method == "POST":
        return s.post(url, json=body or {}, timeout=_TIMEOUT)
    return s.get(url, timeout=_TIMEOUT)


def _request(method: str, url: str, body: dict | None = None) -> dict:
    """JSON from one CXS call. Raises WorkdayError (.status set for a 4xx).

    Same loop as ats_client._get: the host slot is released while backing
    off, so one throttled tenant does not hold a slot another could use.
    """
    gate = _gate(urlsplit(url).hostname or "")
    last = ""
    for attempt in range(_RETRIES + 1):
        resp = None
        with gate.sem:
            gate.wait_turn()
            try:
                resp = _http(method, url, body)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = type(exc).__name__
            else:
                if resp.status_code not in ats_client._RETRY_STATUS:
                    if resp.status_code >= 400:
                        raise WorkdayError(f"HTTP {resp.status_code}", resp.status_code)
                    try:
                        return resp.json()
                    except ValueError:
                        raise WorkdayError("not JSON", resp.status_code)
                last = f"HTTP {resp.status_code}"
        if attempt < _RETRIES:
            _sleep(ats_client._backoff(attempt, resp))
    raise WorkdayError(f"{last} after {_RETRIES + 1} tries")


def search(entry: dict, text: str, offset: int = 0, limit: int = _PAGE) -> tuple[int, list[dict]]:
    data = _request("POST", cxs_base(entry) + "/jobs",
                    {"appliedFacets": {}, "limit": limit, "offset": offset, "searchText": text})
    return int(data.get("total") or 0), list(data.get("jobPostings") or [])


def detail(entry: dict, external_path: str) -> dict:
    data = _request("GET", cxs_base(entry) + external_path)
    info = data.get("jobPostingInfo") or {}
    if not info:
        raise WorkdayError("no jobPostingInfo")
    return info


# ---------------------------------------------------------------------------
# Filters and row building
# ---------------------------------------------------------------------------

def title_rank(title: str) -> int:
    """2 = labelled early career (intern / new grad keyword), 1 = unlabeled
    engineering/data title with no seniority marker in a target domain,
    0 = not worth fetching. Mirrors what discover_rows will admit."""
    from . import classifier, early_career

    t = (title or "").strip()
    if not t or classifier.should_drop_title(t):
        return 0
    if classifier.detect_job_type(t, ""):
        # Labelled, but "Merchandising Intern" is not a target: the same role-domain
        # test personal.filter_rows applies later, applied before the fetch.
        c = classifier.classify(t, "")
        return 2 if c is not None and c.role_domain in personal_config.TARGET_ROLE_DOMAINS else 0
    if not early_career._ENG_TITLE.search(t) or early_career._SENIOR.search(t) \
            or early_career._YEARS.search(t):
        return 0
    # Unlike a startup board, an unlevelled "Software Engineer" at a large
    # Workday employer is usually a mid-level req. Fetch an unlabeled title
    # only when it names the entry level: "Engineer I", "Associate ...".
    if not (_LEVEL_ONE_WORD.search(t) or _LEVEL_ONE_NUM.search(t)):
        return 0
    domains = classifier.real_role_domains_in(t)
    return 1 if domains and domains[0] in personal_config.TARGET_ROLE_DOMAINS else 0


_LEVEL_ONE_WORD = re.compile(
    r"\b(associate|junior|jr|entry|graduate|grad|apprentice|trainee|rotational|"
    r"development program|level\s*1|l1)\b", re.I)
#: A standalone roman or arabic one: "Engineer I", "Engineer 1", "SWE I (Remote)".
_LEVEL_ONE_NUM = re.compile(r"(?<![A-Za-z0-9/])(?:I|1)(?![A-Za-z0-9/+])")


_MULTI = re.compile(r"^\s*\d+\s+locations?\s*$", re.I)


def maybe_us(locations_text: str) -> bool:
    """Search-listing location check. "3 Locations" is undecided -> True.
    A UK location passes too while UK roles are wanted (config.include_uk());
    run_personal.region_of then applies the profile's UK job types / domains."""
    from .classifier import is_uk_location, is_us_location

    t = (locations_text or "").strip()
    return (not t or bool(_MULTI.match(t)) or is_us_location(t)
            or (config.include_uk() and is_uk_location(t)))


def _uk_location(info: dict) -> str | None:
    """The posting's UK location string, or None. Only with config.include_uk()."""
    from .classifier import is_uk_location

    if not config.include_uk():
        return None
    primary = str(info.get("location") or "").strip()
    country = info.get("country") or {}
    req_country = ((info.get("jobRequisitionLocation") or {}).get("country") or {})
    alpha2 = str(req_country.get("alpha2Code") or country.get("alpha2Code") or "").upper()
    descriptor = str(country.get("descriptor") or req_country.get("descriptor") or "")
    if alpha2 == "GB" or descriptor.startswith("United Kingdom"):
        if primary and is_uk_location(primary):
            return primary
        return f"{primary}, United Kingdom" if primary else "United Kingdom"
    if not (alpha2 or descriptor) and primary and is_uk_location(primary):
        return primary
    return None


def _us_location(info: dict) -> str | None:
    """The posting's US location string, or None if it is not a US job."""
    from .classifier import is_us_location

    primary = str(info.get("location") or "").strip()
    country = info.get("country") or {}
    req_country = ((info.get("jobRequisitionLocation") or {}).get("country") or {})
    cid = country.get("id") or req_country.get("id") or ""
    alpha2 = str(req_country.get("alpha2Code") or country.get("alpha2Code") or "").upper()
    descriptor = str(country.get("descriptor") or req_country.get("descriptor") or "")
    known = bool(cid or alpha2 or descriptor)
    if cid == US_COUNTRY_ID or alpha2 == "US" or descriptor.startswith("United States"):
        if primary and is_us_location(primary):
            return primary
        return f"{primary}, United States" if primary else "United States"
    for extra in info.get("additionalLocations") or []:
        if isinstance(extra, str) and extra.strip() and is_us_location(extra) \
                and not _MULTI.match(extra):
            return extra.strip()
    if not known and primary and is_us_location(primary):
        return primary
    return None


_BLOCK = re.compile(r"(?i)<\s*(br\s*/?|/p|/div|/li|/h[1-6]|/ul|/ol|/tr)\s*>")
_LI = re.compile(r"(?i)<\s*li[^>]*>")
_TAG = re.compile(r"<[^>]+>")


def html_to_text(raw: str) -> str:
    if not raw:
        return ""
    text = _LI.sub("\n- ", _BLOCK.sub("\n", raw))
    text = html.unescape(_TAG.sub(" ", text)).replace("\xa0", " ")
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


_AGO = re.compile(r"(\d+)\+?\s+days?\s+ago", re.I)


def posted_date(info: dict, today: _dt.date | None = None) -> str:
    """ISO date: Workday's startDate, else the relative 'Posted N Days Ago'."""
    raw = str(info.get("startDate") or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
        return raw[:10]
    today = today or _dt.date.today()
    rel = str(info.get("postedOn") or "").lower()
    if "today" in rel:
        return today.isoformat()
    if "yesterday" in rel:
        return (today - _dt.timedelta(days=1)).isoformat()
    m = _AGO.search(rel)
    if m:
        return (today - _dt.timedelta(days=int(m.group(1)))).isoformat()
    return ""


def job_from_detail(entry: dict, info: dict, external_path: str) -> dict | None:
    """A discovery row (ats_client's normalized shape) or None for a non-US
    posting. The description is the full posting as plain text."""
    location = _us_location(info) or _uk_location(info)
    if location is None:
        return None
    from .locations import normalize_location

    description = html_to_text(str(info.get("jobDescription") or ""))
    loc, arrangement = normalize_location(location, description)
    req = str(info.get("jobReqId") or "").strip()
    slug = external_path.rstrip("/").rsplit("/", 1)[-1]
    url = str(info.get("externalUrl") or "").strip() or public_url(entry, external_path)
    return {
        "job_id": f"wd::{entry['tenant']}::{req or slug}",
        "source": "workday",
        "portal": "workday",
        "title": str(info.get("title") or "").strip(),
        "company": entry.get("company") or _prettify(entry["tenant"]),
        "apply_url": url,
        "location": loc,
        "arrangement": arrangement,
        "sponsorship": "unknown",
        "date_posted": posted_date(info),
        "description": description,
        "description_source": DESCRIPTION_SOURCE,
        "department": "",
        "team": "",
        "commitment": str(info.get("timeType") or ""),
        "req_id": req,
        "workday_tenant": entry["tenant"],
    }


# ---------------------------------------------------------------------------
# Detail cache: data/workday_cache.jsonl, keyed by portals.job_key
# ---------------------------------------------------------------------------

def _cache_key(url: str) -> str:
    return portals.job_key(url)


def read_cache(path: Path | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        lines = Path(path or CACHE_PATH).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("key"):
            key = _upgrade_key(str(r["key"]))
            out[key] = dict(r, key=key)
    return out


def _upgrade_key(key: str) -> str:
    """A cache key written before job_key moved to (tenant, requisition),
    2026-10-09: `wd:<tenant>:<slug>` -> `wd:<tenant>:<req>`. Re-keyed on read so
    the change does not cost a night of re-fetching every cached posting
    (non-US ones included, which are cached as None and have no URL to re-key
    from). Current keys pass through unchanged."""
    head, sep, slug = key.rpartition(":")
    if not sep or not head.startswith("wd:"):
        return key
    req = portals.workday_req(slug)
    return f"{head}:{req}" if req else key


def write_cache(cache: dict[str, dict], path: Path | None = None, today: str | None = None) -> None:
    """Keep entries fetched within 4x WORKDAY_CACHE_DAYS. Never raises."""
    try:
        today = today or _today()
        keep_days = max(1, personal_config.WORKDAY_CACHE_DAYS) * 4
        cutoff = (_dt.date.fromisoformat(today) - _dt.timedelta(days=keep_days)).isoformat()
        path = Path(path or CACHE_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(json.dumps(v) + "\n" for v in cache.values()
                               if str(v.get("fetched_at", "")) >= cutoff), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:
        _log(f"could not write the detail cache ({exc})")


def _fresh(rec: dict | None, today: str) -> bool:
    if not rec or not rec.get("fetched_at"):
        return False
    try:
        age = (_dt.date.fromisoformat(today) - _dt.date.fromisoformat(rec["fetched_at"])).days
    except ValueError:
        return False
    return age < max(1, personal_config.WORKDAY_CACHE_DAYS)


# ---------------------------------------------------------------------------
# The crawl
# ---------------------------------------------------------------------------

class _Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.c = collections.Counter()
        self.failed: dict[str, str] = {}

    def add(self, **kw):
        with self.lock:
            self.c.update(kw)


def _crawl_tenant(entry: dict, terms: list[str], deadline: float, cache: dict[str, dict],
                  cache_lock: threading.Lock, stats: _Stats, today: str) -> list[dict]:
    """Rows for one registry entry. Raises WorkdayError when the site itself
    is unreachable (the first request fails).

    The first request is an empty search: it proves the site is up and gives
    its size. A site with at most WORKDAY_LIST_ALL_MAX postings is simply
    listed in full (a few pages, cheaper than one search per term and misses
    nothing). A larger one is searched per term, relevance-ordered, stopping
    a term at the first page that adds no new candidate.
    """
    seen: set[str] = set()
    cands: list[tuple[int, dict]] = []

    def take(postings: list[dict]) -> int:
        new = 0
        for p in postings:
            path = str(p.get("externalPath") or "")
            if not path or path in seen:
                continue
            seen.add(path)
            stats.add(postings_seen=1)
            rank = title_rank(str(p.get("title") or ""))
            if rank and maybe_us(str(p.get("locationsText") or "")):
                cands.append((rank, p))
                new += 1
        return new

    total, postings = search(entry, "", 0)  # raises -> tenant failed
    stats.add(search_requests=1)
    take(postings)
    if total <= personal_config.WORKDAY_LIST_ALL_MAX:
        offset = _PAGE
        while offset < total and postings:
            if time.monotonic() > deadline:
                stats.add(tenants_cut_by_budget=1)
                break
            try:
                _t, postings = search(entry, "", offset)
            except WorkdayError:
                stats.add(search_errors=1)
                break
            stats.add(search_requests=1)
            take(postings)
            offset += _PAGE
        return _details(entry, cands, deadline, cache, cache_lock, stats, today)

    for term in terms:
        for page in range(max(1, personal_config.WORKDAY_MAX_PAGES)):
            if time.monotonic() > deadline:
                stats.add(tenants_cut_by_budget=1)
                return _details(entry, cands, deadline, cache, cache_lock, stats, today)
            try:
                total, postings = search(entry, term, offset=page * _PAGE)
            except WorkdayError:
                stats.add(search_errors=1)
                break
            stats.add(search_requests=1)
            new = take(postings)
            if len(postings) < _PAGE or new == 0 or (page == 0 and total <= _PAGE):
                break
    return _details(entry, cands, deadline, cache, cache_lock, stats, today)


def _details(entry, cands, deadline, cache, cache_lock, stats, today) -> list[dict]:
    """Fetch (or reuse cached) full postings for the candidates, labelled
    early-career titles first, up to the per-tenant cap."""
    cands.sort(key=lambda rp: -rp[0])
    rows: list[dict] = []
    fetched = 0
    stats.add(candidates=len(cands))
    for _rank, p in cands:
        path = str(p["externalPath"])
        key = _cache_key(public_url(entry, path))
        with cache_lock:
            rec = cache.get(key)
        if _fresh(rec, today):
            stats.add(cache_hits=1)
            job = rec.get("job")
            if job:
                job = dict(job, company=entry.get("company") or job.get("company", ""))
                rows.append(job)
            continue
        if fetched >= personal_config.WORKDAY_MAX_DETAILS_PER_TENANT or time.monotonic() > deadline:
            stats.add(details_skipped_cap=1)
            continue
        fetched += 1
        try:
            info = detail(entry, path)
        except WorkdayError:  # closed since it was listed, or unreachable
            stats.add(detail_errors=1)
            continue
        stats.add(details_fetched=1)
        job = job_from_detail(entry, info, path)
        with cache_lock:  # a non-US posting is cached as None: not re-fetched
            cache[key] = {"key": key, "job": job, "fetched_at": today}
        if job:
            rows.append(job)
    return rows


def _order(entries: list[dict], today: str) -> list[dict]:
    """Priority by source; within a priority, a daily rotation so that a
    budget cut does not starve the same tenants every night."""
    def k(e):
        pri = SOURCE_PRIORITY.get(str(e.get("source", "")).split(",")[0].strip(), 2)
        spin = hashlib.sha1(f"{today}|{e['host']}|{e['site']}".encode()).hexdigest()
        return (pri, spin)
    return sorted(entries, key=k)


def fetch_jobs(entries: list[dict] | None = None, *, terms: list[str] | None = None,
               budget_sec: float | None = None, workers: int | None = None,
               cache_path: Path | None = None, max_tenants: int | None = None,
               health=None) -> list[dict]:
    """Crawl every live registry entry; return US early-career rows with full
    descriptions, deduplicated by job_id. Never raises."""
    global last_summary
    t0 = time.monotonic()
    today = _today()
    try:
        if entries is None:
            if _under_test_runner():  # tests pass their own entries
                last_summary = {"skipped": "test runner"}
                return []
            entries = load_registry()
        # jobs_total == 0 is a site that was empty when last verified
        # (`verify` re-checks it); None means never checked, so crawl it.
        live = [e for e in entries if e.get("status") != "dead" and e.get("enabled", True)
                and e.get("jobs_total") != 0]
        if health is None:
            health = _health()
        if health is not None:
            live = [e for e in live if not health.should_skip("wd", f"{e['host']}/{e['site']}")]
        live = _order(live, today)
        if max_tenants:
            live = live[:max_tenants]
        terms = list(terms or personal_config.WORKDAY_SEARCH_TERMS)
        budget = personal_config.WORKDAY_TIME_BUDGET_SEC if budget_sec is None else budget_sec
        deadline = t0 + budget
        use_cache = cache_path is not None or not _under_test_runner()
        cache = read_cache(cache_path) if use_cache else {}
        cache_lock = threading.Lock()
        stats = _Stats()

        def note(e: dict, what: str) -> None:
            if health is not None:
                with stats.lock:  # Health is not thread-safe
                    getattr(health, what)("wd", f"{e['host']}/{e['site']}")

        def one(e: dict) -> list[dict]:
            if time.monotonic() > deadline:
                stats.add(tenants_skipped_budget=1)
                return []
            stats.add(tenants_attempted=1)
            name = f"{e['tenant']}/{e['site']}"
            try:
                rows = _crawl_tenant(e, terms, deadline, cache, cache_lock, stats, today)
            except WorkdayError as exc:
                with stats.lock:
                    stats.failed[name] = str(exc)
                stats.add(tenants_failed=1)
                # 404 / 422 = the site or tenant is gone: board_health marks it
                # dead after 3 nights and rechecks it weekly, like a board slug.
                note(e, "record_404" if exc.status in (401, 404, 422) else "record_transient")
                return []
            except Exception as exc:  # a bug in one tenant never costs the rest
                with stats.lock:
                    stats.failed[name] = f"{type(exc).__name__}: {exc}"
                stats.add(tenants_failed=1)
                return []
            stats.add(tenants_ok=1)
            note(e, "record_ok")
            return rows

        out: dict[str, dict] = {}
        n_workers = max(1, workers or personal_config.WORKDAY_WORKERS)
        with cf.ThreadPoolExecutor(max_workers=n_workers) as ex:
            for rows in ex.map(one, live):
                for r in rows:
                    out.setdefault(r["job_id"], r)

        rows = list(out.values())
        within = personal_config.WORKDAY_POSTED_WITHIN_DAYS
        if within > 0:
            cutoff = (_dt.date.today() - _dt.timedelta(days=within)).isoformat()
            before = len(rows)
            rows = [r for r in rows if not r.get("date_posted") or r["date_posted"][:10] >= cutoff]
            stats.add(dropped_stale=before - len(rows))
        rows.sort(key=lambda r: r.get("date_posted", ""), reverse=True)
        if use_cache:
            write_cache(cache, cache_path, today)
        if health is not None:
            try:
                health.save()
            except Exception:
                pass
        c = stats.c
        last_summary = dict(c, rows=len(rows), registry=len(entries), live=len(live),
                            seconds=round(time.monotonic() - t0, 1), failed=dict(stats.failed))
        _log(f"tenants {c['tenants_ok']} ok / {c['tenants_failed']} failed / "
             f"{c['tenants_skipped_budget']} skipped (budget) of {len(live)}; "
             f"{c['search_requests']} searches, {c['postings_seen']} postings seen, "
             f"{c['candidates']} candidates, {c['details_fetched']} details fetched, "
             f"{c['cache_hits']} cached; {len(rows)} US row(s) with descriptions "
             f"in {last_summary['seconds']}s")
        return rows
    except Exception as exc:
        _log(f"crawl failed, no Workday rows this run: {exc}")
        last_summary = {"error": str(exc)}
        return []


def _health():
    """board_health.Health (data/board_health.json, shared with ats_client;
    Workday sites are kind "wd", slug "host/site"). None under tests."""
    if _under_test_runner():
        return None
    try:
        from . import board_health

        return board_health.Health()
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Descriptions for community-list Workday rows (scrape before rank)
# ---------------------------------------------------------------------------

def fill_descriptions(rows: list[dict], cache_path: Path | None = None,
                      budget_sec: float = 600.0, workers: int = 8) -> dict[str, int]:
    """Fetch the full posting for every Workday row that has no description.
    Mutates in place: sets `description` and `description_source`
    ("workday_cxs"). A posting that cannot be fetched (closed, unparseable
    URL, timeout) keeps no description, and the ranker's neutral prior applies
    to it. Never raises. Returns counts."""
    counts = {"filled": 0, "cached": 0, "failed": 0, "not_workday": 0}
    try:
        today = _today()
        use_cache = cache_path is not None or not _under_test_runner()
        cache = read_cache(cache_path) if use_cache else {}
        todo: list[tuple[dict, dict, str]] = []
        for r in rows:
            if (r.get("description") or "").strip():
                continue
            url = str(r.get("apply_url") or "")
            got = parse_url(url)
            if not got or not got["path"]:
                if portals.portal_of(url) == "workday":
                    counts["failed"] += 1
                else:
                    counts["not_workday"] += 1
                continue
            key = _cache_key(url)
            rec = cache.get(key)
            if _fresh(rec, today) and (rec.get("job") or {}).get("description"):
                r["description"] = rec["job"]["description"]
                r["description_source"] = DESCRIPTION_SOURCE
                counts["cached"] += 1
                continue
            entry = {"tenant": got["tenant"], "host": got["host"], "site": got["site"],
                     "company": r.get("company", "")}
            todo.append((r, entry, got["path"]))
        deadline = time.monotonic() + budget_sec
        lock = threading.Lock()

        def one(item):
            r, entry, path = item
            if time.monotonic() > deadline:
                return r, None
            try:
                info = detail(entry, path)
            except Exception:
                return r, None
            desc = html_to_text(str(info.get("jobDescription") or ""))
            with lock:
                job = job_from_detail(entry, info, path)
                if job:
                    cache[_cache_key(str(r.get("apply_url") or ""))] = {
                        "key": _cache_key(str(r.get("apply_url") or "")), "job": job,
                        "fetched_at": today}
            return r, desc

        if todo:
            with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
                for r, desc in ex.map(one, todo):
                    if desc:
                        r["description"] = desc
                        r["description_source"] = DESCRIPTION_SOURCE
                        counts["filled"] += 1
                    else:
                        counts["failed"] += 1
            if use_cache:
                write_cache(cache, cache_path, today)
    except Exception as exc:
        _log(f"description fill failed ({exc}); ranking with what we have")
    if counts["filled"] or counts["cached"] or counts["failed"]:
        _log(f"community Workday rows: {counts['filled']} fetched, {counts['cached']} cached, "
             f"{counts['failed']} unobtainable (ranked on the neutral prior)")
    return counts


def direct_keys(rows: list[dict]) -> set[str]:
    """Identity keys of direct-crawl rows, for dropping community copies."""
    keys: set[str] = set()
    for r in rows:
        jk = portals.job_key(r.get("apply_url", ""))
        if jk:
            keys.add(jk)
        if r.get("req_id") and r.get("workday_tenant"):
            keys.add(f"wdreq:{r['workday_tenant']}:{str(r['req_id']).lower()}")
    return keys


_REQ_TAIL = re.compile(r"_([a-z]*-?\d[\w-]*?)(?:-\d)?$", re.I)


def row_keys(row: dict) -> set[str]:
    """The keys `direct_keys` would give the same posting from another source."""
    url = str(row.get("apply_url") or "")
    keys = set()
    jk = portals.job_key(url)
    if jk:
        keys.add(jk)
    got = parse_url(url)
    if got and got["path"]:
        slug = got["path"].rstrip("/").rsplit("/", 1)[-1]
        m = _REQ_TAIL.search(slug)
        if m:
            keys.add(f"wdreq:{got['tenant']}:{m.group(1).lower()}")
    return keys


# ---------------------------------------------------------------------------
# Seeding the registry from what is already on disk
# ---------------------------------------------------------------------------

_URL_RX = re.compile(r"https?://[A-Za-z0-9.-]+\.(?:myworkdayjobs|myworkdaysite)\.com(?:/[^\s\"'<>)|\\]*)?")
_SPEEDY_ROW = re.compile(r"<strong>([^<]+)</strong>.*?(https?://[^\"]+myworkday[^\"]+)")


def _walk_json(obj, out: list[tuple[str, str]]) -> None:
    if isinstance(obj, dict):
        company = ""
        for k in ("company_name", "company", "companyName"):
            if isinstance(obj.get(k), str):
                company = obj[k]
                break
        for v in obj.values():
            if isinstance(v, str) and _URL_RX.search(v):
                out.append((v, company))
            elif isinstance(v, (dict, list)):
                _walk_json(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_json(v, out)


def seed_candidates(repo: Path | None = None) -> list[dict]:
    """Registry entries for every Workday site already seen on disk: the
    queue (+ .unranked), the sent ledger, attempts, applicant accounts, and
    the community lists' raw data. Company = most common name seen."""
    repo = Path(repo or REPO)
    found: list[tuple[str, str, str]] = []  # (url, company, source)

    def jsonl(path: Path, source: str):
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                got: list[tuple[str, str]] = []
                _walk_json(r, got)
                found.extend((u, c, source) for u, c in got)
        except OSError:
            pass

    jsonl(repo / "out/documents/accounts.jsonl", "accounts")
    jsonl(repo / "out/applications/sent.jsonl", "sent")
    jsonl(repo / "out/applications/attempts.jsonl", "attempts")
    jsonl(repo / "data/personal_applications.jsonl", "queue")
    jsonl(repo / "data/personal_applications.jsonl.unranked", "queue")
    for name, source in (("zshah_jobs.json", "zshah"), ("ambicuity_jobs.json", "ambicuity"),
                         ("simplify_listings.json", "simplify"),
                         ("simplify_internships.json", "simplify")):
        try:
            data = json.loads((repo / "data" / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        got = []
        _walk_json(data, got)
        found.extend((u, c, source) for u, c in got)
    for md in sorted((repo / "data").glob("speedyapply*.md")):
        try:
            for line in md.read_text(encoding="utf-8").splitlines():
                m = _SPEEDY_ROW.search(line)
                if m:
                    found.append((m.group(2), html.unescape(m.group(1)).strip(), "speedyapply"))
        except OSError:
            pass

    # accounts.jsonl holds tenant roots ("https://acme.wd5.myworkdayjobs.com"),
    # which name no site; attach them to the sites seen elsewhere instead.
    account_tenants = set()
    by_key: dict[tuple[str, str], dict] = {}
    names: dict[tuple[str, str], collections.Counter] = collections.defaultdict(collections.Counter)
    best_src: dict[tuple[str, str], str] = {}
    site_case: dict[tuple[str, str], collections.Counter] = collections.defaultdict(collections.Counter)
    for url, company, source in found:
        for u in _URL_RX.findall(url) or [url]:
            got = parse_url(u)
            if not got:
                if source == "accounts":
                    t = portals.tenant_of(u)
                    if t:
                        account_tenants.add(t)
                continue
            k = (got["host"], got["site"].lower())
            by_key.setdefault(k, got)
            site_case[k][got["site"]] += 1
            if company:
                names[k][company.strip()] += 1
            prev = best_src.get(k)
            if prev is None or SOURCE_PRIORITY.get(source, 2) < SOURCE_PRIORITY.get(prev, 2):
                best_src[k] = source
    out = []
    for k, got in by_key.items():
        src = best_src[k]
        if got["tenant"] in account_tenants and SOURCE_PRIORITY.get(src, 2) > 0:
            src = "accounts"
        company = names[k].most_common(1)[0][0] if names[k] else _prettify(got["tenant"])
        site = site_case[k].most_common(1)[0][0]
        e = make_entry(got["host"], site=site, company=company, source=src, tenant=got["tenant"])
        if e:
            out.append(e)
    return out


def verify(entries: list[dict], only_unchecked: bool = True, workers: int = 16) -> collections.Counter:
    """Probe each entry with one 1-row search; set status ok/dead and
    jobs_total. Transient failures leave the status as it was."""
    today = _today()
    counts = collections.Counter()

    def one(e):
        if only_unchecked and e.get("status") in ("ok", "dead"):
            return e, "kept"
        try:
            total, _ = search(e, "", 0, limit=1)
        except WorkdayError as exc:
            if exc.status in (400, 404, 410, 422):
                e["status"], e["checked"] = "dead", today
                return e, "dead"
            return e, "transient"
        e["status"], e["checked"], e["jobs_total"] = "ok", today, total
        return e, "ok"

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for _e, result in ex.map(one, entries):
            counts[result] += 1
    return counts


#: Workday data-centre hosts seen in the wild, most common first.
PROBE_DCS = ("wd5", "wd1", "wd3", "wd12", "wd10", "wd103", "wd108", "wd501")
#: Site names employers commonly give their external career site.
PROBE_SITES = ("External", "Careers", "External_Careers", "ExternalCareers", "careers",
               "{T}", "{T}Careers", "{T}_Careers", "{T}External", "{T}_External",
               "{T}ExternalCareerSite", "Search", "jobs", "University")


def find_site(tenant: str, extra_sites: tuple[str, ...] = ()) -> dict | None:
    """Locate a tenant's public career site by probing. A wrong data-centre
    host answers 422 and a right host with a wrong site answers 404, so the
    host is found first (one request per host) and the site second. Returns
    {host, site, jobs_total} or None. A guessed tenant that is found is still
    only a guess about the COMPANY -- check the name before adding it."""
    tenant = tenant.strip().lower()
    host = None
    for dc in PROBE_DCS:
        h = f"{tenant}.{dc}.myworkdayjobs.com"
        try:
            total, _ = search({"tenant": tenant, "host": h, "site": "External"}, "", 0, limit=1)
            return {"host": h, "site": "External", "jobs_total": total}
        except WorkdayError as exc:
            if exc.status in (401, 404):  # some tenants answer a wrong site with 401
                host = h
                break
        except Exception:
            continue
    if not host:
        return None
    t_cap = tenant[:1].upper() + tenant[1:]
    for pattern in tuple(extra_sites) + PROBE_SITES[1:]:
        for site in dict.fromkeys((pattern.replace("{T}", tenant), pattern.replace("{T}", t_cap))):
            try:
                total, _ = search({"tenant": tenant, "host": host, "site": site}, "", 0, limit=1)
            except WorkdayError:
                continue
            return {"host": host, "site": site, "jobs_total": total}
    return None


def _main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m jobbot.workday_source")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("crawl", help="crawl the registry (read-only) and print a summary")
    c.add_argument("--budget", type=float, default=None)
    c.add_argument("--tenants", type=int, default=None, help="crawl only the first N (by priority)")
    c.add_argument("--out", default="", help="write the rows to this JSONL file")
    s = sub.add_parser("seed", help="add every Workday site already seen on disk")
    s.add_argument("--verify", action="store_true")
    s.add_argument("--repo", default="", help="checkout whose data/ and out/ to mine")
    v = sub.add_parser("verify", help="probe registry entries")
    v.add_argument("--all", action="store_true", help="re-probe entries already ok/dead")
    a = sub.add_parser("add", help="add one site")
    a.add_argument("host")
    a.add_argument("site")
    a.add_argument("company")
    a.add_argument("--source", default="manual")
    a.add_argument("--tenant", default="", help="needed only for myworkdaysite.com hosts")
    pr = sub.add_parser("probe", help="find a tenant's host + site by probing; --add to register")
    pr.add_argument("tenant")
    pr.add_argument("company", nargs="?", default="")
    pr.add_argument("--site", action="append", default=[], help="extra site name to try first")
    pr.add_argument("--source", default="curated")
    pr.add_argument("--add", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "probe":
        hit = find_site(args.tenant, tuple(args.site))
        if not hit:
            print(f"{args.tenant}: not found")
            return 1
        print(f"{args.tenant}: https://{hit['host']}/{hit['site']} ({hit['jobs_total']} jobs)")
        if args.add:
            e = make_entry(hit["host"], site=hit["site"], company=args.company or "",
                           source=args.source, tenant=args.tenant.lower())
            e.update(status="ok", checked=_today(), jobs_total=hit["jobs_total"])
            _reg, added = add_tenants([e])
            print("added" if added else "already present")
        return 0
    if args.cmd == "crawl":
        rows = fetch_jobs(budget_sec=args.budget, max_tenants=args.tenants)
        if args.out:
            Path(args.out).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        print(json.dumps({k: v for k, v in last_summary.items() if k != "failed"}, indent=1))
        return 0
    if args.cmd == "seed":
        reg, added = add_tenants(seed_candidates(Path(args.repo) if args.repo else None), save=True)
        print(f"registry: {len(reg)} entries, {added} new")
        if args.verify:
            counts = verify(reg)
            save_registry(reg)
            print(f"verify: {dict(counts)}")
        return 0
    if args.cmd == "verify":
        reg = load_registry()
        counts = verify(reg, only_unchecked=not args.all)
        save_registry(reg)
        print(f"verify: {dict(counts)}")
        return 0
    if args.cmd == "add":
        e = make_entry(args.host, site=args.site, company=args.company, source=args.source,
                       tenant=args.tenant)
        if not e:
            print("not a Workday host", file=sys.stderr)
            return 2
        verify([e], only_unchecked=False, workers=1)
        reg, added = add_tenants([e])
        print(f"{'added' if added else 'already present'}: {e['tenant']}/{e['site']} ({e['status']})")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
