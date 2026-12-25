"""Greenhouse jobs behind a company's own careers domain -> the public Greenhouse form.

Stripe, Coinbase, Roblox, Lyft, Waymo, Epic Games, Akuna, Nuro... post at
`stripe.com/jobs/search?gh_jid=4000000001`. portals.portal_of calls that
`other`, so apply skipped every one of them, while the same opening has a
public form at `job-boards.greenhouse.io/<board>/jobs/<id>` that the
Greenhouse worker already handles (2026-10-08: the big names were missing
from the queue).

A rewrite happens only when the Greenhouse API confirms that board holds that
job id, so a wrong guess at the board costs a skipped row, never a wrong form.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from jobbot import h1b, portals

UNIVERSE = Path(__file__).resolve().parent / "company_universe.json"
API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{jid}"
FORM = "https://job-boards.greenhouse.io/{slug}/jobs/{jid}"


def gh_jid(url: str) -> str:
    q = parse_qs(urlparse(url or "").query)
    jid = (q.get("gh_jid") or [""])[0]
    return jid if re.fullmatch(r"\d{5,}", jid) else ""


@lru_cache(maxsize=1)
def _boards() -> dict[str, str]:
    """normalised company name -> Greenhouse board slug, from the company universe."""
    try:
        rows = json.loads(UNIVERSE.read_text(encoding="utf-8"))["companies"]
    except (OSError, ValueError, KeyError):
        return {}
    return {h1b._norm(c["name"]): c["board"] for c in rows
            if c.get("ats") == "gh" and c.get("board") and c.get("name")}


def _candidates(company: str) -> list[str]:
    key = h1b._norm(company or "")
    out = []
    if key in _boards():
        out.append(_boards()[key])
    squashed = re.sub(r"[^a-z0-9]", "", key)
    if squashed and squashed not in out:
        out.append(squashed)
    return out


def _exists(slug: str, jid: str) -> bool:
    import requests
    try:
        return requests.get(API.format(slug=slug, jid=jid), timeout=10).status_code == 200
    except Exception:
        return False


def resolve(row: dict, exists=_exists) -> str:
    """The public Greenhouse form URL for an `other`-portal row, or ''."""
    url = row.get("apply_url") or ""
    if portals.portal_of(url) != "other":
        return ""
    jid = gh_jid(url)
    if not jid:
        return ""
    for slug in _candidates(row.get("company", "")):
        if exists(slug, jid):
            return FORM.format(slug=slug, jid=jid)
    return ""


def rewrite(rows: list[dict], exists=_exists) -> tuple[list[dict], int]:
    """Rows with confirmed Greenhouse forms rewritten (original kept as
    `listing_url`), and how many were rewritten. Never raises."""
    out, n = [], 0
    for r in rows:
        try:
            form = resolve(r, exists)
        except Exception:
            form = ""
        if form:
            out.append(dict(r, apply_url=form, listing_url=r.get("apply_url", ""), portal="greenhouse"))
            n += 1
        else:
            out.append(r)
    return out, n
