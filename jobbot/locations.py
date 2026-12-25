"""Location + arrangement normalization from ATS fields and descriptions."""

from __future__ import annotations

import re

# Greenhouse often puts workplace type in location.name instead of a city.
_WORKPLACE_ONLY = frozenset({
    "in-office",
    "in office",
    "on-site",
    "onsite",
    "on site",
    "hybrid",
    "remote",
    "remote-friendly",
    "remote friendly",
})

_US_CITY_STATE = re.compile(
    r"\b([A-Za-z][A-Za-z .'-]{1,40}?),\s*([A-Z]{2})\b"
)
_US_CITY_STATE_COUNTRY = re.compile(
    r"\b([A-Za-z][A-Za-z .'-]{1,40}?),\s*([A-Z]{2})\s*(?:\||•|·|,|\s)*\s*(?:United States|USA|U\.S\.)\b",
    re.I,
)


def _is_workplace_token(loc: str) -> bool:
    return (loc or "").strip().lower() in _WORKPLACE_ONLY


def extract_us_location(text: str) -> str:
    """Best-effort US city, ST from free text (description/title)."""
    if not text:
        return ""
    m = _US_CITY_STATE_COUNTRY.search(text)
    if m:
        return f"{m.group(1).strip()}, {m.group(2)}"
    # Prefer lines mentioning office/location
    for line in text.split("."):
        if any(k in line.lower() for k in ("office", "location", "based in", "based out of")):
            m = _US_CITY_STATE.search(line)
            if m:
                return f"{m.group(1).strip()}, {m.group(2)}"
    m = _US_CITY_STATE.search(text)
    if m:
        return f"{m.group(1).strip()}, {m.group(2)}"
    return ""


def infer_arrangement(raw_location: str, description: str, workplace_type: str = "") -> str:
    blob = f"{raw_location} {workplace_type} {description}".lower()
    if "hybrid" in blob or "days a week" in blob or "days per week" in blob:
        return "Hybrid"
    if "remote" in blob and "hybrid" not in blob:
        if "remote - us" in blob or "remote, us" in blob or "remote (us)" in blob:
            return "Remote"
        if _is_workplace_token(raw_location) and "remote" in raw_location.lower():
            return "Remote"
    if _is_workplace_token(raw_location):
        wt = workplace_type.lower()
        if wt == "remote":
            return "Remote"
        if wt == "hybrid":
            return "Hybrid"
    if "remote" in (raw_location or "").lower():
        return "Remote"
    return "On-site"


def normalize_location(
    raw_location: str,
    description: str = "",
    *,
    offices: list | None = None,
    workplace_type: str = "",
) -> tuple[str, str]:
    """Return (location, arrangement). Fixes GH 'In-Office' → real city when possible."""
    loc = (raw_location or "").strip()
    arrangement = infer_arrangement(loc, description, workplace_type)

    if not _is_workplace_token(loc):
        return loc, arrangement

    # Try Greenhouse offices[]
    if offices:
        for off in offices:
            if isinstance(off, dict) and off.get("name"):
                candidate = str(off["name"]).strip()
                if not _is_workplace_token(candidate):
                    loc = candidate
                    break

    if _is_workplace_token(loc):
        extracted = extract_us_location(description)
        if extracted:
            loc = extracted

    arrangement = infer_arrangement(raw_location or loc, description, workplace_type)
    return loc, arrangement
