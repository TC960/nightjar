"""Mine ATS board slugs from Simplify's public internship + new-grad JSON feeds.

Greenhouse: boards.greenhouse.io/{slug}
Lever:      jobs.lever.co/{slug}
Ashby:      jobs.ashbyhq.com/{slug}
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import requests

from . import config

# Which internship cycle to mine matters: slugs come from live postings, so
# the 2026 feed surfaces boards for a cycle that has already closed, and
# Summer 2027 is the current cycle. Both years are kept — 2026 boards still carry new-grad
# and off-cycle roles, and a company on last year's list usually still hires.
_SIMPLIFY_SOURCES = (
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev"
    "/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev"
    "/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev"
    "/.github/scripts/listings.json",
)

_PATTERNS: dict[str, re.Pattern] = {
    "gh": re.compile(r"boards\.greenhouse\.io/([^/?#]+)", re.I),
    "lv": re.compile(r"jobs\.lever\.co/([^/?#]+)", re.I),
    "as": re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)", re.I),
    "sr": re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([^/?#]+)", re.I),
    "wk": re.compile(r"apply\.workable\.com/([^/?#]+)", re.I),
}

_CACHE_DIR = Path(__file__).resolve().parent.parent / "data"
_CACHE_TTL_SEC = 24 * 3600

# Aggregator boards — not real company career pages.
_BLOCKLIST = frozenset({
    "internshiplist2000",
    "internshiplist",
    # URL path words, not boards: apply.workable.com/j/<code>, the
    # SmartRecruiters one-click apply UI, API prefixes.
    "j", "api", "oneclick-ui", "sr-jobs",
})

_board_cache: dict[str, tuple[float, list[str]]] = {}


def _fetch_listings(url: str) -> list[dict]:
    try:
        resp = requests.get(url, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []
    except Exception as exc:
        print(f"[discovery] fetch failed ({url}): {exc}", file=sys.stderr)
        return []


def _discover(kind: str) -> list[str]:
    """Cached slug list for one ATS kind (gh / lv / as)."""
    now = time.time()
    cached = _board_cache.get(kind)
    if cached and (now - cached[0]) < _CACHE_TTL_SEC:
        return cached[1]

    cache_path = _CACHE_DIR / f"{kind}_slugs.json"
    if cache_path.exists() and (now - cache_path.stat().st_mtime) < _CACHE_TTL_SEC:
        try:
            slugs = json.loads(cache_path.read_text(encoding="utf-8"))
            _board_cache[kind] = (now, slugs)
            return slugs
        except Exception:
            pass

    pat = _PATTERNS[kind]
    seen: set[str] = set()
    ordered: list[str] = []
    for url in _SIMPLIFY_SOURCES:
        for item in _fetch_listings(url):
            m = pat.search(item.get("url") or "")
            if not m:
                continue
            slug = m.group(1)
            key = slug.lower()
            if key in _BLOCKLIST or key in seen:
                continue
            seen.add(key)
            ordered.append(slug)

    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(ordered), encoding="utf-8")
    _board_cache[kind] = (now, ordered)
    return ordered


_DEAD_PATH = Path(__file__).resolve().parent / "dead_boards.json"
_dead_cache: dict[str, set[str]] | None = None


def dead_boards(kind: str) -> set[str]:
    """Slugs known to 404 — discovered slugs that no longer resolve.

    Board slugs are mined from job-posting URLs, so they keep working long
    after the board itself is gone: the posting URL survives in the feed even
    once the company has deleted the board, been acquired, or migrated ATS.
    Discovery re-adds them on every refresh, so a one-off prune of the cache
    file does not stick — the exclusion has to live somewhere discovery reads.

    Maintained by `python -m jobbot.prune_boards`. Missing file means nothing
    is excluded; this must never be the reason a run fails.
    """
    global _dead_cache
    if _dead_cache is None:
        try:
            raw = json.loads(_DEAD_PATH.read_text(encoding="utf-8"))
            _dead_cache = {k: {s.lower() for s in v} for k, v in raw.items()}
        except Exception:
            _dead_cache = {}
    return _dead_cache.get(kind, set())


_MOVES_PATH = Path(__file__).resolve().parent / "board_moves.json"
_moves_cache: dict[str, tuple[str, str]] | None = None


def moves() -> dict[str, tuple[str, str]]:
    """'<kind>:<old slug>' (lowercase) -> (new kind, new slug).

    A company that changed ATS keeps coming back from the feeds under its old
    slug, which then 404s every night. board_moves.json names where it went
    (verified by hand, docs in the file). Missing file: no moves.
    """
    global _moves_cache
    if _moves_cache is None:
        try:
            raw = json.loads(_MOVES_PATH.read_text(encoding="utf-8")).get("moves") or {}
            _moves_cache = {k.lower(): tuple(v.split(":", 1)) for k, v in raw.items()
                            if ":" in k and ":" in v}
        except Exception:
            _moves_cache = {}
    return _moves_cache


def _moved_in(kind: str) -> list[str]:
    return [slug for (k, slug) in moves().values() if k == kind]


def _merge(
    configured: list[str], discovered: list[str], *, enabled: bool, kind: str = ""
) -> list[str]:
    dead = dead_boards(kind) if kind else set()
    moved_out = {k.split(":", 1)[1] for k in moves() if k.startswith(f"{kind}:")} if kind else set()
    dead = dead | moved_out
    if kind:
        discovered = list(discovered) + _moved_in(kind)
    seen: set[str] = set()
    merged: list[str] = []
    # Configured slugs are hand-curated, so they are kept even if marked dead —
    # an explicit choice should not be silently overridden by a probe.
    for slug in configured:
        key = slug.lower()
        if key not in seen:
            seen.add(key)
            merged.append(slug)
    if enabled:
        for slug in discovered:
            key = slug.lower()
            if key not in seen and key not in dead:
                seen.add(key)
                merged.append(slug)
    return merged


def _portfolio(kind: str) -> list[str]:
    """Startup boards found through VC/accelerator portfolios.

    Kept in their own file (data/portfolio_slugs.json, written by
    `python -m jobbot.portfolio_discovery`) rather than appended to the
    `<kind>_slugs.json` caches, because `_discover` rewrites those from
    Simplify every 24h and would silently drop them. Missing file: nothing.
    """
    try:
        from .portfolio_discovery import load_portfolio_slugs

        return load_portfolio_slugs().get(kind, [])
    except Exception:
        return []


def _universe(kind: str) -> list[str]:
    """Boards of established companies and H-1B sponsors (jobbot/universe_slugs.json).

    Written by `python -m jobbot.company_universe detect` from DOL LCA
    employers, the S&P 500 and a curated big-tech / fintech / quant list, each
    board validated against the company (docs/company-universe.md). Versioned
    under jobbot/ because data/ is gitignored. Missing file: nothing.
    """
    try:
        from .company_universe import load_universe_slugs

        return load_universe_slugs().get(kind, [])
    except Exception:
        return []


def greenhouse_boards() -> list[str]:
    return _merge(config.ATS_GREENHOUSE_BOARDS, _discover("gh") + _portfolio("gh") + _universe("gh"),
                  enabled=config.GREENHOUSE_DISCOVER_BOARDS, kind="gh")


def lever_boards() -> list[str]:
    return _merge(config.ATS_LEVER_BOARDS, _discover("lv") + _portfolio("lv") + _universe("lv"),
                  enabled=config.LEVER_DISCOVER_BOARDS, kind="lv")


def ashby_boards() -> list[str]:
    return _merge(config.ATS_ASHBY_BOARDS, _discover("as") + _portfolio("as") + _universe("as"),
                  enabled=config.ASHBY_DISCOVER_BOARDS, kind="as")


def smartrecruiters_boards() -> list[str]:
    """SmartRecruiters company identifiers (e.g. "BoschGroup", "LinkedIn3").

    Discovery only, off by default (SMARTRECRUITERS_DISCOVER_BOARDS): no apply
    worker or playbook for SmartRecruiters exists yet (docs/company-universe.md).
    """
    if not getattr(config, "SMARTRECRUITERS_DISCOVER_BOARDS", False):
        return []
    return _merge(getattr(config, "ATS_SMARTRECRUITERS_BOARDS", []), _discover("sr") + _universe("sr"),
                  enabled=True, kind="sr")


def workable_boards() -> list[str]:
    """Workable account slugs. Discovery only, off by default
    (WORKABLE_DISCOVER_BOARDS), for the same reason as SmartRecruiters."""
    if not getattr(config, "WORKABLE_DISCOVER_BOARDS", False):
        return []
    return _merge(getattr(config, "ATS_WORKABLE_BOARDS", []), _discover("wk") + _universe("wk"),
                  enabled=True, kind="wk")
