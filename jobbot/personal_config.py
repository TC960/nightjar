"""Tuning surface for the pipeline: targets, limits, sources and output.

Targets and limits come from the applicant's profile (``profile/search.yml``,
read through ``jobbot.profile`` at the moment they are used); an environment
variable still overrides each one:

  ========================  ==================================  =================================
  attribute                 search.yml                          env override
  ========================  ==================================  =================================
  TARGET_ROLE_DOMAINS       every country's ``role_domains``    PERSONAL_TARGET_ROLE_DOMAINS
  UK_ROLE_DOMAINS           ``countries.UK.role_domains``       PERSONAL_UK_ROLE_DOMAINS
  APPLY_PROFILES            ``apply_profiles``                  PERSONAL_APPLY_PROFILES
  MAX_APPLICATIONS_PER_RUN  ``limits.max_applications_per_run`` PERSONAL_MAX_APPLICATIONS_PER_RUN
  MAX_POSTING_AGE_DAYS      ``limits.max_posting_age_days``     PERSONAL_MAX_POSTING_AGE_DAYS
  MAX_APPS_PER_COMPANY      ``limits.max_apps_per_company``     PERSONAL_MAX_APPS_PER_COMPANY
  COMPANY_CAP_DAYS          ``limits.company_cap_days``         PERSONAL_COMPANY_CAP_DAYS
  SCORE_THRESHOLD           ``limits.score_threshold``          PERSONAL_SCORE_THRESHOLD
  ========================  ==================================  =================================

They are module attributes computed on access (``__getattr__`` below), so a
test that switches profiles, or patches one of them, sees the change. Code may
also call the functions (``role_domains(cc)``, ``job_types(cc)``, ...).

Everything else here is a pipeline switch (which sources to crawl, budgets,
ordering bonuses), env-overridable with defaults, and says nothing about the
applicant.
"""

from __future__ import annotations

import os


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int_env(name: str, default: int) -> int:
    try:
        return int(_env(name) or default)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return float(_env(name) or default)
    except ValueError:
        return default


def _bool_env(name: str, default: bool = False) -> bool:
    raw = _env(name).lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


def _csv_env(name: str, default: str) -> list[str]:
    raw = _env(name) or default
    return [s.strip() for s in raw.split(",") if s.strip()]


# ---------------------------------------------------------------------------
# Targets and limits: from the profile, env overrides. Read at call time.
# ---------------------------------------------------------------------------

def _csv_override(name: str) -> list[str] | None:
    raw = _env(name)
    if not raw:
        return None
    return [s.strip() for s in raw.split(",") if s.strip()]


def countries() -> dict[str, dict]:
    """{country: {"job_types": [...], "role_domains": [...]}} from the profile."""
    from . import profile

    return profile.countries()


def role_domains(country: str) -> list[str]:
    """Role domains kept in `country` (empty when the profile does not apply
    there). PERSONAL_UK_ROLE_DOMAINS overrides the UK list."""
    cc = (country or "").upper()
    if cc == "UK":
        override = _csv_override("PERSONAL_UK_ROLE_DOMAINS")
        if override is not None:
            return override
    spec = countries().get(cc)
    return list(spec["role_domains"]) if spec else []


def job_types(country: str) -> list[str]:
    """Job types ("newgrad", "internship") kept in `country`; empty when the
    profile does not apply there."""
    spec = countries().get((country or "").upper())
    return list(spec["job_types"]) if spec else []


def target_role_domains() -> list[str]:
    """Every role domain the profile targets in any country, in order."""
    override = _csv_override("PERSONAL_TARGET_ROLE_DOMAINS")
    if override is not None:
        return override
    out: list[str] = []
    for spec in countries().values():
        for d in spec["role_domains"]:
            if d not in out:
                out.append(d)
    return out


def apply_profiles() -> tuple[str, ...]:
    """Application profiles the apply phase takes (search.yml apply_profiles).
    Rows of any other profile are still ranked and queued, never applied to."""
    override = _csv_override("PERSONAL_APPLY_PROFILES")
    if override is not None:
        return tuple(override)
    from . import profile

    return tuple(profile.apply_profiles())


def _limit(env_name: str, key: str, default):
    """The env override if it parses, else search.yml limits.<key>, else
    `default` (also when there is no profile yet)."""
    raw = _env(env_name)
    if raw:
        try:
            return type(default)(raw)
        except ValueError:
            pass
    try:
        from . import profile

        return profile.limit(key, default)
    except Exception:
        return default


def max_applications_per_run() -> int:
    """Hard cap on rows queued per run (keeps the output list reviewable)."""
    return _limit("PERSONAL_MAX_APPLICATIONS_PER_RUN", "max_applications_per_run", 25)


def max_posting_age_days() -> int:
    """The apply phase skips postings older than this and orders the rest by
    freshness bucket (0-3, 4-7, 8-14 days, then unknown) before score: early
    applicants get read."""
    return _limit("PERSONAL_MAX_POSTING_AGE_DAYS", "max_posting_age_days", 14)


def max_apps_per_company() -> int:
    """At most this many applications per company in any rolling
    COMPANY_CAP_DAYS, counting sent.jsonl plus tonight's slices: recruiters
    see a candidate's applications side by side."""
    return _limit("PERSONAL_MAX_APPS_PER_COMPANY", "max_apps_per_company", 2)


def company_cap_days() -> int:
    return _limit("PERSONAL_COMPANY_CAP_DAYS", "company_cap_days", 30)


def score_threshold() -> float:
    """Minimum ranker score (0-100) a row must clear to be queued."""
    return _limit("PERSONAL_SCORE_THRESHOLD", "score_threshold", 50.0)


_FROM_PROFILE = {
    "TARGET_ROLE_DOMAINS": target_role_domains,
    "UK_ROLE_DOMAINS": lambda: role_domains("UK"),
    "APPLY_PROFILES": apply_profiles,
    "MAX_APPLICATIONS_PER_RUN": max_applications_per_run,
    "MAX_POSTING_AGE_DAYS": max_posting_age_days,
    "MAX_APPS_PER_COMPANY": max_apps_per_company,
    "COMPANY_CAP_DAYS": company_cap_days,
    "SCORE_THRESHOLD": score_threshold,
}


def __getattr__(name: str):
    """Profile-driven attributes, computed on every access (see the table at
    the top). A test that patches one sets a real attribute, which wins
    until the patch is undone."""
    fn = _FROM_PROFILE.get(name)
    if fn is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return fn()


# ---------------------------------------------------------------------------
# Notifications
# ---------------------------------------------------------------------------

# Telegram digest threshold. 0: one message per confirmed submission, every
# run. N > 0 holds confirmations silently and sends ONE summary once N or more
# are pending. Nothing is lost while it holds -- rows stay pending in
# sent.jsonl exactly as they do when Telegram is unconfigured, so lowering the
# threshold or setting it back to 0 releases the backlog on the next run.
TELEGRAM_DIGEST_AT = _int_env("TELEGRAM_DIGEST_AT", 0)

# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

# JSONL output path (one record per line) — see jobbot/run_personal.py.
OUTPUT_PATH = _env("PERSONAL_OUTPUT_PATH", "data/personal_applications.jsonl")

# ---------------------------------------------------------------------------
# Discovery and apply ordering
# ---------------------------------------------------------------------------

# Admit early-career roles whose titles carry no new-grad/intern keyword, from
# the Ashby/Greenhouse/Lever boards crawled directly (jobbot/early_career.py).
# Startups rarely say "new grad" in a title.
PERSONAL_ADMIT_UNLABELED = _bool_env("PERSONAL_ADMIT_UNLABELED", True)

# Ordering bonus the apply phase gives full-time new-grad rows over internships
# at similar scores (jobbot/orchestrator/phases/apply.py).
FULLTIME_BONUS = _float_env("PERSONAL_FULLTIME_BONUS", 8.0)

# Freshness bonus in the apply ordering: early applicants get read.
# Posted <= 7 days: +FRESH_WEEK_BONUS; <= 14 days: +FRESH_FORTNIGHT_BONUS.
FRESH_WEEK_BONUS = _float_env("PERSONAL_FRESH_WEEK_BONUS", 10.0)
FRESH_FORTNIGHT_BONUS = _float_env("PERSONAL_FRESH_FORTNIGHT_BONUS", 4.0)

# Added in apply._priority for a company in jobbot/top_tech.py. Large enough
# to put a big-name role ahead of a smaller company's role of similar fit, not
# a weak fit ahead of a strong one. 0 turns it off.
TOP_TECH_BONUS = _float_env("PERSONAL_TOP_TECH_BONUS", 15.0)

# Pull additionally from the Simplify Jobs index (data/simplify_listings.json,
# already downloaded by jobbot/sponsorship.py). It surfaces employers whose
# board slug ats_client does not know. Restricted to the portals in
# jobbot/portals.py APPLYABLE (Greenhouse/Ashby/Lever/Workday) because an
# applying agent needs a playbook for the portal.
PERSONAL_USE_SIMPLIFY = _bool_env("PERSONAL_USE_SIMPLIFY", True)

# More discovery sources. Each is fail-soft (an error means zero rows, never a
# failed run) and restricted to applyable portals.
#   extra       data/extra_jobs.jsonl, written by an agent (e.g. Indeed via MCP)
#   speedyapply speedyapply/{year}-{SWE,AI}-College-Jobs markdown tables
#   zshah       zshah101's summer internship JSON feed
#   waas        Work at a Startup's public slice (YC), server-rendered JSON;
#               no account needed to read, one needed to apply
#               (docs/playbooks/workatastartup.md)
PERSONAL_USE_EXTRA = _bool_env("PERSONAL_USE_EXTRA", True)
PERSONAL_USE_SPEEDYAPPLY = _bool_env("PERSONAL_USE_SPEEDYAPPLY", True)
PERSONAL_USE_ZSHAH = _bool_env("PERSONAL_USE_ZSHAH", True)
PERSONAL_USE_WAAS = _bool_env("PERSONAL_USE_WAAS", True)

# Just-funded startups (jobbot/funding_source.py, optional): find
# startups that just raised money and may be hiring. Reads
# $FUNDING_RADAR_DIR/data/filings.jsonl (an optional SEC Form D export; off
# when the variable is unset), keeps operating companies filed in the last FUNDING_DAYS
# days whose Greenhouse/Ashby/Lever board radar found at
# FUNDING_MIN_BOARD_CONFIDENCE or better, and crawls those boards. No data
# directory means no rows.
PERSONAL_USE_FUNDING = _bool_env("PERSONAL_USE_FUNDING", True)
FUNDING_DAYS = _int_env("FUNDING_DAYS", 30)
#: low / medium / high, from radar's board check. "low" is a slug guessed from
#: the name with nothing tying it to the filer -- often a different company.
FUNDING_MIN_BOARD_CONFIDENCE = _env("FUNDING_MIN_BOARD_CONFIDENCE", "medium") or "medium"
#: Added in apply._priority for a row from a company that filed a Form D in
#: the last FUNDING_DAYS days (row carries `funding_filed`). Small on purpose:
#: it reorders rows of similar fit so a just-funded company is applied to
#: early, and cannot lift a weak fit over a strong one.
FUNDING_BONUS = _float_env("PERSONAL_FUNDING_BONUS", 5.0)

# Direct Workday discovery (jobbot/workday_source.py, docs/workday-discovery.md).
# Crawls every tenant in jobbot/workday_tenants.json through Workday's public
# CXS JSON endpoints and returns rows WITH the full posting, so a Workday job
# is never ranked on its title alone.
PERSONAL_USE_WORKDAY = _bool_env("PERSONAL_USE_WORKDAY", True)
#: Wall-clock budget for the whole crawl. Tenants not started when it runs out
#: are skipped (and come first next night: the order rotates daily).
WORKDAY_TIME_BUDGET_SEC = _int_env("WORKDAY_TIME_BUDGET_SEC", 1500)
#: Tenants crawled at once. Each tenant is its own host; per host at most
#: WORKDAY_PER_HOST requests are in flight.
WORKDAY_WORKERS = _int_env("WORKDAY_WORKERS", 16)
WORKDAY_PER_HOST = _int_env("WORKDAY_PER_HOST", 2)
#: Search pages (20 postings each) per search term per tenant. Results are
#: relevance-ranked; paging also stops at the first page with nothing new.
WORKDAY_MAX_PAGES = _int_env("WORKDAY_MAX_PAGES", 3)
#: A site with at most this many postings is listed in full instead of
#: searched term by term (5 pages beat 11+ searches, and miss nothing).
WORKDAY_LIST_ALL_MAX = _int_env("WORKDAY_LIST_ALL_MAX", 100)
#: Full-posting fetches per tenant per night (cached ones are free).
WORKDAY_MAX_DETAILS_PER_TENANT = _int_env("WORKDAY_MAX_DETAILS_PER_TENANT", 40)
#: Keep postings whose Workday start date is within this many days. 0 = all.
#: Wider than ATS_POSTED_WITHIN_DAYS (30): large employers keep new-grad and
#: intern requisitions open for months.
WORKDAY_POSTED_WITHIN_DAYS = _int_env("WORKDAY_POSTED_WITHIN_DAYS", 60)
#: A cached posting is re-fetched after this many days.
WORKDAY_CACHE_DAYS = _int_env("WORKDAY_CACHE_DAYS", 7)
WORKDAY_SEARCH_TERMS = _csv_env(
    "WORKDAY_SEARCH_TERMS",
    "new grad,university,graduate,intern,internship,entry level,early career,associate,"
    "software engineer,data scientist,machine learning",
)

# ---------------------------------------------------------------------------
# LLM ranking (jobbot/ranker.py)
# ---------------------------------------------------------------------------

# When True (default), jobbot.ranker.score_jobs() LLM-scores kept rows
# against the candidate profile and ranks them before SCORE_THRESHOLD /
# MAX_APPLICATIONS_PER_RUN are applied in jobbot/run_personal.py. Set False
# to skip ranking entirely (rows pass through unscored, in filter_rows
# order) — e.g. to save API cost during local testing, or if no
# ANTHROPIC_API_KEY is configured.
PERSONAL_RANKING_ENABLED = _bool_env("PERSONAL_RANKING_ENABLED", True)

# ---------------------------------------------------------------------------
# Resume tailoring (jobbot/tailor.py)
# ---------------------------------------------------------------------------

# When True (default), jobbot.tailor.tailor_batch() picks the best-fitting
# resume variant for each top-ranked row before the run writes its JSONL
# output. Set False to skip tailoring entirely — e.g. to save API cost during
# local testing, or if no ANTHROPIC_API_KEY is configured. Tailoring degrades
# gracefully on its own (missing key, missing latexmk, batch failure), so this
# flag is a manual override, not a requirement for safety.
PERSONAL_TAILORING_ENABLED = _bool_env("PERSONAL_TAILORING_ENABLED", True)

# Tailoring is the most expensive stage in the pipeline (an LLM classification
# call per job, plus at least one latexmk compile), so it only runs on the
# best N of the rows that already passed ranking + the score threshold +
# MAX_APPLICATIONS_PER_RUN — not on every candidate row discovered that run.
PERSONAL_TAILOR_TOP_N = _int_env("PERSONAL_TAILOR_TOP_N", 10)


# ATS keyword tailoring (jobbot/ats_keywords.py, docs/ats-keywords.md).
# Before apply, rewrite ONLY the Skills section of each reachable row's base
# resume so the posting's skills (from the reviewed pool, never outside it)
# come first, then compile, check one page, and record a manifest. Off: every
# row keeps its base resume exactly as before.
ATS_KEYWORDS_ENABLED = _bool_env("ATS_KEYWORDS_ENABLED", True)
# Core/optional swap: keep a fixed set of base skills and optimise the rest.
# Skills named in skills_core.yml are never removed; any other Skills item the
# posting does not mention may be swapped out, least relevant first, for a
# pool skill the posting asks for. Every build must pass the hard format gates
# (one page, no new wraps, same positions/fonts/margins --
# jobbot/resume_gates.py) or the base resume goes. ATS_KEYWORDS_SWAP=0:
# additions only where they fit, no drops.
ATS_KEYWORDS_SWAP = _bool_env("ATS_KEYWORDS_SWAP", True)
