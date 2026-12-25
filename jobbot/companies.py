"""Company metadata lookup — size, domain, sponsorship hints."""

from __future__ import annotations

from . import config
from .models import (
    DOMAIN_AI,
    DOMAIN_AUTONOMY,
    DOMAIN_BIG_TECH,
    DOMAIN_CONSUMER,
    DOMAIN_CONSULTING,
    DOMAIN_CYBERSECURITY,
    DOMAIN_DEFENSE,
    DOMAIN_ENTERPRISE,
    DOMAIN_FINTECH,
    DOMAIN_GAMING,
    DOMAIN_HARDWARE,
    DOMAIN_HEALTHTECH,
    DOMAIN_UNKNOWN,
    SIZE_UNKNOWN,
    SPONSOR_UNKNOWN,
)
from . import sponsorship


def _norm(name: str) -> str:
    return (name or "").strip().lower()


def _in_set(company: str, names: set[str]) -> bool:
    if company in names:
        return True
    return any(n in company or company in n for n in names if len(n) > 3)


def _infer_domain(company: str) -> str:
    """Best-effort domain from company name sets (after explicit profile miss)."""
    checks = (
        (config.COMPANIES_DEFENSE, DOMAIN_DEFENSE),
        (config.COMPANIES_CONSULTING, DOMAIN_CONSULTING),
        (config.COMPANIES_FINTECH, DOMAIN_FINTECH),
        (config.COMPANIES_AUTONOMY, DOMAIN_AUTONOMY),
        (config.COMPANIES_AI, DOMAIN_AI),
        (config.COMPANIES_CYBERSECURITY, DOMAIN_CYBERSECURITY),
        (config.COMPANIES_HARDWARE, DOMAIN_HARDWARE),
        (config.COMPANIES_HEALTHTECH, DOMAIN_HEALTHTECH),
        (config.COMPANIES_GAMING, DOMAIN_GAMING),
        (config.COMPANIES_CONSUMER, DOMAIN_CONSUMER),
        (config.COMPANIES_ENTERPRISE, DOMAIN_ENTERPRISE),
        (config.COMPANIES_BIG_TECH, DOMAIN_BIG_TECH),
    )
    for names, domain in checks:
        if _in_set(company, names):
            return domain
    return DOMAIN_UNKNOWN


def lookup(company: str) -> dict[str, str]:
    """Return company_size and company_domain for a company name."""
    key = _norm(company)
    profile = config.COMPANY_PROFILES.get(key, {})
    return {
        "company_size": profile.get("size", SIZE_UNKNOWN),
        "company_domain": profile.get("domain", _infer_domain(key)),
    }


def apply_sponsorship(job: dict) -> str:
    """Job-level sponsorship if known; else Simplify company hint; else unknown."""
    explicit = (job.get("sponsorship") or "").strip()
    if explicit and explicit.lower() not in ("unknown", ""):
        return explicit
    hint = sponsorship.lookup_company(job.get("company", ""))
    return hint if hint != SPONSOR_UNKNOWN else SPONSOR_UNKNOWN
