"""Work at a Startup (YC) -- the public slice of the board, plus the gap behind it.

Added 2026-10-03. Two separate things came out of looking at the board.

**1. A real source.** The board is not the login wall it looks like. `curl`
gets HTTP 406 from it, which reads like a block, but that is only header
rejection: with a browser `User-Agent` and `Accept`, `/jobs/v2?role=<r>` and
every `/jobs/<id>` return 200 and are server-rendered. Each page carries an
Inertia `data-page` attribute holding the whole view as JSON -- job id, title,
type, location, salary, equity, skills, `minExperience`, `sponsorsVisa`, the
full `descriptionHtml`, the company's batch and one-liner, and the posting's
own custom questions. So this is an ordinary Python source after all, with no
account and no browser. (An earlier version of this module asserted the
opposite and deliberately had no `fetch_jobs()`; that was wrong, and the
evidence above is why it changed.)

Each role filter returns about 25-30 postings, against true totals the page
also reports (2,892 engineering, 6,156 in all). So the public slice is capped
at roughly 100-200 distinct postings across the filters -- real, complete
postings, but a small window onto the board.

**2. The gap behind the account wall**, which `targets()` sizes. YC companies
were never missing from discovery -- `portfolio_discovery` has 1,471 of them
-- but it finds a Greenhouse/Ashby/Lever board for only ~15%. The rest are
mostly too early to have bought an ATS, and for them Work at a Startup *is*
the board. Reaching all of them needs a signed-in account.

Applying needs an account either way: a posting's apply control goes to
`account.ycombinator.com`. Discovery does not.

See `docs/playbooks/workatastartup.md`.
"""
from __future__ import annotations

import argparse
import html as _html
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from .classifier import is_us_location

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

BASE = "https://www.workatastartup.com"
LISTING = BASE + "/jobs/v2?role={role}"
JOB_PAGE = BASE + "/jobs/{job_id}"

#: Companies the YC OSS mirror marks as currently hiring. Same host
#: `portfolio_discovery` already reads, so no new dependency.
HIRING_URL = "https://yc-oss.github.io/api/companies/hiring.json"

CACHE = DATA / "waas_hiring.json"
CACHE_TTL = 24 * 3600

#: Job-page JSON, keyed by job id. Postings change rarely; refetching every
#: one every night is ~100 requests for nothing.
JOB_CACHE = DATA / "waas_jobs.jsonl"
JOB_TTL = 7 * 24 * 3600

WAAS_COMPANY = BASE + "/companies/{slug}"

#: The role filters worth crawling. `""` is the unfiltered feed, which
#: returns a different 30 than any single role.
ROLES = ("eng", "science", "product", "")

#: Browser-shaped headers. Without these the board answers 406 with an empty
#: body -- see the module docstring.
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

#: `minExperience` values to drop before ranking. A posting that wants 5+ or
#: 6+ years is a seniority park for a new grad, and such parks burn real worker
#: attempts. WaaS states this as structured data, so it costs nothing to
#: honour here instead.
SENIOR_EXPERIENCE = re.compile(r"\b(?:[4-9]|1\d)\+?\s*years?", re.I)

_FIELDS = ("job_id", "source", "title", "company", "apply_url", "location",
           "arrangement", "description", "date_posted", "sponsorship")

#: Rows dropped on the last fetch, by reason, for the brief.
last_dropped: dict[str, int] = {}


# --------------------------------------------------------------------------
# the board


def _get(url: str, timeout: float = 25.0) -> str | None:
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
        r.raise_for_status()
        return r.text
    except Exception:
        return None


def page_props(url: str) -> dict | None:
    """The Inertia `data-page` props blob, or None.

    The attribute value is HTML-escaped, so it contains no literal `"` and the
    attribute ends at the first one -- `[^"]*` is exact here, and a greedy or
    lazy `.*?` is not (it runs past the attribute and the JSON then fails to
    parse).
    """
    body = _get(url)
    if not body:
        return None
    m = re.search(r'data-page="([^"]*)"', body)
    if not m:
        return None
    try:
        return (json.loads(_html.unescape(m.group(1))) or {}).get("props") or {}
    except Exception:
        return None


def listing(role: str) -> list[dict]:
    props = page_props(LISTING.format(role=role))
    if not props:
        return []
    jobs = props.get("jobs")
    return [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else []


def _load_job_cache() -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        for line in JOB_CACHE.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if time.time() - rec.get("at", 0) < JOB_TTL:
                out[str(rec.get("job_id"))] = rec
    except Exception:
        pass
    return out


def _save_job_cache(cache: dict[str, dict]) -> None:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        with JOB_CACHE.open("w", encoding="utf-8") as f:
            for rec in cache.values():
                f.write(json.dumps(rec) + "\n")
    except Exception:
        pass


def job_detail(job_id: str) -> dict | None:
    """One posting's own fields: description, visa, skills, experience."""
    props = page_props(JOB_PAGE.format(job_id=job_id))
    if not props:
        return None
    job = props.get("job") or {}
    if not job.get("title"):
        return None
    company = props.get("company") or {}
    return {
        "job_id": str(job_id),
        "at": time.time(),
        "title": job.get("title") or "",
        "location": job.get("location") or "",
        "job_type": job.get("jobType") or "",
        "salary": job.get("salaryRange") or "",
        "min_experience": job.get("minExperience") or "",
        "sponsors_visa": job.get("sponsorsVisa") or "",
        "skills": job.get("skills") or [],
        "description_html": job.get("descriptionHtml") or "",
        "interview_html": job.get("interviewProcessHtml") or "",
        "company": company.get("name") or "",
        "company_slug": company.get("slug") or "",
        "batch": company.get("batch") or "",
        "one_liner": company.get("description") or "",
        # Verbatim, so a worker knows before it opens the form.
        "custom_questions": [q.get("label") for q in (props.get("customQuestions") or [])
                             if isinstance(q, dict) and q.get("label")],
    }


_TAG = re.compile(r"<[^>]+>")


def _text(html_str: str) -> str:
    s = re.sub(r"<(?:br|/p|/li|/h[1-6])\s*/?>", "\n", html_str or "", flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", _html.unescape(_TAG.sub("", s))).strip()


def fetch_jobs(*, roles: tuple[str, ...] = ROLES, limit: int = 0,
               drop_senior: bool = True, us_only: bool = True,
               workers: int = 8) -> list[dict]:
    """Public WaaS postings, in `simplify_source.fetch_jobs()` shape.

    Never raises: a dead board yields [] and discovery carries on.

    What this does NOT do is decide sponsorship. Nearly every WaaS posting
    reports `sponsorsVisa: "US citizen/visa only"`, which reads literally as
    *citizen **or** visa holder*, so it does not exclude a student-visa
    holder. It is neither a refusal to sponsor nor a citizenship
    requirement, and only a posting's own refusal / citizenship / clearance
    language may drop a row (2026-09-22: a company-level label dropped
    Boeing, which had 15 H-1B filings). So the value is carried
    through for the ranker to read, prefixed the way the sponsorship filter
    expects when a human must look.
    """
    global last_dropped
    last_dropped = {}

    seen: dict[str, dict] = {}
    for role in roles:
        for j in listing(role):
            jid = str(j.get("id") or "")
            if jid:
                seen.setdefault(jid, j)
    if not seen:
        return []

    cache = _load_job_cache()
    need = [jid for jid in seen if jid not in cache]
    if limit > 0:
        need = need[:limit]
    if need:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
            for rec in ex.map(job_detail, need):
                if rec:
                    cache[rec["job_id"]] = rec
        _save_job_cache(cache)

    rows: list[dict] = []
    for jid, brief in seen.items():
        rec = cache.get(jid)
        if not rec:
            last_dropped["no detail page"] = last_dropped.get("no detail page", 0) + 1
            continue
        loc = rec.get("location") or brief.get("location") or ""
        if us_only and not is_us_location(loc):
            last_dropped["not US"] = last_dropped.get("not US", 0) + 1
            continue
        exp = rec.get("min_experience") or ""
        if drop_senior and SENIOR_EXPERIENCE.search(exp):
            last_dropped[f"seniority ({exp})"] = last_dropped.get(f"seniority ({exp})", 0) + 1
            continue

        desc = _text(rec.get("description_html"))
        extras = []
        if rec.get("skills"):
            extras.append("Skills listed on the posting: " + ", ".join(rec["skills"]))
        if exp:
            extras.append(f"Experience required: {exp}")
        if rec.get("custom_questions"):
            extras.append("Application questions:\n" + "\n".join(
                f"- {q}" for q in rec["custom_questions"]))
        if rec.get("interview_html"):
            extras.append("Interview process:\n" + _text(rec["interview_html"]))
        if extras:
            desc = (desc + "\n\n" + "\n\n".join(extras)).strip()

        visa = rec.get("sponsors_visa") or ""
        rows.append({
            "job_id": f"waas::{jid}",
            "source": "waas",
            "title": rec.get("title") or brief.get("title") or "",
            "company": rec.get("company") or brief.get("companyName") or "",
            # The board's own page, not the account.ycombinator.com apply link:
            # `portals.portal_of` must resolve this to `waas`, and the worker
            # reaches the form from the posting.
            "apply_url": JOB_PAGE.format(job_id=jid),
            "location": loc,
            "arrangement": rec.get("job_type") or brief.get("jobType") or "",
            "description": desc,
            # The board publishes no posting date. `companyLastActiveAt` is a
            # relative string about the company, not the job, so there is
            # nothing honest to put here.
            "date_posted": "",
            "sponsorship": f"READ THE POSTING (WaaS visa field: {visa})" if visa else "",
        })
    return rows


# --------------------------------------------------------------------------
# the gap behind the account wall


def _fetch_json(url: str, timeout: float = 30.0) -> list | None:
    try:
        r = requests.get(url, timeout=timeout, headers={"User-Agent": "jobbot (personal job search)"})
        r.raise_for_status()
        data = r.json()
    except Exception:
        return None
    return data if isinstance(data, list) else None


def hiring_companies(*, refresh: bool = False) -> list[dict]:
    """Every YC company the mirror marks as hiring. Cached for a day.

    Fail-soft: on a fetch failure a stale cache beats nothing, and an empty
    list beats a crash in the middle of discovery.
    """
    if not refresh and CACHE.exists():
        try:
            if time.time() - CACHE.stat().st_mtime < CACHE_TTL:
                return json.loads(CACHE.read_text(encoding="utf-8"))
        except Exception:
            pass
    fresh = _fetch_json(HIRING_URL)
    if fresh is None:
        try:
            return json.loads(CACHE.read_text(encoding="utf-8"))
        except Exception:
            return []
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(fresh), encoding="utf-8")
    except Exception:
        pass
    return fresh


def _norm(name: str) -> str:
    """Loose company-name key -- the repo already needs this ("DoorDash" vs
    "DoorDash USA")."""
    s = (name or "").lower().strip()
    for junk in (" inc.", " inc", " llc", " ltd", " corp.", " corp", " co.", ",", "."):
        s = s.replace(junk, "")
    return " ".join(s.split())


def reachable_company_names() -> set[str]:
    """Companies discovery already reaches through a public ATS board, from
    `portfolio_discovery`'s probe cache (keys are `name|website`)."""
    names: set[str] = set()
    try:
        cache = json.loads((DATA / "portfolio_probe_cache.json").read_text(encoding="utf-8"))
    except Exception:
        return names
    for key, rec in cache.items():
        if isinstance(rec, dict) and rec.get("hit"):
            names.add(_norm(key.split("|")[0]))
    return names


US_REGIONS = ("United States of America", "America / Canada")
REMOTE_REGIONS = ("Remote", "Fully Remote", "Partly Remote")


def is_us(company: dict) -> bool:
    regions = company.get("regions") or []
    if any(r in US_REGIONS for r in regions):
        return True
    if any(r in REMOTE_REGIONS for r in regions):
        return "usa" in (company.get("all_locations") or "").lower()
    return False


_SEASONS = {"winter": 0, "spring": 1, "summer": 2, "fall": 3}


def _batch_sort_key(batch: str) -> tuple[int, int]:
    """('Winter 2012') -> (2012, 0). Unparseable batches sort oldest."""
    parts = (batch or "").split()
    if len(parts) != 2:
        return (0, 0)
    try:
        return (int(parts[1]), _SEASONS.get(parts[0].lower(), 0))
    except ValueError:
        return (0, 0)


def targets(*, refresh: bool = False, us_only: bool = True) -> list[dict]:
    """YC companies hiring that no public ATS board reaches.

    Where to look, never what the job is -- the mirror says a company is
    hiring, not which roles are open.
    """
    reachable = reachable_company_names()
    out: list[dict] = []
    for c in hiring_companies(refresh=refresh):
        slug, name = (c.get("slug") or "").strip(), (c.get("name") or "").strip()
        if not slug or not name:
            continue
        if us_only and not is_us(c):
            continue
        if _norm(name) in reachable:
            continue
        out.append({
            "company": name,
            "slug": slug,
            "waas_url": WAAS_COMPANY.format(slug=slug),
            "batch": c.get("batch") or "",
            "one_liner": c.get("one_liner") or "",
            "industry": c.get("industry") or "",
            "locations": c.get("all_locations") or "",
        })
    out.sort(key=lambda r: _batch_sort_key(r["batch"]), reverse=True)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("jobs", "targets", "stats"))
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--all-regions", action="store_true")
    ap.add_argument("--keep-senior", action="store_true",
                    help="do not drop postings wanting 4+ years")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.command == "jobs":
        rows = fetch_jobs(drop_senior=not a.keep_senior, us_only=not a.all_regions)
        if a.json:
            print(json.dumps(rows[:a.limit] if a.limit > 0 else rows, indent=2))
            return 0
        print(f"{len(rows)} public WaaS posting(s) after filters")
        if last_dropped:
            print("dropped: " + ", ".join(f"{v}x {k}" for k, v in
                                          sorted(last_dropped.items(), key=lambda kv: -kv[1])))
        print()
        for r in (rows[:a.limit] if a.limit > 0 else rows):
            print(f"  {r['company'][:24]:24} {r['title'][:40]:40} {r['location'][:26]:26}")
            print(f"      {r['apply_url']}  | {r['sponsorship']}")
        return 0

    rows = targets(refresh=a.refresh, us_only=not a.all_regions)
    if a.command == "stats":
        hiring = hiring_companies()
        reachable = reachable_company_names()
        us = [c for c in hiring if is_us(c)]
        print(f"YC companies hiring (mirror):        {len(hiring)}")
        print(f"  ... hiring in the US / remote-US:  {len(us)}")
        print(f"  ... already on a public ATS board: "
              f"{sum(1 for c in us if _norm(c.get('name') or '') in reachable)}")
        print(f"  ... WaaS-only targets:             {len(rows)}")
        print()
        print("An upper bound: the probe only covers Greenhouse / Ashby / Lever, so a")
        print("company on Workday or its own careers site counts as unreachable here.")
        print("Reaching these needs a signed-in account; `jobs` needs none.")
        return 0

    picked = rows[:a.limit] if a.limit > 0 else rows
    if a.json:
        print(json.dumps(picked, indent=2))
        return 0
    print(f"{len(picked)} of {len(rows)} WaaS-only target(s), newest batch first:\n")
    for r in picked:
        print(f"  {r['batch']:<12} {r['company']:<28} {r['waas_url']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
