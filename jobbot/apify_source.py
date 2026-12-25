"""Optional PAID discovery via Apify — LinkedIn + Workday, both OFF by default.

These two sources have no free public API, so they run through Apify actors:
  LinkedIn : fantastic-jobs/advanced-linkedin-job-search-api  (pay-per-result)
  Workday  : fantastic-jobs/workday-jobs-scraper              (pay-per-usage)

`fetch_linkedin()` / `fetch_workday()` each return [] unless their enable flag is
set AND `APIFY_TOKEN` is present — so the pipeline stays free unless you opt in.
Both normalize to the dict shape every discovery source returns (see `ats_client`):
  job_id, source, title, company, apply_url, location, arrangement, salary,
  sponsorship, date_posted, description
"""

from __future__ import annotations

import hashlib
import html
import re
import sys
from urllib.parse import urlparse

import requests

from . import config

_API_BASE = "https://api.apify.com/v2"
_RUN_TIMEOUT_S = 300

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def _strip_html(text: str) -> str:
    if not text:
        return ""
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", text))).strip()


def _prettify(slug: str) -> str:
    return slug.replace("-", " ").replace("_", " ").strip().title()


def _run_actor(actor_id: str, run_input: dict) -> list[dict]:
    """POST run-sync-get-dataset-items and return the dataset (list of dicts)."""
    url = f"{_API_BASE}/acts/{actor_id}/run-sync-get-dataset-items"
    resp = requests.post(url, params={"token": config.APIFY_TOKEN}, json=run_input, timeout=_RUN_TIMEOUT_S)
    resp.raise_for_status()
    items = resp.json()
    return items if isinstance(items, list) else []


# --- Fantastic.jobs "rich" output (LinkedIn) -------------------------------


def _fantastic_location(item: dict) -> str:
    loc = item.get("locations_derived")
    if isinstance(loc, list) and loc:
        for x in loc:
            if isinstance(x, str) and x.strip():
                return x.strip()
            if isinstance(x, dict):
                seg = ", ".join(str(v) for v in (x.get("city"), x.get("admin"), x.get("country")) if v)
                if seg:
                    return seg
    alt = item.get("locations_alt_raw")
    if isinstance(alt, list) and alt:
        return str(alt[0])
    return ""


def _fantastic_arrangement(item: dict) -> str:
    wa = (item.get("ai_work_arrangement") or "").strip().lower()
    if "remote" in wa:
        return "Remote"
    if "hybrid" in wa:
        return "Hybrid"
    if item.get("remote_derived") is True or item.get("location_type") == "TELECOMMUTE":
        return "Remote"
    return "On-site"


def _fantastic_salary(item: dict) -> str:
    currency = (item.get("ai_salary_currency") or "").strip()
    sym = "$" if currency.upper() == "USD" else (f"{currency} " if currency else "")
    unit = (item.get("ai_salary_unittext") or "").strip()
    suffix = f"/{unit.lower()}" if unit else ""

    def fmt(n) -> str:
        try:
            return f"{sym}{int(float(n)):,}"
        except (TypeError, ValueError):
            return f"{sym}{n}"

    mn, mx = item.get("ai_salary_minvalue"), item.get("ai_salary_maxvalue")
    val = item.get("ai_salary_value")
    if mn and mx:
        return f"{fmt(mn)}–{fmt(mx)}{suffix}"
    if val:
        return f"{fmt(val)}{suffix}"
    if mn:
        return f"{fmt(mn)}+{suffix}"
    return ""


def _norm_fantastic(item: dict, source: str, prefix: str) -> dict:
    return {
        "job_id": f"{prefix}-{item.get('id')}",
        "source": source,
        "title": item.get("title", ""),
        "company": item.get("organization", ""),
        "apply_url": item.get("external_apply_url") or item.get("url") or "",
        "location": _fantastic_location(item),
        "arrangement": _fantastic_arrangement(item),
        "salary": _fantastic_salary(item),
        "sponsorship": "H1B" if item.get("ai_visa_sponsorship") is True else "unknown",
        "date_posted": item.get("date_posted") or item.get("date_created") or "",
        "description": item.get("description_text") or _strip_html(item.get("description_html", "")),
    }


def fetch_linkedin() -> list[dict]:
    if not (config.LINKEDIN_ENABLED and config.APIFY_TOKEN):
        return []

    run_input: dict = {
        "timeRange": config.LINKEDIN_TIME_RANGE,
        "limit": config.LINKEDIN_LIMIT,
        "includeAi": True,
        "descriptionType": "text",
        "removeAgency": True,
        # Interns + full-time; new-grad vs senior is narrowed by our keyword classifier.
        "EmploymentTypeFilter": ["INTERN", "FULL_TIME"],
        # Drop LinkedIn rows already matched to an ATS posting (we get those for free).
        "excludeATSDuplicate": True,
    }
    if config.LINKEDIN_TITLE_SEARCH:
        run_input["titleSearch"] = config.LINKEDIN_TITLE_SEARCH
    if config.LINKEDIN_LOCATIONS:
        run_input["locationSearch"] = config.LINKEDIN_LOCATIONS

    try:
        items = _run_actor(config.APIFY_LINKEDIN_ACTOR_ID, run_input)
    except Exception as exc:
        print(f"[linkedin] fetch failed: {exc}", file=sys.stderr)
        return []

    jobs = []
    for it in items:
        if not isinstance(it, dict):
            continue
        j = _norm_fantastic(it, "linkedin", "li")
        if j["job_id"] and j["apply_url"]:
            jobs.append(j)
    return jobs


# --- Workday "simple" output ----------------------------------------------


def _company_from_workday_url(url: str) -> str:
    """Derive a company slug from a Workday job/board URL (both URL shapes)."""
    try:
        p = urlparse(url)
        host, path = (p.hostname or ""), (p.path or "")
        if "myworkdayjobs.com" in host:
            return host.split(".")[0]
        if "myworkdaysite.com" in host:
            parts = [x for x in path.split("/") if x]
            if "recruiting" in parts:
                i = parts.index("recruiting")
                if i + 1 < len(parts):
                    return parts[i + 1]
        return host.split(".")[0] if host else ""
    except Exception:
        return ""


def _norm_workday(item: dict) -> dict:
    url = item.get("url", "") or ""
    locs = item.get("locations")
    if isinstance(locs, list) and locs:
        location = str(locs[0])
    elif isinstance(locs, str):
        location = locs
    else:
        location = ""
    jid = hashlib.md5(url.encode("utf-8")).hexdigest()[:16] if url else ""
    return {
        "job_id": f"wd-{jid}" if jid else "",
        "source": "workday",
        "title": item.get("title", ""),
        "company": _prettify(_company_from_workday_url(url)),
        "apply_url": url,
        "location": location,
        "arrangement": "Remote" if "remote" in location.lower() else "On-site",
        "salary": "",
        "sponsorship": "unknown",
        "date_posted": item.get("date_posted") or "",
        "description": _strip_html(item.get("description", "")),
    }


def fetch_workday() -> list[dict]:
    if not (config.WORKDAY_ENABLED and config.APIFY_TOKEN and config.WORKDAY_START_URLS):
        return []

    run_input = {
        "startUrls": config.WORKDAY_START_URLS,
        "maxJobs": config.WORKDAY_MAX_JOBS,
        "maxJobsPerUrl": config.WORKDAY_MAX_JOBS,
    }
    try:
        items = _run_actor(config.APIFY_WORKDAY_ACTOR_ID, run_input)
    except Exception as exc:
        print(f"[workday] fetch failed: {exc}", file=sys.stderr)
        return []

    jobs = []
    for it in items:
        if not isinstance(it, dict):
            continue
        j = _norm_workday(it)
        if j["job_id"] and j["apply_url"]:
            jobs.append(j)
    return jobs
