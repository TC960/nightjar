"""Simplify Jobs as a discovery source.

## Why

`jobbot/sponsorship.py` already downloads Simplify's full listing dump to build
a company -> sponsorship map. It then throws the listings away. That dump is
~20,000 postings, and on 2026-09-20 it held 358 active US entry level
engineering roles, 87 of which sit on Greenhouse or Ashby boards we already
have playbooks for.

The ATS crawl in `ats_client` is limited to company boards we know the slug
for. Simplify is the opposite shape: it is a broad index that surfaces
companies we have never heard of. Reading the file we already fetch costs
nothing extra.

## What this does NOT give us

Simplify's `sponsorship` field is unusable: 356 of those 358 candidates say
"Other". Sponsorship still has to come from `jobbot.h1b` and from scanning the
posting text. Simplify also has no job description, so `personal.filter_rows`
cannot run its posting level "excludes sponsorship" check on these rows and
the ranker scores them on title alone. Rows are marked `source="simplify"` so
that weaker provenance stays visible downstream.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import portals

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_DATA = _DATA_DIR / "simplify_listings.json"
#: The internship feed, cached by sponsorship._ensure_loaded on the same 24h
#: TTL. Reading only the new-grad feed made this source yield 97 rows when the
#: two together yield 507.
_INTERN_DATA = _DATA_DIR / "simplify_internships.json"

#: US state, district and territory codes. Spelled out because the original
#: pattern used `[A-Z]{2}`, which treated ANY two-letter suffix as American:
#: "London, UK", "Toronto, ON", "Vancouver, BC", "Berlin, DE", "Dublin, IE"
#: and "Bangalore, KA" all matched and were staged as US roles. Verified
#: 2026-09-21.
#:
#: Three codes are genuinely ambiguous -- IL (Illinois / Israel), IN (Indiana
#: / the Indian country code), CA (California / Canada) -- and are resolved toward the US state,
#: which is the right default on a US-focused feed. DE likewise resolves to
#: Delaware rather than Germany.
_US_STATES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|"
    "MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|"
    "WI|WY|DC|PR|VI|GU|AS|MP"
)

_US = re.compile(
    rf", (?:{_US_STATES}|USA?)\b|United States|Remote in USA|"
    r"New York|San Francisco|Seattle|Austin|Boston|Chicago|Los Angeles|San Diego",
    re.I,
)
_ENTRY = re.compile(r"new.?grad|intern(ship)?\b|entry.?level|university|early career|2027", re.I)
_ENG = re.compile(r"engineer|software|data|machine learning|\bml\b|\bai\b|research|scien", re.I)



def _is_candidate(row: dict) -> bool:
    if not row.get("active"):
        return False
    title = row.get("title") or ""
    if not (_ENG.search(title) and _ENTRY.search(title)):
        return False
    locations = row.get("locations") or []
    return any(_US.search(loc or "") for loc in locations)


def _preferred_location(locations: list) -> str:
    """The first US location if there is one, else the first location.

    `_is_candidate` accepts a row if ANY of its locations is US, but the row
    emitted downstream carries only one string and `run_personal` re-filters on
    it. Taking `locations[0]` blindly therefore threw away roles that have a US
    office but list somewhere else first.
    """
    for loc in locations:
        if loc and _US.search(loc):
            return loc
    return locations[0] if locations else ""


def _iso_date(value) -> str:
    """Simplify stores unix seconds; every ATS source stores ISO-8601.

    run_personal merges both and sorts on this field as a STRING, so a raw
    "1769728382" sorted behind every "2026-..." row no matter how fresh it
    was, and the queue cap never reached a Simplify row. Found 2026-09-22 when
    Workday rows -- which only arrive via Simplify -- were about to be added.
    """
    if value in (None, ""):
        return ""
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return str(value)


def has_known_portal(url: str) -> bool:
    """Kept at discovery: an applyable portal, a curated big employer, or a
    Greenhouse job on its own domain. See portals.is_admitted."""
    return portals.is_admitted(url)


def fetch_jobs(known_portals_only: bool = True) -> list[dict]:
    """Return Simplify listings shaped like `ats_client.fetch_jobs()` output.

    `known_portals_only` defaults True because an applying agent can only
    follow a recipe it has. Flip it to survey what else is out there.
    """
    listings: list[dict] = []
    seen_keys: set[tuple] = set()
    for path in (_DATA, _INTERN_DATA):
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            # A missing internship cache is normal on a first run, before
            # sponsorship._ensure_loaded has fetched it. Never fatal.
            continue
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            # The feeds overlap; dedupe before the expensive filters.
            key = (row.get("company_name"), row.get("title"), row.get("url"))
            if key in seen_keys:
                continue
            seen_keys.add(key)
            listings.append(row)

    jobs: list[dict] = []
    for row in listings:
        if not _is_candidate(row):
            continue
        url = row.get("url") or ""
        if known_portals_only and not has_known_portal(url):
            continue
        locations = row.get("locations") or []
        jobs.append(
            {
                "job_id": f"simplify::{row.get('id', '')}",
                "source": "simplify",
                "title": row.get("title", ""),
                "company": row.get("company_name", ""),
                "apply_url": url,
                # Prefer a US location over the first one listed. run_personal
                # filters on this single string, so a role with a US office
                # whose first listed location is abroad was being dropped as
                # non-US -- 31 known-portal rows on 2026-09-21.
                "location": _preferred_location(locations),
                "arrangement": "",
                # Deliberately absent: Simplify carries no description, so the
                # posting-level sponsorship scan cannot run on these.
                "description": "",
                "date_posted": _iso_date(row.get("date_posted")),
                # Never trust Simplify's own sponsorship column, it is ~99%
                # "Other". Left blank so h1b + posting text decide.
                "sponsorship": "",
            }
        )
    return jobs
