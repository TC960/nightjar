"""zshah101's automated Summer 2027 / Fall 2026 internship list.

A clean JSON feed (`docs/api/jobs.json`) with direct employer apply URLs, a
per-posting `season`, and a `sponsorship` field whose values are `unknown`,
`citizens-only`, `no-sponsorship` and `offers` (measured 2026-09-22: 993 rows,
of which 181 were citizens-only and 115 no-sponsorship).

Kept: US, on an applyable portal, Summer 2027 or an unstated season. Dropped:
Fall 2026, a term already under way; a posting the feed marks no-sponsorship
when the profile needs US sponsorship; and one marked citizens-only when the
profile is not a US citizen. Those two values are per-posting statements,
which is the kind of signal that may eliminate a job, unlike a company-level
label.

Fail-soft: any failure yields [] and never raises.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import portals

URL = ("https://raw.githubusercontent.com/zshah101/"
       "Automated-List-Of-Summer-2027-and-Fall-2026-Tech-Internships/main/docs/api/jobs.json")
_CACHE = Path(__file__).resolve().parent.parent / "data" / "zshah_jobs.json"
_CACHE_TTL_SEC = 24 * 3600

_DROP_SPONSORSHIP = {"citizens-only", "no-sponsorship"}


def _dropped_sponsorship_values() -> set[str]:
    """The feed's sponsorship values that rule a posting out for this profile
    (work_authorization.US). Read at call time; an unknown profile drops both."""
    from . import personal

    out = set()
    if personal.needs_sponsorship("US"):
        out.add("no-sponsorship")
    if not personal._work_auth("US").get("citizen"):
        out.add("citizens-only")
    return out
_KEEP_SEASONS = {"summer 2027", "not stated", ""}
_US = re.compile(r",\s*[A-Z]{2}\b|\bUSA?\b|United States|Remote", re.I)


def _load() -> object:
    try:
        if _CACHE.exists() and (time.time() - _CACHE.stat().st_mtime) < _CACHE_TTL_SEC:
            return json.loads(_CACHE.read_text(encoding="utf-8"))
    except Exception:
        pass
    try:
        import requests

        resp = requests.get(URL, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        try:
            _CACHE.parent.mkdir(parents=True, exist_ok=True)
            _CACHE.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            pass
        return data
    except Exception:
        try:
            return json.loads(_CACHE.read_text(encoding="utf-8")) if _CACHE.exists() else {}
        except Exception:
            return {}


def parse(data: object) -> list[dict]:
    """Filter the feed into simplify_source.fetch_jobs() shape. Never raises."""
    items = data.get("jobs", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    jobs: list[dict] = []
    try:
        drop = _dropped_sponsorship_values()
    except Exception:
        drop = set(_DROP_SPONSORSHIP)
    for it in items:
        try:
            if not isinstance(it, dict):
                continue
            if str(it.get("sponsorship", "")).strip().lower() in drop:
                continue
            if str(it.get("season", "") or "").strip().lower() not in _KEEP_SEASONS:
                continue
            url = str(it.get("url", "") or "")
            loc = str(it.get("location", "") or "")
            if not portals.is_admitted(url) or not _US.search(loc):
                continue
            jobs.append({
                "job_id": f"zshah::{it.get('id') or url}",
                "source": "zshah",
                "title": str(it.get("title", "") or ""),
                "company": str(it.get("company", "") or ""),
                "apply_url": url,
                "location": loc,
                "arrangement": "remote" if it.get("remote") else "",
                "description": "",
                "date_posted": str(it.get("posted_at", "") or ""),
                "sponsorship": "",
            })
        except Exception:
            continue
    return jobs


def fetch_jobs() -> list[dict]:
    try:
        return parse(_load())
    except Exception:
        return []
