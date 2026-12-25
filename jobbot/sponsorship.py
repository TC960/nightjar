"""Company sponsorship hints from public community datasets.

Sources (merged, best signal wins):
  1. SimplifyJobs listings — explicit per-row strings (small but high confidence)
  2. ambicuity/New-Grad-Jobs — company flags.no_sponsorship / us_citizenship_required

Values: H1B | unlikely | citizenship_required | unknown

`unlikely` is informational only — jobs are still posted.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests

from . import config
from .models import SPONSOR_CITIZENSHIP, SPONSOR_H1B, SPONSOR_UNLIKELY, SPONSOR_UNKNOWN

_SIMPLIFY_URL = (
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev"
    "/.github/scripts/listings.json"
)
#: The internship feed. With only the new-grad feed, the pipeline was blind to
#: internships; reading both took the Simplify rows surviving the full filter
#: from 97 to 507 on one measured night.
#:
#: Simplify's Summer2026 feed was byte-identical to Summer2027 (same md5) when
#: checked, so fetching it as well would be a wasted request.
_SIMPLIFY_INTERN_URL = (
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev"
    "/.github/scripts/listings.json"
)
_AMBICUITY_URL = "https://raw.githubusercontent.com/ambicuity/New-Grad-Jobs/main/jobs.json"
_CACHE_DIR = Path(__file__).resolve().parent.parent / "data"
_CACHE_TTL_SEC = 24 * 3600

_SIMPLIFY_RAW = {
    "Offers Sponsorship": SPONSOR_H1B,
    "Does Not Offer Sponsorship": SPONSOR_UNLIKELY,
    "U.S. Citizenship is Required": SPONSOR_CITIZENSHIP,
}

_PRIORITY = {
    SPONSOR_H1B: 4,
    SPONSOR_CITIZENSHIP: 3,
    SPONSOR_UNLIKELY: 2,
    SPONSOR_UNKNOWN: 0,
}

_company_map: dict[str, str] | None = None
_loaded_at: float = 0.0


def _norm(name: str) -> str:
    return (name or "").strip().lower()


def _fetch_json(url: str, cache_name: str) -> object:
    path = _CACHE_DIR / cache_name
    if path.exists() and (time.time() - path.stat().st_mtime) < _CACHE_TTL_SEC:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    try:
        # Tests never download the 10 MB Simplify feeds (found 2026-09-27: a
        # fresh worktree's suite fetched both from GitHub). A stale cache is
        # still read below; a missing one is empty.
        if ("unittest" in sys.modules or "_pytest" in sys.modules) \
                and getattr(requests.get, "__module__", "") == "requests.api":
            raise RuntimeError("network disabled under a test runner")
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        print(f"[sponsorship] fetch failed ({cache_name}): {exc}", file=sys.stderr)
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return [] if cache_name.endswith(".json") else {}
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def _from_simplify(listings: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in listings:
        raw = (item.get("sponsorship") or "").strip()
        mapped = _SIMPLIFY_RAW.get(raw)
        if not mapped:
            continue
        company = _norm(item.get("company_name", ""))
        if company and _PRIORITY.get(mapped, 0) >= _PRIORITY.get(out.get(company, ""), 0):
            out[company] = mapped
    return out


def _from_ambicuity(data: dict) -> dict[str, str]:
    """Aggregate flags per company across all listings."""
    jobs = data.get("jobs", []) if isinstance(data, dict) else []
    no_sponsor: set[str] = set()
    citizenship: set[str] = set()

    for item in jobs:
        company = _norm(item.get("company", ""))
        if not company:
            continue
        flags = item.get("flags") or {}
        if flags.get("us_citizenship_required"):
            citizenship.add(company)
        # Only a positive flag is a signal. `no_sponsorship: false` is the
        # feed's default, not a claim that the company sponsors: on the
        # 2026-03-05 snapshot it was false on all 1,619 rows, and reading it as
        # "sponsors" labelled all 168 companies H1B -- SpaceX, Anduril,
        # Northrop, and Boeing over Simplify's own "citizenship required".
        if flags.get("no_sponsorship") is True:
            no_sponsor.add(company)

    out: dict[str, str] = {}
    for company in citizenship:
        out[company] = SPONSOR_CITIZENSHIP
    for company in no_sponsor - citizenship:
        out[company] = SPONSOR_UNLIKELY
    return out


def _merge(*maps: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in maps:
        for company, value in m.items():
            if _PRIORITY.get(value, 0) >= _PRIORITY.get(out.get(company, ""), 0):
                out[company] = value
    return out


def _ensure_loaded() -> dict[str, str]:
    global _company_map, _loaded_at
    if _company_map is not None and (time.time() - _loaded_at) < _CACHE_TTL_SEC:
        return _company_map
    if not config.SPONSORSHIP_LOOKUP_ENABLED:
        _company_map = {}
        _loaded_at = time.time()
        return _company_map

    simplify_data = _fetch_json(_SIMPLIFY_URL, "simplify_listings.json")
    # Cached here rather than in simplify_source so both the sponsorship map
    # and the job source read one file with one 24h TTL.
    intern_data = _fetch_json(_SIMPLIFY_INTERN_URL, "simplify_internships.json")
    ambicuity_data = _fetch_json(_AMBICUITY_URL, "ambicuity_jobs.json")

    simplify_list = simplify_data if isinstance(simplify_data, list) else []
    if isinstance(intern_data, list):
        simplify_list = simplify_list + intern_data
    ambicuity_dict = ambicuity_data if isinstance(ambicuity_data, dict) else {}

    # Simplify explicit strings beat ambicuity aggregates when both exist.
    _company_map = _merge(_from_ambicuity(ambicuity_dict), _from_simplify(simplify_list))
    _loaded_at = time.time()
    return _company_map


def lookup_company(company: str) -> str:
    return _ensure_loaded().get(_norm(company), SPONSOR_UNKNOWN)
