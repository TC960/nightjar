"""Direct ATS fetch layer — pulls jobs straight from the FREE public JSON APIs of
Greenhouse, Lever, and Ashby for the curated company lists in config. No Apify,
no token, no per-result cost.

Public, unauthenticated endpoints:
  Greenhouse meta : https://boards-api.greenhouse.io/v1/boards/{slug}
  Greenhouse jobs : https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true
  Lever postings  : https://api.lever.co/v0/postings/{slug}?mode=json
  Ashby job board : https://api.ashbyhq.com/posting-api/job-board/{slug}
  SmartRecruiters : https://api.smartrecruiters.com/v1/companies/{id}/postings (+ /{postingId})
  Workable        : https://apply.workable.com/api/v1/widget/accounts/{account}?details=true

SmartRecruiters and Workable (added 2026-09-27, docs/company-universe.md) are
DISCOVERY ONLY and off unless SMARTRECRUITERS_DISCOVER_BOARDS /
WORKABLE_DISCOVER_BOARDS are set: no apply worker or playbook exists for either
portal yet, so their rows would only take queue slots nothing can use.

Each provider's raw item is normalized to the dict every discovery source returns
(jobbot.rows.build_row reads it):
  job_id, source, title, company, apply_url, location, arrangement, salary,
  sponsorship, date_posted, description

Design notes:
  * One board failing never fails the run — we log and skip it.
  * job_id is prefixed by provider so ids stay globally unique for Sheet dedup.
  * Salary is intentionally dropped (raw ATS boards rarely expose it cleanly).
"""

from __future__ import annotations

import concurrent.futures as cf
import html
import os
import random
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

import requests

from . import config
from . import board_discovery
from . import board_health
from .locations import normalize_location

# --- HTTP: one pooled session, a few requests in flight per host, retries ---
#
# 2026-09-27: 285 board fetches failed in one day. 104 were "Connection reset
# by peer" / "Connection aborted" / "Broken pipe" -- stripe, anthropic,
# databricks, cloudflare, ... -- and 40 were read timeouts: 24 threads opening a
# fresh TLS connection per request against three hosts, from one egress IP
# (a shared one when Cloudflare WARP is connected). That is throttling, not
# dead boards. The same crawl with this client on 2026-09-27 21:00 (WARP
# disconnected): 0 transient failures, 61 404s, 618 s for 2,559 boards.
# Now: one requests.Session with connection pooling; at most _HOST_LIMITS
# requests in flight per host, starts spaced by a small random delay
# (_HOST_SPACING: slower and more spaced out); retries with
# exponential backoff + full jitter on connection errors, timeouts, 429 and
# 5xx, honouring Retry-After. A 404 is not retried: board_health tracks it
# across nights instead. Discovery takes longer; that is the accepted cost.
_TIMEOUT = (10, 45)  # (connect, read) seconds
_HOST_LIMITS = {"boards-api.greenhouse.io": 3, "api.lever.co": 3, "api.ashbyhq.com": 3,
                "api.smartrecruiters.com": 3, "apply.workable.com": 2}
_HOST_SPACING = {"boards-api.greenhouse.io": (0.15, 0.45), "api.lever.co": (0.1, 0.35),
                 "api.ashbyhq.com": (0.15, 0.45), "api.smartrecruiters.com": (0.15, 0.45),
                 "apply.workable.com": (0.3, 0.8)}
_DEFAULT_LIMIT, _DEFAULT_SPACING = 3, (0.1, 0.3)
_RETRIES = 4                 # after the first try: up to 5 requests per URL
_BACKOFF_BASE = 4.0          # s; attempt n waits base * 2**n, full jitter
_BACKOFF_CAP = 90.0
_RETRY_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524})
_UA = {"User-Agent": "nightjar/1.0 (job discovery; public board API)",
       "Accept": "application/json"}

_session_lock = threading.Lock()
_session: requests.Session | None = None
_host_state: dict[str, "_HostGate"] = {}


class _HostGate:
    """At most `limit` requests in flight to one host, and request starts
    spaced by a random delay drawn from `spacing` (seconds)."""

    def __init__(self, limit: int, spacing: tuple[float, float]):
        self.sem = threading.BoundedSemaphore(max(1, limit))
        self.spacing = spacing
        self.lock = threading.Lock()
        self.next_start = 0.0

    def wait_turn(self) -> None:
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next_start)
            self.next_start = start + random.uniform(*self.spacing)
        if start > now:
            _sleep(start - now)


def _gate(host: str) -> _HostGate:
    with _session_lock:
        g = _host_state.get(host)
        if g is None:
            g = _host_state[host] = _HostGate(_HOST_LIMITS.get(host, _DEFAULT_LIMIT),
                                              _HOST_SPACING.get(host, _DEFAULT_SPACING))
        return g


def _get_session() -> requests.Session:
    global _session
    with _session_lock:
        if _session is None:
            from requests.adapters import HTTPAdapter

            s = requests.Session()
            s.headers.update(_UA)
            # Public JSON APIs: no cookies, ever (not even ones a CDN sets).
            from http.cookiejar import DefaultCookiePolicy

            s.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
            size = max(_HOST_LIMITS.values()) + 2
            adapter = HTTPAdapter(pool_connections=8, pool_maxsize=size, max_retries=0)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
            _session = s
        return _session


def _under_test_runner() -> bool:
    return "unittest" in sys.modules or "_pytest" in sys.modules


def _sleep(seconds: float) -> None:  # patched in tests
    time.sleep(max(0.0, seconds))


def _http_get(url: str, params: dict | None = None) -> requests.Response:
    """The one real network call. Refuses under a test runner: tests patch
    this function (or `_get`), so a test that forgets cannot reach the boards."""
    if _under_test_runner() and os.environ.get("JOBBOT_ATS_ALLOW_NETWORK_IN_TESTS") != "1":
        raise RuntimeError(f"network disabled under a test runner (GET {url})")
    return _get_session().get(url, params=params, timeout=_TIMEOUT)


def _retry_after(resp: requests.Response | None) -> float | None:
    if resp is None:
        return None
    raw = (resp.headers.get("Retry-After") or "").strip()
    if not raw:
        return None
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime

        when = parsedate_to_datetime(raw)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        return None


def _backoff(attempt: int, resp: requests.Response | None = None) -> float:
    ra = _retry_after(resp)
    if ra is not None:
        return min(ra, _BACKOFF_CAP) + random.uniform(0, 1.0)
    return random.uniform(0, min(_BACKOFF_CAP, _BACKOFF_BASE * (2 ** attempt))) + _BACKOFF_BASE / 2


class TransientError(Exception):
    """Gave up after retries on a connection error, timeout, 429 or 5xx."""


def _get(url: str, params: dict | None = None) -> requests.Response:
    """GET with per-host concurrency, spacing and retries.

    Returns the response for any 2xx/3xx/4xx other than 408/425/429 (the
    caller decides; a 404 raises in raise_for_status and is not retried).
    Raises TransientError when retries run out on a transient failure. The
    semaphore is released while backing off, so one throttled board does not
    hold a slot other boards could use.
    """
    host = urlsplit(url).hostname or ""
    gate = _gate(host)
    last = ""
    for attempt in range(_RETRIES + 1):
        resp = None
        with gate.sem:
            gate.wait_turn()
            try:
                resp = _http_get(url, params)
            except (requests.ConnectionError, requests.Timeout) as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code not in _RETRY_STATUS:
                    return resp
                last = f"HTTP {resp.status_code}"
        if attempt < _RETRIES:
            _sleep(_backoff(attempt, resp))
    raise TransientError(f"{last} (after {_RETRIES + 1} tries)")


_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

_GH_BASE = "https://boards-api.greenhouse.io/v1/boards"
_LV_BASE = "https://api.lever.co/v0/postings"
_AS_BASE = "https://api.ashbyhq.com/posting-api/job-board"
_SR_BASE = "https://api.smartrecruiters.com/v1/companies"
_WK_BASE = "https://apply.workable.com/api/v1/widget/accounts"


# --- helpers ---------------------------------------------------------------


def _strip_html(text: str) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", text))).strip()


def _prettify(slug: str) -> str:
    """Slug -> human-readable company name.

    URL-decode first: Ashby board slugs are path segments and arrive
    percent-encoded (`Nimbus%20Platform%20Inc`). Leaving them encoded
    breaks company-name matching against the sponsorship datasets, which is
    the signal the pipeline filters on.
    """
    name = unquote(slug)
    # Some boards are registered under a domain rather than a name
    # ("rivianvw.tech", "mtesting.ai"). Drop a trailing TLD and treat the dot
    # as a separator, so it reads as a company rather than a hostname.
    name = re.sub(r"\.(com|io|ai|co|tech|dev|xyz|net|org|app)$", "", name, flags=re.I)
    for sep in ("-", "_", "."):
        name = name.replace(sep, " ")
    return " ".join(name.split()).title()


def _norm_ts(value) -> str:
    """Return an ISO-8601 string. Lever uses ms-epoch ints; others give ISO strings."""
    if value in (None, ""):
        return ""
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value / 1000, tz=timezone.utc).isoformat(timespec="seconds")
        except (OSError, ValueError, OverflowError):
            return ""
    return str(value)


def _parse_dt(value: str):
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
            try:
                dt = datetime.strptime(raw[:10], fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _arrangement(location: str, is_remote=None, workplace_type: str = "") -> str:
    if is_remote is True:
        return "Remote"
    wt = (workplace_type or "").strip().lower()
    if wt in ("remote",):
        return "Remote"
    if wt in ("hybrid",):
        return "Hybrid"
    if "remote" in (location or "").lower():
        return "Remote"
    return "On-site"


# --- per-provider fetchers -------------------------------------------------


def _fetch_greenhouse(slug: str, health: "board_health.Health | None" = None) -> list[dict]:
    r = _get(f"{_GH_BASE}/{slug}/jobs", params={"content": "true"})
    r.raise_for_status()
    jobs = r.json().get("jobs", []) or []
    if not jobs:
        return []

    company = (health.cached_name("gh", slug) if health else "") or _prettify(slug)
    if not (health and health.cached_name("gh", slug)):
        try:  # one cheap call for the human-readable company name (cached 14 days)
            meta = _get(f"{_GH_BASE}/{slug}")
            if meta.ok and meta.json().get("name"):
                company = meta.json()["name"]
                if health:
                    health.set_name("gh", slug, company)
        except Exception:
            pass

    out = []
    for j in jobs:
        raw_loc = ((j.get("location") or {}).get("name")) or ""
        description = _strip_html(j.get("content", ""))
        offices = j.get("offices") or []
        loc, arrangement = normalize_location(
            raw_loc,
            description,
            offices=offices,
            workplace_type=raw_loc,
        )
        depts = j.get("departments") or []
        department = depts[0].get("name", "") if depts and isinstance(depts[0], dict) else ""
        out.append({
            "job_id": f"gh-{j.get('id')}",
            "source": "greenhouse",
            "title": j.get("title", ""),
            "company": company,
            "apply_url": j.get("absolute_url", ""),
            "location": loc,
            "arrangement": arrangement,
            "sponsorship": "unknown",
            "date_posted": _norm_ts(j.get("first_published") or j.get("updated_at")),
            "description": description,
            "department": department,
            "team": "",
            "commitment": "",
        })
    return out


def _fetch_lever(slug: str, health=None) -> list[dict]:
    r = _get(f"{_LV_BASE}/{slug}", params={"mode": "json"})
    r.raise_for_status()
    postings = r.json()
    if not isinstance(postings, list):
        return []

    company = _prettify(slug)
    out = []
    for p in postings:
        cats = p.get("categories") or {}
        loc = cats.get("location") or ""
        description = p.get("descriptionPlain") or _strip_html(p.get("description", ""))
        loc, arrangement = normalize_location(loc, description, workplace_type=p.get("workplaceType", ""))
        out.append({
            "job_id": f"lv-{p.get('id')}",
            "source": "lever",
            "title": p.get("text", ""),
            "company": company,
            "apply_url": p.get("applyUrl") or p.get("hostedUrl") or "",
            "location": loc,
            "arrangement": arrangement,
            "sponsorship": "unknown",
            "date_posted": _norm_ts(p.get("createdAt")),
            "description": description,
            "department": cats.get("department") or "",
            "team": cats.get("team") or "",
            "commitment": cats.get("commitment") or "",
        })
    return out


def _fetch_ashby(slug: str, health=None) -> list[dict]:
    r = _get(f"{_AS_BASE}/{slug}", params={"includeCompensation": "true"})
    r.raise_for_status()
    data = r.json()
    jobs = data.get("jobs", []) or []
    # Ashby slugs are usually the case-correct display name ("Notion", "OpenAI"),
    # but plenty of boards omit `name` and the slug arrives lowercased and
    # hyphenated ("initech", "chainlink-labs"). Fall back to _prettify rather
    # than the raw slug: the name is shown to a human on a cover letter and is
    # the key used to match against the sponsorship datasets.
    company = data.get("name") or _prettify(slug)
    out = []
    for j in jobs:
        if j.get("isListed") is False:
            continue
        loc = j.get("location") or ""
        description = j.get("descriptionPlain") or _strip_html(j.get("descriptionHtml", ""))
        loc, arrangement = normalize_location(loc, description, workplace_type="")
        out.append({
            "job_id": f"as-{j.get('id')}",
            "source": "ashby",
            "title": j.get("title", ""),
            "company": company,
            "apply_url": j.get("applyUrl") or j.get("jobUrl") or "",
            "location": loc,
            "arrangement": arrangement,
            "sponsorship": "unknown",
            "date_posted": _norm_ts(j.get("publishedAt") or j.get("publishedDate")),
            "description": description,
            "department": j.get("department") or "",
            "team": j.get("team") or "",
            "commitment": j.get("employmentType") or "",
        })
    return out


#: SmartRecruiters lists postings without descriptions; each description is
#: one more request. Only postings whose title could be a tech / early-career
#: role, in the US or remote, get one -- the classifier drops the rest anyway
#: -- and at most _SR_MAX_DETAILS per board (large employers list thousands).
_SR_PAGE = 100
_SR_MAX_PAGES = 20
_SR_MAX_DETAILS = 80
_TECHISH = re.compile(
    r"engineer|developer|software|programm|data|machine learning|\bml\b|\bai\b|scien|research|"
    r"analyst|quant|intern|graduate|new grad|early career|university|campus|platform|infrastructure|"
    r"security|\bsre\b|devops|cloud|backend|back-end|frontend|front-end|full[- ]?stack|mobile|"
    r"\bios\b|android|firmware|embedded|robotic|autonom|computer vision|\bnlp\b|analytics", re.I)


_EARLY = re.compile(r"intern|new grad|graduate|early career|university|campus|entry|junior|associate|"
                    r"\b(?:i|1)\b", re.I)


def _sr_location(loc: dict) -> str:
    loc = loc or {}
    if loc.get("fullLocation"):
        return loc["fullLocation"]
    return ", ".join(x for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper()) if x)


def _fetch_smartrecruiters(slug: str, health=None) -> list[dict]:
    postings: list[dict] = []
    for page in range(_SR_MAX_PAGES):
        r = _get(f"{_SR_BASE}/{slug}/postings", params={"limit": _SR_PAGE, "offset": page * _SR_PAGE})
        r.raise_for_status()
        body = r.json() or {}
        content = body.get("content") or []
        postings.extend(content)
        if len(content) < _SR_PAGE or len(postings) >= int(body.get("totalFound") or 0):
            break
    if not postings:
        return []
    company = ((postings[0].get("company") or {}).get("name")) or _prettify(slug)
    keep = []
    for p in postings:
        loc = p.get("location") or {}
        country = (loc.get("country") or "").lower()
        if country not in ("us", "") and not loc.get("remote"):
            continue
        if _TECHISH.search(p.get("name") or ""):
            keep.append(p)
    # Descriptions go to early-career titles first, then the freshest.
    keep.sort(key=lambda p: p.get("releasedDate") or "", reverse=True)
    keep.sort(key=lambda p: not _EARLY.search(p.get("name") or ""))
    out: list[dict] = []
    for i, p in enumerate(keep):
        loc = p.get("location") or {}
        description = ""
        apply_url = f"https://jobs.smartrecruiters.com/{slug}/{p.get('id')}"
        if i < _SR_MAX_DETAILS:
            try:
                d = _get(f"{_SR_BASE}/{slug}/postings/{p.get('id')}")
                if d.ok:
                    dj = d.json() or {}
                    sections = ((dj.get("jobAd") or {}).get("sections")) or {}
                    description = _strip_html(" ".join(
                        (sections.get(k) or {}).get("text", "")
                        for k in ("jobDescription", "qualifications", "additionalInformation")))
                    apply_url = dj.get("applyUrl") or dj.get("postingUrl") or apply_url
            except Exception:
                pass  # the listing row is still worth keeping without its text
        raw_loc = _sr_location(loc)
        wt = "remote" if loc.get("remote") else ("hybrid" if loc.get("hybrid") else "")
        loc_s, arrangement = normalize_location(raw_loc, description, workplace_type=wt)
        if loc.get("remote"):
            arrangement = "Remote"
        out.append({
            "job_id": f"sr-{p.get('id')}",
            "source": "smartrecruiters",
            "title": p.get("name", ""),
            "company": company,
            "apply_url": apply_url,
            "location": loc_s,
            "arrangement": arrangement,
            "sponsorship": "unknown",
            "date_posted": _norm_ts(p.get("releasedDate")),
            "description": description,
            "department": ((p.get("department") or {}).get("label")) or "",
            "team": ((p.get("function") or {}).get("label")) or "",
            "commitment": ((p.get("typeOfEmployment") or {}).get("label")) or "",
        })
    return out


def _fetch_workable(slug: str, health=None) -> list[dict]:
    r = _get(f"{_WK_BASE}/{slug}", params={"details": "true"})
    r.raise_for_status()
    data = r.json() or {}
    jobs = data.get("jobs") or []
    company = data.get("name") or _prettify(slug)
    out = []
    for j in jobs:
        raw_loc = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
        if not raw_loc and j.get("locations"):
            l0 = j["locations"][0] or {}
            raw_loc = ", ".join(x for x in (l0.get("city"), l0.get("region"), l0.get("country")) if x)
        description = _strip_html(j.get("description", ""))
        loc, arrangement = normalize_location(raw_loc, description,
                                              workplace_type="remote" if j.get("telecommuting") else "")
        if j.get("telecommuting"):
            arrangement = "Remote"
        code = j.get("shortcode") or j.get("code") or ""
        out.append({
            "job_id": f"wk-{slug.lower()}-{code}",
            "source": "workable",
            "title": j.get("title", ""),
            "company": company,
            "apply_url": j.get("url") or j.get("shortlink") or j.get("application_url") or "",
            "location": loc,
            "arrangement": arrangement,
            "sponsorship": "unknown",
            "date_posted": _norm_ts(j.get("published_on") or j.get("created_at")),
            "description": description,
            "department": j.get("department") or "",
            "team": j.get("function") or "",
            "commitment": j.get("employment_type") or "",
        })
    return out


_FETCHERS = {"gh": _fetch_greenhouse, "lv": _fetch_lever, "as": _fetch_ashby,
             "sr": _fetch_smartrecruiters, "wk": _fetch_workable}


_PORTAL_NAMES = {"gh": "greenhouse", "lv": "lever", "as": "ashby", "sr": "smartrecruiters", "wk": "workable"}
_BASES = {"gh": _GH_BASE, "lv": _LV_BASE, "as": _AS_BASE, "sr": _SR_BASE, "wk": _WK_BASE}


def _is_404(exc: Exception) -> bool:
    resp = getattr(exc, "response", None)
    return isinstance(exc, requests.HTTPError) and getattr(resp, "status_code", None) == 404


def fetch_boards(tasks: list[tuple[str, str]], health: "board_health.Health | None" = None,
                 max_workers: int | None = None,
                 results: dict | None = None) -> tuple[list[dict], dict[str, dict]]:
    """Fetch every (kind, slug) board. Returns (jobs, per-portal counts).

    Counts per kind: boards, fetched, failed_transient, failed_404,
    failed_other, skipped_dead. Dead boards (board_health) are skipped unless
    due for their weekly recheck. One board failing never fails the run.

    `results`, when given, is filled with {(kind, slug): jobs} for every board
    that answered (an empty board maps to []) and {(kind, slug): None} for one
    that 404'd. The watcher (jobbot/fastlane.py) needs to know which board each
    posting came from, and which boards answered at all.
    """
    zero = {"boards": 0, "fetched": 0, "failed_transient": 0, "failed_404": 0,
            "failed_other": 0, "skipped_dead": 0}
    counts = {k: dict(zero) for k in _FETCHERS}
    todo = []
    for kind, slug in tasks:
        c = counts[kind]
        c["boards"] += 1
        if health is not None and health.should_skip(kind, slug):
            c["skipped_dead"] += 1
            continue
        todo.append((kind, slug))
    lock = threading.Lock()

    def _run(task) -> list[dict]:
        kind, slug = task
        try:
            jobs = _FETCHERS[kind](slug, health)
        except Exception as exc:
            if _is_404(exc):
                outcome = "failed_404"
            elif isinstance(exc, (TransientError, requests.ConnectionError, requests.Timeout)):
                outcome = "failed_transient"
            else:
                outcome = "failed_other"
            print(f"[ats] {kind}:{slug} fetch failed ({outcome[7:]}): {exc}", file=sys.stderr)
            with lock:
                counts[kind][outcome] += 1
                if results is not None and outcome == "failed_404":
                    results[(kind, slug)] = None
                if health is not None:
                    if outcome == "failed_404":
                        health.record_404(kind, slug)
                    else:
                        health.record_transient(kind, slug)
            return []
        with lock:
            counts[kind]["fetched"] += 1
            if results is not None:
                results[(kind, slug)] = jobs
            if health is not None:
                health.record_ok(kind, slug)
        return jobs

    # One small pool per portal, all portals at once: each host gets its own
    # few workers, so a slow host never starves the others of threads.
    by_kind: dict[str, list] = {}
    for task in todo:
        by_kind.setdefault(task[0], []).append(task)

    def _portal(kind: str) -> list[dict]:
        host = urlsplit(_BASES.get(kind, "")).hostname or ""
        n = max_workers or _HOST_LIMITS.get(host, _DEFAULT_LIMIT)
        out: list[dict] = []
        with cf.ThreadPoolExecutor(max_workers=n) as ex:
            for jobs in ex.map(_run, by_kind[kind]):
                out.extend(jobs)
        return out

    all_jobs: list[dict] = []
    with cf.ThreadPoolExecutor(max_workers=max(1, len(by_kind))) as ex:
        for jobs in ex.map(_portal, list(by_kind)):
            all_jobs.extend(jobs)
    return all_jobs, counts


def summary_lines(counts: dict[str, dict], seconds: float | None = None) -> list[str]:
    out = []
    for kind, c in counts.items():
        if not c.get("boards"):
            continue
        out.append(f"[ats] summary {_PORTAL_NAMES.get(kind, kind)}: boards={c['boards']} "
                   f"fetched={c['fetched']} failed-transient={c['failed_transient']} "
                   f"failed-404={c['failed_404']} failed-other={c['failed_other']} "
                   f"skipped-dead={c['skipped_dead']}")
    if seconds is not None:
        out.append(f"[ats] board fetch took {seconds:.0f}s")
    return out


_BOARD_LISTS = (("gh", "greenhouse_boards"), ("lv", "lever_boards"), ("as", "ashby_boards"),
                ("sr", "smartrecruiters_boards"), ("wk", "workable_boards"))


def board_tasks(kinds: tuple[str, ...] | None = None) -> list[tuple[str, str]]:
    """Every (kind, slug) board the nightly crawl fetches, in crawl order.

    One list for both callers -- fetch_jobs (the nightly crawl) and the
    watcher's board rotation (jobbot/fastlane.py) -- so they cannot drift
    apart. `kinds` limits it to some portals (the watcher wants gh/lv/as).
    Dead boards are still in it: fetch_boards skips them via board_health.
    """
    tasks: list[tuple[str, str]] = []
    for kind, fn in _BOARD_LISTS:
        if kinds is None or kind in kinds:
            tasks += [(kind, s) for s in getattr(board_discovery, fn)()]
    return tasks


def fetch_jobs() -> list[dict]:
    """Pull + normalize jobs from every configured board, newest first, capped."""
    tasks = board_tasks()
    n = {k: sum(1 for t in tasks if t[0] == k) for k, _ in _BOARD_LISTS}
    print(f"[ats] boards: gh={n['gh']} lv={n['lv']} as={n['as']} sr={n['sr']} wk={n['wk']}",
          file=sys.stderr)
    health = board_health.Health()
    skipped = [f"{k}:{s}" for k, s in tasks if health.should_skip(k, s)]
    t0 = time.monotonic()
    all_jobs, counts = fetch_boards(tasks, health)
    for line in summary_lines(counts, time.monotonic() - t0):
        print(line, file=sys.stderr)
    for k in health.newly_dead:
        print(f"[ats] {k} marked dead: 404 on {board_health.DEAD_AFTER_NIGHTS} nights in a row "
              f"(rechecked every {board_health.RECHECK_DAYS} days)", file=sys.stderr)
    for k in health.revived:
        print(f"[ats] {k} is back: a dead board answered its recheck", file=sys.stderr)
    if skipped:
        print(f"[ats] skipped {len(skipped)} dead board(s): {', '.join(skipped[:40])}"
              + (" ..." if len(skipped) > 40 else ""), file=sys.stderr)
    health.save()

    cutoff = None
    if config.ATS_POSTED_WITHIN_DAYS > 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=config.ATS_POSTED_WITHIN_DAYS)

    kept: list[dict] = []
    for j in all_jobs:
        if not j.get("job_id") or not j.get("apply_url"):
            continue
        if cutoff is not None:
            dt = _parse_dt(j.get("date_posted", ""))
            if dt is not None and dt < cutoff:  # unparseable dates are kept
                continue
        kept.append(j)

    kept.sort(key=lambda j: j.get("date_posted", ""), reverse=True)  # freshest first
    return kept


def fetch_expired_job_ids() -> set[str]:
    """Not implemented for the direct-ATS path (would require pulling every open
    role per board). Returns empty so the watcher's expired sweep is a no-op."""
    return set()
