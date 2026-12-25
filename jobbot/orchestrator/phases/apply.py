"""Phase: apply. One worker session per portal, running concurrently.

Workers write claims, never the ledger. This phase counts outcomes from the
claims files, not from anything a worker says about itself.

Deny hooks follow the signature `fn(tool_name, tool_input) -> str | None`: a
string is the reason the call is refused, None lets it through.
"""
from __future__ import annotations

import asyncio
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from .. import agents, worker_prompt
from .. import contracts as C
from ..contracts import (
    ROOT,
    PhaseResult,
    RunContext,
    claims_dir,
    read_claims,
    slices_dir,
)

#: Seconds between worker starts, so four sessions do not hit BrowserOS at once.
STAGGER_SEC = 20

BROWSER_TOOLS = "mcp__browseros-neo"
GMAIL_READ_TOOLS = [
    "mcp__claude_ai_Gmail__search_threads",
    "mcp__claude_ai_Gmail__get_thread",
    "mcp__claude_ai_Gmail__get_message",
]
ALLOWED_TOOLS = [BROWSER_TOOLS, *GMAIL_READ_TOOLS, "Bash", "Read", "Write", "Edit", "Glob", "Grep"]
DISALLOWED_TOOLS = [
    "mcp__claude_ai_Gmail__send_message",
    "mcp__claude_ai_Gmail__reply",
    "mcp__claude_ai_Gmail__forward",
    "mcp__claude_ai_Gmail__create_draft",
    "mcp__Zapier-MCP",
    "mcp__claude_ai_Slack",
    "WebSearch",
    "Agent",
]


# ---------------------------------------------------------------------------
# Work list
# ---------------------------------------------------------------------------


def _portal(row: dict) -> str:
    from jobbot import portals

    return (row.get("portal") or "").strip() or portals.portal_of(row.get("apply_url", ""))


def _is_blocked(row: dict, blocked: set[str]) -> bool:
    from jobbot import attempts

    return bool(attempts.keys_for(row) & blocked)


def _priority(row: dict) -> float:
    """Score, plus bonuses for full-time new-grad roles, top tech employers
    (jobbot/top_tech.py), companies that just raised (FUNDING_BONUS,
    jobbot/funding_source.py) and fresh postings.

    Full-time roles come first. The bonus only reorders rows of similar
    score; it cannot lift a poor fit over a strong one.
    """
    from jobbot import personal_config

    score = float(row.get("score") or 0)
    if (row.get("job_type") or "").lower() == "newgrad":
        score += personal_config.FULLTIME_BONUS
    from jobbot import top_tech
    if top_tech.is_top(row.get("company", "")):
        score += personal_config.TOP_TECH_BONUS
    # Just raised money (SEC Form D via funding-radar, jobbot/funding_source.py):
    # apply early, while the round is fresh and the team is growing.
    if row.get("funding_filed"):
        score += personal_config.FUNDING_BONUS
    age = _age_days(row.get("date_posted", ""))
    if age is not None:
        if age <= 7:
            score += personal_config.FRESH_WEEK_BONUS
        elif age <= 14:
            score += personal_config.FRESH_FORTNIGHT_BONUS
    return score


def _age_days(date_posted) -> float | None:
    """Days since posting, or None if unknown. Unknown gets no bonus."""
    from datetime import datetime, timezone

    from jobbot.timestamps import parse_dt

    dt = parse_dt(str(date_posted or ""))
    if dt is None:
        return None
    return (datetime.now(timezone.utc) - dt).total_seconds() / 86400


#: Upper edges (days) of the freshness buckets rows are ordered by, newest first.
FRESH_BUCKETS = (3, 7)


def _freshness_bucket(row: dict) -> int:
    """0 (posted <= 3 days ago), 1 (<= 7), 2 (older, up to the cutoff), 3 (unknown).

    Dates first (2026-11-17): the bucket is the first sort key and
    `_priority` only orders rows inside one bucket, so a strong fit posted
    ten days ago waits behind any fit posted this week.
    """
    age = _age_days(row.get("date_posted", ""))
    if age is None:
        return len(FRESH_BUCKETS) + 1
    for i, edge in enumerate(FRESH_BUCKETS):
        if age <= edge:
            return i
    return len(FRESH_BUCKETS)


def _sort_key(row: dict) -> tuple[int, float]:
    return (_freshness_bucket(row), -_priority(row))


#: How the job_type of a queue row picks its application profile. Every
#: other job_type ("newgrad", or none) is a full-time application.
INTERNSHIP_PROFILE = "internship"
FULL_TIME_PROFILE = "full_time"


def profile_label(name: str) -> str:
    """"full_time" -> "full-time", for the notification caption and the brief."""
    return str(name or "").replace("_", "-")


#: Printed in the notification caption and the brief. Kept as a dict for
#: callers that index it; `profile_label` covers any other profile name.
PROFILE_LABELS = {INTERNSHIP_PROFILE: "internship", FULL_TIME_PROFILE: "full-time"}


def work_country(row: dict) -> str:
    """Which country's work-authorization answers this form gets: one of the
    countries in profile/search.yml (`profile.countries()`).

    The queue row's `country` (run_personal.region_of) decides. A row
    without one is placed from its title and location; anything still
    unplaced gets the first country search.yml lists. A row may name a
    country search.yml does not list: it is returned as it is, and
    build_slices skips it, because answers.yml has no answers for it.
    """
    from jobbot import profile

    countries = list(profile.countries())
    c = str(row.get("country") or "").strip().upper()
    if c in countries or c in profile.SUPPORTED_COUNTRIES:
        return c
    from jobbot.classifier import job_country

    placed = (job_country(row.get("title", ""), row.get("location", "")) or "").upper()
    if placed in countries:
        return placed
    return countries[0] if countries else "US"


def profile_name(row: dict) -> str:
    """The application profile a row is filled with, from its job_type."""
    if (row.get("job_type") or "").lower() == "internship":
        return INTERNSHIP_PROFILE
    return FULL_TIME_PROFILE


def _variant_of(pdf: str) -> str:
    """resume-intern.pdf -> "intern", resume.pdf -> "resume"."""
    stem = Path(str(pdf or "")).stem
    return stem[len("resume-"):] if stem.startswith("resume-") and len(stem) > 7 else stem


def application_profile(row: dict, startup_index=None) -> dict:
    """The profile and resume this row's form must use, set in code so a
    worker never has to choose. Every value comes from the row's profile in
    profile/search.yml (`profile.application_profile`), picked by job_type.

    An internship always uploads its profile's own base resume, never a
    variant a row carries: variants are built from the full-time resume, so
    they state the full-time graduation date. A full-time row keeps a
    `resume_pdf` it already carries. The form and the resume must agree.

    ATS keyword tailoring (tailor_keywords, docs/ats-keywords.md) may then
    replace `resume_pdf` with a Skills-only rebuild of this SAME base, so it
    still states the profile's graduation date.

    `startup_index` is ignored; it is kept so older callers do not break.
    Raises profile.ProfileError when search.yml has no such profile.
    """
    from jobbot import profile

    name = profile_name(row)
    spec = profile.application_profile(name)
    base = str(spec.get("resume_pdf") or "")
    if name == INTERNSHIP_PROFILE or not row.get("resume_pdf"):
        resume, variant = base, _variant_of(base)
    else:
        resume = str(row["resume_pdf"])
        variant = row.get("resume_variant") or _variant_of(resume)
    return {
        "work_country": work_country(row),
        "application_profile": name,
        "expected_graduation": str(spec.get("expected_graduation") or ""),
        "returning_to_school": "yes" if spec.get("returning_to_school") else "no",
        "start_date": str(spec.get("start_date") or ""),
        "further_education": profile.further_education(name),
        "resume_pdf": resume,
        "resume_variant": variant,
    }


def _apply_profiles() -> tuple[str, ...]:
    """The application profiles the apply phase takes: PERSONAL_APPLY_PROFILES
    (personal_config.APPLY_PROFILES) when set, else search.yml apply_profiles."""
    from jobbot import personal_config, profile

    configured = getattr(personal_config, "APPLY_PROFILES", None)
    return tuple(configured) if configured else tuple(profile.apply_profiles())


#: run_id -> {"dropped": int, "error": str} from the last build_slices of that
#: run, so run() can note it without changing build_slices's return type.
_DO_NOT_APPLY: dict[str, dict] = {}


def do_not_apply_dropped_path(run_id: str):
    """Next to slices/, not inside it: the brief globs slices/*.jsonl."""
    return slices_dir(run_id).parent / "do_not_apply_dropped.jsonl"


def _drop_do_not_apply(ctx: RunContext, rows: list[dict]) -> list[dict]:
    """Remove rows on the candidate's do-not-apply list (jobbot/do_not_apply.py).

    Filters in memory only; the queue file is never rewritten. An unreadable
    list blocks nothing and is reported, never fatal: it can only ever remove
    jobs, so failing open costs one night of the old behaviour.
    """
    from jobbot import do_not_apply

    try:
        kept, dropped = do_not_apply.filter_rows(rows)
    except Exception as exc:
        _DO_NOT_APPLY[ctx.run_id] = {"dropped": 0, "error": f"{type(exc).__name__}: {exc}"}
        return rows

    path = do_not_apply_dropped_path(ctx.run_id)
    if dropped:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(
            json.dumps({"job_id": r.get("job_id"), "company": r.get("company"),
                        "title": r.get("title"), "portal": _portal(r),
                        "entry_id": e.id, "entry": do_not_apply.describe(e)}) + "\n"
            for r, e in dropped
        ), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    _DO_NOT_APPLY[ctx.run_id] = {"dropped": len(dropped), "error": ""}
    return kept


#: run_id -> rows moved from `other` to the public Greenhouse form (gh_custom).
_GH_CUSTOM: dict[str, int] = {}

#: run_id -> {"dropped": int, "companies": int, "error": str}, as _DO_NOT_APPLY.
_REJECTED: dict[str, dict] = {}


def rejected_dropped_path(run_id: str):
    return slices_dir(run_id).parent / "rejected_dropped.jsonl"


def _drop_rejected(ctx: RunContext, rows: list[dict]) -> list[dict]:
    """Remove rows at companies that have already rejected the candidate.

    The record is out/applications/responses.jsonl (jobbot/responses.py).
    Like the do-not-apply list it only ever removes jobs and fails open.
    """
    from jobbot import responses

    try:
        companies = responses.rejected_companies()
        # Not `companies`: the full rejections also carry each company's board
        # slugs and Workday tenant, so a rejection from "Globex" skips a "Globex Labs" posting.
        kept, dropped = responses.filter_rejected(rows)
    except Exception as exc:
        _REJECTED[ctx.run_id] = {"dropped": 0, "companies": 0, "error": f"{type(exc).__name__}: {exc}"}
        return rows

    path = rejected_dropped_path(ctx.run_id)
    if dropped:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(
            json.dumps({"job_id": r.get("job_id"), "company": r.get("company"),
                        "title": r.get("title"), "portal": _portal(r),
                        "rejected_by": c}) + "\n"
            for r, c in dropped
        ), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    _REJECTED[ctx.run_id] = {"dropped": len(dropped), "companies": len(companies), "error": ""}
    return kept


def _rejected_notes(run_id: str) -> list[str]:
    info = _REJECTED.pop(run_id, None) or {}
    if info.get("error"):
        return [f"rejections unreadable, nothing dropped for them: {info['error']}"]
    if info.get("dropped"):
        return [f"dropped {info['dropped']} queued job(s) at {info['companies']} company(ies) "
                f"that already rejected the candidate; see {rejected_dropped_path(run_id).name}"]
    return []


def _do_not_apply_notes(run_id: str) -> list[str]:
    info = _DO_NOT_APPLY.pop(run_id, None) or {}
    if info.get("error"):
        return [f"do-not-apply list unreadable, nothing blocked: {info['error']}"]
    if info.get("dropped"):
        return [f"do-not-apply list removed {info['dropped']} queued job(s); "
                f"see {do_not_apply_dropped_path(run_id).name}"]
    return []


#: run_id -> {"dropped": int, "days": int}, as _DO_NOT_APPLY.
_STALE: dict[str, dict] = {}


def stale_dropped_path(run_id: str):
    return slices_dir(run_id).parent / "stale_dropped.jsonl"


def _drop_stale(ctx: RunContext, rows: list[dict]) -> list[dict]:
    """Remove postings older than MAX_POSTING_AGE_DAYS (2026-11-17).

    A row whose date is unknown is kept; `_sort_key` puts it after every dated
    row. Filters in memory only, like the other drops.
    """
    from jobbot import personal_config

    days = personal_config.MAX_POSTING_AGE_DAYS
    kept, dropped = [], []
    for r in rows:
        age = _age_days(r.get("date_posted", ""))
        (dropped if age is not None and age > days else kept).append((r, age))

    path = stale_dropped_path(ctx.run_id)
    if dropped:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(
            json.dumps({"job_id": r.get("job_id"), "company": r.get("company"),
                        "title": r.get("title"), "portal": _portal(r),
                        "date_posted": r.get("date_posted"), "age_days": round(age, 1)}) + "\n"
            for r, age in dropped
        ), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    _STALE[ctx.run_id] = {"dropped": len(dropped), "days": days}
    return [r for r, _ in kept]


def _stale_notes(run_id: str) -> list[str]:
    info = _STALE.pop(run_id, None) or {}
    if info.get("dropped"):
        return [f"skipped {info['dropped']} queued job(s) posted more than {info['days']} days "
                f"ago; see {stale_dropped_path(run_id).name}"]
    return []


#: run_id -> {"capped": int, "companies": int, "error": str}, as _DO_NOT_APPLY.
_COMPANY_CAP: dict[str, dict] = {}


def company_capped_path(run_id: str):
    return slices_dir(run_id).parent / "company_capped.jsonl"


def _recent_sent(days: int) -> list[dict]:
    """Ledger rows submitted in the last `days` days. Never raises: an
    unreadable ledger caps nothing (fails open, like the other drops)."""
    from datetime import timedelta, timezone

    from jobbot.timestamps import parse_dt

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    try:
        lines = C.SENT.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        at = parse_dt(str(r.get("submitted_at") or ""))
        if at is not None and at >= cutoff:
            out.append(r)
    return out


class _CompanyCap:
    """At most `limit` applications per company in a rolling window, counting
    the sent ledger and the rows already placed in tonight's slices
    (before this, one company could get many applications).

    One company is matched the way rejections are (jobbot.responses): equal
    `company_key`s or a shared board slug, or one name being the other plus a
    legal suffix -- so "DoorDash USA" counts against "DoorDash", while
    "Applied Materials" and "Applied Intuition" stay apart.
    """

    def __init__(self, limit: int, recent: list[dict]):
        from jobbot import responses

        self._r = responses
        self.limit = limit
        self.taken = [(r.get("company") or "", responses.row_keys(r)) for r in recent]

    def _count(self, row: dict) -> int:
        name, keys = row.get("company") or "", self._r.row_keys(row)
        return sum(1 for n, k in self.taken
                   if self._r.keys_match(keys, k) or self._r.company_matches(name, n))

    def admit(self, row: dict) -> tuple[bool, int]:
        """(placed?, how many this company already had). Placing counts it."""
        n = self._count(row)
        if n >= self.limit:
            return False, n
        self.taken.append((row.get("company") or "", self._r.row_keys(row)))
        return True, n


def _company_cap_notes(run_id: str) -> list[str]:
    info = _COMPANY_CAP.pop(run_id, None) or {}
    if info.get("error"):
        return [f"company cap unavailable, nothing capped: {info['error']}"]
    if info.get("capped"):
        return [f"held back {info['capped']} job(s) at {info['companies']} company(ies) already at "
                f"{info['limit']} application(s) in {info['days']} days; "
                f"see {company_capped_path(run_id).name}"]
    return []


def _write_capped(run_id: str, capped: list[tuple[dict, int]], limit: int, days: int) -> None:
    path = company_capped_path(run_id)
    if capped:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(
            json.dumps({"job_id": r.get("job_id"), "company": r.get("company"),
                        "title": r.get("title"), "portal": _portal(r),
                        "already": n, "limit": limit, "days": days}) + "\n"
            for r, n in capped
        ), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def _write_slices(run_id: str, slices: dict[str, list[dict]]) -> None:
    out = slices_dir(run_id)
    out.mkdir(parents=True, exist_ok=True)
    for p, prow in slices.items():
        (out / f"{p}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in prow), encoding="utf-8"
        )


#: run_id -> rows skipped because answers.yml has no work_authorization for
#: their country.
_NO_ANSWERS: dict[str, int] = {}


def _country_notes(run_id: str, slices: dict[str, list[dict]]) -> list[str]:
    """One note per work country other than the first search.yml lists, and
    one for rows skipped because answers.yml cannot answer for their country."""
    from jobbot import profile

    first = next(iter(profile.countries()), "US")
    per = Counter(r.get("work_country") for rows in slices.values() for r in rows)
    notes = [f"{n} {cc} job(s) in the slices, answered from work_authorization.{cc}"
             for cc, n in sorted(per.items()) if cc and cc != first]
    skipped = _NO_ANSWERS.pop(run_id, 0)
    if skipped:
        notes.append(f"skipped {skipped} job(s) in a country answers.yml has no "
                     "work_authorization block for")
    return notes


def tailor_keywords(ctx: RunContext, slices: dict[str, list[dict]]) -> tuple[dict[str, list[dict]], list[str]]:
    """ATS keyword tailoring (docs/ats-keywords.md), before any worker starts.

    Builds a Skills-only tailored PDF for each row a worker can reach and
    points the row's `resume_pdf` at it; every other row keeps its base
    resume. Workers only ever upload `resume_pdf`; they never build a file.
    Never raises: on any failure the slices are returned unchanged.
    """
    from jobbot import ats_keywords, personal_config

    if not personal_config.ATS_KEYWORDS_ENABLED:
        return slices, ["ATS keyword tailoring is off (ATS_KEYWORDS_ENABLED)"]
    try:
        ceilings = {p: ctx.budget(p)[1] for p in slices}
        new, summary = ats_keywords.tailor_slices(ctx.dir, slices, ceilings, run_id=ctx.run_id)
    except Exception as exc:  # tailor_slices never raises; belt and braces
        return slices, [f"ATS keyword tailoring failed, base resumes kept: {exc}"]
    _write_slices(ctx.run_id, new)
    return new, ats_keywords.summary_notes(summary)


def build_slices(ctx: RunContext) -> dict[str, list[dict]]:
    """Sorted, deduped, unblocked rows per portal, written to slices_dir.

    Order: freshness bucket, then `_priority` (dates first). Postings older
    than MAX_POSTING_AGE_DAYS are skipped, and no company gets more than
    MAX_APPS_PER_COMPANY in COMPANY_CAP_DAYS. Only the application profiles
    in search.yml apply_profiles are applied with, and only in countries
    answers.yml has work_authorization for.
    """
    from jobbot import attempts, personal_config, run_personal

    rows = sorted(ctx.queue_rows, key=_sort_key)
    # Greenhouse jobs on a company's own domain (stripe.com/...?gh_jid=) get
    # the public Greenhouse form, before dedup so the new URL is checked too.
    from jobbot import gh_custom
    rows, _GH_CUSTOM[ctx.run_id] = gh_custom.rewrite(rows)
    rows = run_personal._drop_already_applied(rows)
    blocked = attempts.blocked_keys()
    rows = [r for r in rows if not _is_blocked(r, blocked)]
    rows = _drop_do_not_apply(ctx, rows)
    rows = _drop_rejected(ctx, rows)
    rows = _drop_stale(ctx, rows)

    limit, days = personal_config.MAX_APPS_PER_COMPANY, personal_config.COMPANY_CAP_DAYS
    try:
        cap = _CompanyCap(limit, _recent_sent(days))
        _COMPANY_CAP[ctx.run_id] = {"capped": 0, "companies": 0, "limit": limit,
                                    "days": days, "error": ""}
    except Exception as exc:  # fails open, like the other drops
        cap = None
        _COMPANY_CAP[ctx.run_id] = {"capped": 0, "companies": 0, "limit": limit, "days": days,
                                    "error": f"{type(exc).__name__}: {exc}"}
    capped: list[tuple[dict, int]] = []

    from jobbot import profile

    known_profiles = set(profile.application_profiles())
    apply_profiles = _apply_profiles()
    answerable = {cc for cc in profile.countries()
                  if cc in (profile.answers().get("work_authorization") or {})}
    no_answers: list[dict] = []
    slices: dict[str, list[dict]] = {}
    for row in rows:
        p = _portal(row)
        if p not in ctx.portals:
            continue
        name = profile_name(row)
        if ctx.profile and name != ctx.profile:
            continue
        allowed = C.PORTAL_PROFILES.get(p)
        if allowed and name not in allowed:
            continue
        if name not in apply_profiles or name not in known_profiles:
            continue  # search.yml apply_profiles (or the env override) leaves it out
        prof = application_profile(row)
        if prof["work_country"] not in answerable:
            no_answers.append(row)
            continue
        if cap is not None:
            placed, already = cap.admit(row)
            if not placed:
                capped.append((row, already))
                continue
        slices.setdefault(p, []).append(dict(row, portal=p, **prof))
    _NO_ANSWERS[ctx.run_id] = len(no_answers)

    if cap is not None:
        _write_capped(ctx.run_id, capped, limit, days)
        from jobbot import responses
        _COMPANY_CAP[ctx.run_id].update(
            capped=len(capped),
            companies=len({responses.company_key(r.get("company") or "") for r, _ in capped}))
    _write_slices(ctx.run_id, slices)
    return slices


# ---------------------------------------------------------------------------
# Deny hooks
# ---------------------------------------------------------------------------

_GMAIL_WRITE = re.compile(r"mcp__claude_ai_Gmail__(send|reply|forward|create_draft|update_draft|"
                          r"delete|trash|label|unlabel|apply|create_label|update_label|"
                          r"mark|untrash|update_message)", re.I)
_LEDGER = re.compile(r"sent\.jsonl|record_sent|mark_notified", re.I)
_QUEUE_WRITE = re.compile(
    r"personal_applications\.jsonl.*(>|write|open\([^)]*['\"][wa])|"
    r"(>|>>|tee|cp|mv|sed\s+-i|rm)\s+[^|;&]*personal_applications\.jsonl",
    re.I,
)
_SUBMIT = re.compile(r"submit", re.I)
#: Resumes are built by the orchestrator only (docs/ats-keywords.md). A worker
#: may read them (stat, wc -c, shasum) but never create, copy over, or remove
#: one: the 2026-09-20 forged resume was a file an agent generated.
_RESUME_WRITE = re.compile(
    r"(\btee\b|\bcp\b|\bmv\b|\brsync\b|\bsed\s+-i|\brm\b|\bln\b|\btouch\b|\bdd\b|\binstall\b|"
    r"\bchmod\b|latexmk|pdflatex|xelatex|write_bytes|write_text|open\([^)]*['\"][wax])",
    re.I,
)
#: Where resumes live: built ones under out/resumes, the candidate's own base
#: PDFs under profile/resumes (profile.example/resumes in tests).
_RESUME_DIRS = re.compile(r"out/resumes|profile(?:\.example)?/resumes")
#: A redirect only counts when its target is a resume directory, so a size
#: check like `stat -f%z out/resumes/... 2>/dev/null` stays allowed.
_RESUME_REDIRECT = re.compile(
    r">>?\s*['\"]?[^\s|;&'\"]*(?:out/resumes|profile(?:\.example)?/resumes)")


def deny_gmail_write(tool: str, tool_input: dict) -> str | None:
    if _GMAIL_WRITE.search(tool or ""):
        return "workers may only read Gmail"
    return None


def deny_ledger(tool: str, tool_input: dict) -> str | None:
    if tool == "Bash" and _LEDGER.search(str((tool_input or {}).get("command", ""))):
        return ("workers never write the ledger: record a claim with "
                "jobbot.orchestrator.claims; the verifier records submissions")
    if tool in ("Edit", "Write") and _LEDGER.search(str((tool_input or {}).get("file_path", ""))):
        return "workers never edit the ledger"
    return None


def deny_queue_write(tool: str, tool_input: dict) -> str | None:
    if tool == "Bash" and _QUEUE_WRITE.search(str((tool_input or {}).get("command", ""))):
        return "the queue is read-only during apply"
    if tool in ("Edit", "Write") and "personal_applications.jsonl" in str(
        (tool_input or {}).get("file_path", "")
    ):
        return "the queue is read-only during apply"
    return None


def deny_resume_write(tool: str, tool_input: dict) -> str | None:
    msg = ("resumes are built by the orchestrator before apply; upload the row's "
           "resume_pdf exactly as it is and never create or change a file in out/resumes/ "
           "or profile/resumes/")
    if tool == "Bash":
        cmd = str((tool_input or {}).get("command", ""))
        if _RESUME_DIRS.search(cmd) and (_RESUME_WRITE.search(cmd) or _RESUME_REDIRECT.search(cmd)):
            return msg
    if tool in ("Edit", "Write") and _RESUME_DIRS.search(str((tool_input or {}).get("file_path", ""))):
        return msg
    return None


def deny_foreign_agent_name(portal: str):
    expected = worker_prompt.agent_name(portal)

    def hook(tool: str, tool_input: dict) -> str | None:
        if not (tool or "").startswith("mcp__browseros-neo__"):
            return None
        name = (tool_input or {}).get("agentName")
        if name is not None and name != expected:
            return f"use agentName {expected!r} so your tabs stay in your own group"
        return None

    return hook


def deny_submit_in_prepare(tool: str, tool_input: dict) -> str | None:
    """Best-effort: block browser actions that look like a submit click."""
    if not (tool or "").startswith("mcp__browseros-neo__"):
        return None
    if not tool.endswith(("__act", "__run", "__evaluate")):
        return None
    if _SUBMIT.search(json.dumps(tool_input or {})):
        return "no submit click here: prepare mode, or a hand-off portal (the candidate submits)"
    return None


#: Where a worker may Write/Edit. The 2026-09-22 smoke run showed workers need
#: Write for park notes, evidence files and playbook obstacles -- but nothing
#: else: not code, not ledgers, not the profile, not .env.
#: out/applications/pdfs/ added 2026-09-25: the filled-form PDF and the
#: confirmation screenshot that go to the candidate with the run's notification.
_WRITABLE = ("needs-review/", "docs/playbooks/", "out/runs/", "out/logs/", "out/applications/pdfs/",
             "/tmp/", "/private/tmp/")


def deny_outside_writable(tool: str, tool_input: dict) -> str | None:
    if tool not in ("Edit", "Write"):
        return None
    path = str((tool_input or {}).get("file_path", ""))
    # A substring test alone let out/resumes/tailored/x/tmp/... pass as "/tmp/".
    if _RESUME_DIRS.search(path):
        return "workers never write under out/resumes/ or profile/resumes/"
    if re.search(r"(^|/)profile(\.example)?/", path):
        return "workers never edit the profile: it holds the candidate's own answers"
    if any(w in path for w in _WRITABLE) and ".." not in path:
        return None
    return ("workers may only write under needs-review/, docs/playbooks/, "
            "out/runs/, out/logs/, out/applications/pdfs/ or /tmp")


def hooks_for(ctx: RunContext, portal: str) -> list:
    hooks = [deny_gmail_write, deny_ledger, deny_queue_write, deny_outside_writable,
             deny_resume_write, deny_foreign_agent_name(portal)]
    if ctx.mode == "prepare" or portal in C.HANDOFF_PORTALS:
        # Lever: every form carries an invisible hCaptcha the agents must not
        # solve, so its worker fills and hands off; it never clicks submit.
        hooks.append(deny_submit_in_prepare)
    return hooks


# ---------------------------------------------------------------------------
# Workers
# ---------------------------------------------------------------------------


async def _worker(ctx: RunContext, portal: str, n_rows: int, delay: float) -> dict:
    if delay:
        await asyncio.sleep(delay)
    _, ceiling = ctx.budget(portal)
    try:
        res = await agents.run_agent(
            role=f"worker-{portal}",
            prompt=worker_prompt.build(ctx, portal, n_rows),
            system=worker_prompt.SYSTEM,
            allowed_tools=list(ALLOWED_TOOLS),
            disallowed_tools=list(DISALLOWED_TOOLS),
            max_turns=ceiling * 45 + 60,
            deny_hooks=hooks_for(ctx, portal),
            model=C.WORKER_MODEL,
        )
    except Exception as exc:  # the runtime itself blew up
        return {"portal": portal, "ok": False, "error": f"{type(exc).__name__}: {exc}", "self_report": None}
    report = None
    try:
        report = agents.extract_json(getattr(res, "text", "") or "")
    except Exception:
        report = None
    return {
        "portal": portal,
        "ok": bool(getattr(res, "ok", False)),
        "error": getattr(res, "error", "") or "",
        "self_report": report,
    }


def _count(run_id: str) -> tuple[Counter, dict[str, Counter]]:
    total: Counter = Counter()
    per: dict[str, Counter] = {}
    for c in read_claims(run_id):
        total[c.outcome] += 1
        per.setdefault(c.portal, Counter())[c.outcome] += 1
    return total, per


async def run(ctx: RunContext) -> PhaseResult:
    started = datetime.now().isoformat(timespec="seconds")
    claims_dir(ctx.run_id).mkdir(parents=True, exist_ok=True)
    (ROOT / "out" / "applications" / "pdfs").mkdir(parents=True, exist_ok=True)
    slices = build_slices(ctx)
    notes: list[str] = (_do_not_apply_notes(ctx.run_id) + _rejected_notes(ctx.run_id)
                        + _stale_notes(ctx.run_id) + _company_cap_notes(ctx.run_id))
    if _GH_CUSTOM.get(ctx.run_id):
        notes.append(f"{_GH_CUSTOM.pop(ctx.run_id)} job(s) on a company careers domain "
                     "moved to their public Greenhouse form")
    notes += _country_notes(ctx.run_id, slices)
    if slices:
        slices, kw_notes = tailor_keywords(ctx, slices)
        notes += kw_notes

    if not slices:
        return PhaseResult("apply", "skipped", counts={"rows": 0},
                           notes=["no unblocked, unsent rows on an applyable portal", *notes],
                           started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"))

    order = [p for p in ctx.portals if p in slices]
    outcomes = await asyncio.gather(*[
        _worker(ctx, p, len(slices[p]), i * STAGGER_SEC) for i, p in enumerate(order)
    ])

    total, per = _count(ctx.run_id)
    failed = [o for o in outcomes if not o["ok"]]
    for o in failed:
        notes.append(f"worker {o['portal']} ended with an error: {o['error'] or 'unknown'}")
    for o in outcomes:
        sr = o.get("self_report")
        if isinstance(sr, dict) and "submitted" in sr:
            claimed = per.get(o["portal"], Counter())["submitted"]
            if sr.get("submitted") != claimed:
                notes.append(
                    f"worker {o['portal']} said submitted={sr.get('submitted')} but its "
                    f"claims file has {claimed}; the file is what counts"
                )

    if len(failed) == len(outcomes) and sum(total.values()) == 0:
        status = "failed"
    elif failed:
        status = "degraded"
    else:
        status = "ok"

    counts = {"rows": sum(len(v) for v in slices.values()), "workers": len(outcomes),
              "workers_failed": len(failed)}
    for outcome, n in total.items():
        counts[outcome] = n
    for p, c in per.items():
        for outcome, n in c.items():
            counts[f"{p}.{outcome}"] = n

    return PhaseResult(
        "apply", status, counts=counts,
        artifacts={"slices": str(slices_dir(ctx.run_id)), "claims": str(claims_dir(ctx.run_id))},
        notes=notes, started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"),
    )
