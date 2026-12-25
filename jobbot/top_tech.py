"""The ~500 top tech employers, for apply ordering.

Applications to the biggest tech employers go first. Built from the company universe
(docs/company-universe.md): every curated company (big tech, large tech / AI,
fintech, quant), then non-staffing employers ranked by H-1B LCAs filed for
tech roles -- the best size-of-tech-hiring signal there is that also says
they sponsor.

This only reorders the queue (`apply._priority` adds TOP_TECH_BONUS). It
cannot surface a company whose postings never reach the queue: Amazon,
Google, Meta, Apple and Microsoft run their own career sites, which no
source crawls yet.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from jobbot import h1b

UNIVERSE = Path(__file__).resolve().parent / "company_universe.json"
TOP_N = 500
#: Below this many tech LCAs a non-curated employer is not "top tech".
MIN_LCA = 60
_TECH_SECTORS = {"Information Technology", "Communication Services"}


def _norm(name: str) -> str:
    return h1b._norm((name or "").strip())


@lru_cache(maxsize=1)
def companies() -> tuple[str, ...]:
    """Names, curated first, then by tech LCA count. Empty if the file is missing."""
    try:
        rows = json.loads(UNIVERSE.read_text(encoding="utf-8"))["companies"]
    except (OSError, ValueError, KeyError):
        return ()
    pool = [c for c in rows if not c.get("staffing_like") and (c.get("third_party_share") or 0) < 0.5]
    curated = [c for c in pool if any(s.startswith("curated") for s in c.get("sources", []))]
    seen = {id(c) for c in curated}
    rest = sorted((c for c in pool if id(c) not in seen
                   and (c.get("sector") in _TECH_SECTORS or (c.get("h1b_lca_tech") or 0) >= MIN_LCA)),
                  key=lambda c: -(c.get("h1b_lca_tech") or 0))
    return tuple(c["name"] for c in (curated + rest)[:TOP_N])


@lru_cache(maxsize=1)
def _keys() -> frozenset[str]:
    return frozenset(k for k in (_norm(n) for n in companies()) if k)


def is_top(company: str) -> bool:
    """True for a top-tech employer, allowing a legal suffix ("DoorDash USA")."""
    key = _norm(company)
    if not key:
        return False
    keys = _keys()
    if key in keys:
        return True
    parts = key.split(" ")
    return any(" ".join(parts[:i]) in keys for i in range(1, len(parts)))
