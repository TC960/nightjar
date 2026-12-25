"""Row building and the cross-source identity keys discovery deduplicates on.

Every discovery path (the nightly run in `jobbot.run_personal`, the fast lane
in `jobbot.fastlane`) turns a source's job dict into the same row shape here,
so the ranker, the queue and the apply phase see one schema.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from .companies import apply_sponsorship, lookup
from .models import blank_row


def composite_key(company: str, title: str, location: str) -> str:
    """A loose (company, title, city) identity for cross-source dedup."""
    c = (company or "").strip().lower()
    t = (title or "").strip().lower()
    city = (location or "").split(",")[0].strip().lower()
    return f"{c}|{t}|{city}" if c and t else ""


# ATS request-id query params: the same req shows up under these across sources
# (e.g. Simplify links to a Greenhouse posting via ?gh_jid=...), so a URL that
# carries one is a strong exact-duplicate signal the fuzzy key would miss.
_ID_PARAMS = ("gh_jid", "jid", "job_id", "jobid", "reqid", "req_id", "gh_src")


def url_key(apply_url: str) -> str:
    """Canonical apply-URL identity for exact cross-source dedup.

    Prefers an embedded ATS req id (survives host differences); otherwise falls
    back to host (sans www) + path. Query/fragment/tracking params are dropped.
    """
    url = (apply_url or "").strip().lower()
    if not url:
        return ""
    try:
        parts = urlsplit(url if "//" in url else f"//{url}")
    except ValueError:
        return ""
    qs = parse_qs(parts.query)
    for p in _ID_PARAMS:
        vals = qs.get(p)
        if vals and vals[0]:
            return f"{p}:{vals[0]}"
    host = parts.netloc[4:] if parts.netloc.startswith("www.") else parts.netloc
    path = parts.path.rstrip("/")
    key = f"{host}{path}"
    return key if key else ""


def build_row(job: dict, classification, pulled_at: str) -> dict:
    """One discovered job as a queue row: identity, classification and the
    company metadata (size, domain, sponsorship hint)."""
    profile = lookup(job.get("company", ""))
    row = blank_row()
    row.update(
        {
            "job_id": job["job_id"],
            "source": job.get("source", "ats"),
            "title": job.get("title", ""),
            "company": job.get("company", ""),
            "apply_url": job.get("apply_url", ""),
            "location": job.get("location", ""),
            "arrangement": job.get("arrangement", ""),
            "sponsorship": apply_sponsorship(job),
            "date_posted": job.get("date_posted", ""),
            "date_pulled": pulled_at,
            "company_size": profile["company_size"],
            "company_domain": profile["company_domain"],
            "role_domain": classification.role_domain,
            "job_type": classification.job_type,
            "needs_review": "TRUE" if classification.needs_review else "FALSE",
        }
    )
    return row
