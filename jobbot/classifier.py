"""Keyword classifier — pure, deterministic, NO LLM.

Two independent decisions per job:
  * job_type     -> internship | newgrad   (also the filter: neither => DROP)
  * role_domain  -> AI, DSAE, Quant, SWE, Hardware, Cybersecurity, PM, other

A job is also DROPPED when its dominant role_domain match is an EXCLUDED bucket
(Bioinformatics).

Keyword lists live in config.py (the tuning surface).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import config
from .models import (
    EXCLUDED_ROLE_DOMAINS,
    JOB_TYPE_INTERNSHIP,
    JOB_TYPE_NEWGRAD,
    ROLE_OTHER,
)

_WS = re.compile(r"\s+")
# US state/DC suffix on location strings, e.g. "San Francisco, CA".
_US_STATE_SUFFIX = re.compile(
    r",\s*(AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|"
    r"MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|"
    r"WI|WY|DC)\b",
    re.IGNORECASE,
)

_EXCLUDED = set(EXCLUDED_ROLE_DOMAINS)

# Keyword matching is WHOLE-TOKEN, not substring.
_KW_CACHE: dict[str, re.Pattern] = {}


def _kw_pattern(keyword: str) -> re.Pattern:
    pat = _KW_CACHE.get(keyword)
    if pat is None:
        pat = re.compile(rf"(?<!\w){re.escape(keyword)}(?!\w)", re.IGNORECASE)
        _KW_CACHE[keyword] = pat
    return pat


@dataclass(frozen=True)
class Classification:
    job_type: str
    role_domain: str
    needs_review: bool


def _contains_any(haystack: str, keywords: list[str]) -> bool:
    return any(_kw_pattern(kw).search(haystack) for kw in keywords)


def _non_us_title_markers() -> list[str]:
    """NON_US_TITLE_MARKERS, minus the UK ones while UK roles are wanted
    (config.include_uk()): job_country decides those instead."""
    if not config.include_uk():
        return config.NON_US_TITLE_MARKERS
    uk = set(config.UK_TITLE_DROP_MARKERS)
    return [m for m in config.NON_US_TITLE_MARKERS if m not in uk]


def should_drop_title(title: str) -> bool:
    """Hard drops from the title — recruiting, HR, senior, PhD, non-tech, non-US."""
    hay = f" {title.lower()} "
    if _contains_any(hay, config.DROP_TITLE_KEYWORDS):
        return True
    if _contains_any(hay, _non_us_title_markers()):
        return True
    if _contains_any(hay, config.SENIOR_TITLE_KEYWORDS):
        return True
    if _contains_any(hay, config.PHD_TITLE_KEYWORDS):
        return True
    return False


# Bare workplace tokens carry no place — can't tell country, so keep.
_WORKPLACE_ONLY_LOC = frozenset({
    "remote", "hybrid", "in-office", "in office", "on-site", "onsite", "on site",
})


def is_us_location(location: str) -> bool:
    """ALLOWLIST: keep only when the role positively resolves to the US, or the
    location is a bare workplace token / omitted. Any recognizable place that
    isn't US is dropped — so new foreign cities can't leak in just because we
    never added them to a denylist.
    """
    if not config.GEO_US_ONLY:
        return True
    loc = (location or "").strip()
    if not loc:
        return True  # ATS often omit country — don't over-drop
    lower = loc.lower()
    hay = f" {lower} "

    # 1. Strongest US signal: an explicit state/DC suffix (", CA"). Beats the
    #    country veto so "Athens, GA" / "Paris, TX" stay.
    if _US_STATE_SUFFIX.search(loc):
        return True
    for marker in config.US_LOCATION_MARKERS:
        if marker in lower:
            return True

    # 2. Foreign country / region veto (bounded). Resolves ambiguous city names
    #    such as "Ontario, Canada" before the US-city allowlist runs.
    for marker in config.NON_US_COUNTRY_MARKERS:
        if _kw_pattern(marker).search(hay):
            return False

    # 3. Bare workplace token, no place — keep (arrangement handled elsewhere).
    if lower in _WORKPLACE_ONLY_LOC:
        return True

    # 4. Positive US allowlist: a US state name or a known US city.
    for name in config.US_STATE_NAMES:
        if _kw_pattern(name).search(hay):
            return True
    for city in config.US_CITIES:
        if _kw_pattern(city).search(hay):
            return True

    # 5. Recognizable place that didn't match the US allowlist — drop.
    return False


_CA_PROVINCE_SUFFIX = re.compile(r",\s*(ON|BC|QC|AB|MB|NS|NB|SK)\b")


def _us_strong(location: str) -> bool:
    """The location names the US outright: a state suffix, a US marker, or a
    US state's full name. Beats every UK city name ("Cambridge, MA")."""
    if _US_STATE_SUFFIX.search(location):
        return True
    lower = location.lower()
    if any(marker in lower for marker in config.US_LOCATION_MARKERS):
        return True
    hay = f" {lower} "
    return any(_kw_pattern(name).search(hay) for name in config.US_STATE_NAMES)


def is_uk_location(location: str) -> bool:
    """A UK country or city name in the location, and nothing that puts that
    city in Canada, Australia or the US ("London, ON", "Birmingham, AL")."""
    loc = (location or "").strip()
    if not loc or _us_strong(loc) or _CA_PROVINCE_SUFFIX.search(loc):
        return False
    hay = f" {loc.lower()} "
    if any(_kw_pattern(v).search(hay) for v in config.UK_LOCATION_VETO):
        return False
    return any(_kw_pattern(m).search(hay) for m in config.UK_LOCATION_MARKERS)


def job_country(title: str, location: str) -> str | None:
    """"US", "UK", or None (drop), from the posting's location and title.

    Which of these the applicant wants is a separate question, answered by
    run_personal.region_of from the profile. UK postings are recognised only
    while config.include_uk() (UK is one of the profile's countries); without
    it this is the US-only gate: "US" where is_us_location kept a row, None
    where it dropped.

      1. A location that names the US outright -> "US". A title that also says
         UK ("Software Engineer, UK" at "Austin, TX") is contradictory and
         dropped.
      2. A UK location, or a UK title with no place in the location -> "UK".
      3. Otherwise the US allowlist decides, unchanged.
    """
    loc = (location or "").strip()
    include_uk = config.include_uk()
    uk_title = include_uk and _contains_any(
        f" {(title or '').lower()} ", config.UK_TITLE_MARKERS)
    if loc and _us_strong(loc):
        return None if uk_title else "US"
    if include_uk:
        if is_uk_location(loc):
            return "UK"
        if uk_title and (not loc or loc.lower() in _WORKPLACE_ONLY_LOC):
            return "UK"
    return "US" if is_us_location(loc) else None


def detect_job_type(title: str, description: str, employment_type: str = "") -> str | None:
    """internship / newgrad from TITLE, or ATS employment type (Ashby/Lever)."""
    hay = title.lower()
    is_intern = _contains_any(hay, config.INTERNSHIP_KEYWORDS)
    is_newgrad = _contains_any(hay, config.NEWGRAD_KEYWORDS)
    if is_intern:
        return JOB_TYPE_INTERNSHIP
    if is_newgrad:
        return JOB_TYPE_NEWGRAD
    et = (employment_type or "").strip().lower()
    if et in ("intern", "internship", "co-op", "coop"):
        return JOB_TYPE_INTERNSHIP
    return None


def role_domains_in(text: str) -> list[str]:
    """Distinct role domains (incl. excluded) whose keywords appear, in precedence order."""
    hay = (text or "").lower()
    matched: list[str] = []
    for role_domain, keywords in config.ROLE_DOMAIN_KEYWORDS:
        if _contains_any(hay, keywords):
            matched.append(role_domain)
    return matched


def real_role_domains_in(text: str) -> list[str]:
    """Matched role domains excluding the excluded ones."""
    return [d for d in role_domains_in(text) if d not in _EXCLUDED]


def detect_role_domain(title: str, description: str) -> str:
    """First-match-by-precedence on the title; fall back to description; else `other`."""
    title_domains = role_domains_in(title)
    if title_domains:
        return title_domains[0]
    desc_domains = role_domains_in(description)
    if desc_domains:
        return desc_domains[0]
    return ROLE_OTHER


# Back-compat aliases
categories_in = role_domains_in
real_categories_in = real_role_domains_in
detect_category = detect_role_domain


def classify(
    title: str,
    description: str = "",
    company: str = "",
    employment_type: str = "",
) -> Classification | None:
    """Full classification for one job. Returns None if the job should be DROPPED."""
    if should_drop_title(title):
        return None

    job_type = detect_job_type(title, description, employment_type)
    if job_type is None:
        return None

    title_domains = role_domains_in(title)
    desc_domains = role_domains_in(description)
    if title_domains:
        role_domain, from_title = title_domains[0], True
    elif desc_domains:
        role_domain, from_title = desc_domains[0], False
    else:
        role_domain, from_title = ROLE_OTHER, False

    if role_domain in _EXCLUDED:
        return None

    ambiguous_title = len(real_role_domains_in(title)) >= 2
    description_only = role_domain != ROLE_OTHER and not from_title

    if config.STRICT_CLASSIFY:
        if role_domain == ROLE_OTHER:
            return None
        if description_only:
            return None

    needs_review = role_domain == ROLE_OTHER or ambiguous_title or description_only

    return Classification(
        job_type=job_type,
        role_domain=role_domain,
        needs_review=needs_review,
    )
