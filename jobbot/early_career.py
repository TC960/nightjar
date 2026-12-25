"""Admit unlabeled early-career roles from startup ATS boards.

Full-time roles were thin: the shared classifier (`jobbot.classifier`) drops
any title without an internship or new-grad keyword. Startups rarely write "new grad": Deepgram's
Ashby board had 92 jobs and contributed zero rows, while it lists roles such
as "Research Engineer, Machine Learning Systems", "Backend Engineer-
Inference Services" and "Billing & Analytics Software Engineer".

This module is a second chance that `run_personal` gives to a row the shared
classifier rejected ONLY for lacking a job-type keyword. It never touches the
classifier itself, so other callers of the classifier are unchanged. Rows it admits
are marked `job_type="newgrad"` and `unlabeled_level=True`; the ranker is
told to score one asking for more than 2 years of experience at 20 or below.
"""
from __future__ import annotations

import re

from . import classifier, portals
from .classifier import Classification

#: Only the boards we crawl directly. The index feeds (Simplify, speedyapply,
#: zshah) are already curated to early-career roles and filter themselves.
#:
#: `waas` joined 2026-10-04. Work at a Startup is a direct crawl
#: (jobbot/waas_source.py), not a curated feed, so it belongs here by the same
#: rule as the other three. Without it every WaaS row was rejected at the
#: portal check below before its title was ever looked at: on the run of
#: 2026-10-04 the source contributed 59 rows and exactly one reached the
#: ranker. With it, 18 of 55 are admitted -- founding-engineer and AI-engineer
#: roles at YC companies, the startup end of the market.
PORTALS = ("ashby", "greenhouse", "lever", "waas")

#: The title must name an engineering, data or research job.
_ENG_TITLE = re.compile(
    r"\b(engineer\w*|developer|scientist|research\w*|analyst|swe|sde|"
    r"member of technical staff|technical staff|machine learning|quant\w*)\b",
    re.I,
)

#: Seniority or management in the title rules it out. "Staff" is excluded
#: even where it is a startup's name for a research role ("Research Staff"),
#: because the far more common meaning is the Staff level.
_SENIOR = re.compile(
    r"\b(senior|sr|staff|principal|lead|leader|manager|management|director|head|"
    r"architect|distinguished|vp|vice president|chief|fellow|expert|"
    r"ii|iii|iv|l[4-9]|level\s*[2-9])\b",
    re.I,
)

#: "3+ years", "5 yrs" and the like in the title itself.
_YEARS = re.compile(r"\b\d+\s*\+?\s*(years?|yrs?)\b", re.I)


def admit(job: dict) -> Classification | None:
    """A Classification for an unlabeled early-career role, else None.

    Call only after `classifier.classify` returned None. Returns None unless
    every condition holds: a direct ATS board, a title the shared classifier
    would not hard-drop, no job-type keyword (the only reason it was
    rejected), an engineering/data/research title with no seniority marker,
    and a role domain inside the candidate's targets.
    """
    from . import personal_config

    title = (job.get("title") or "").strip()
    if not title:
        return None
    portal = portals.portal_of(job.get("apply_url", ""))
    # Direct Workday crawl rows (source "workday", jobbot/workday_source.py)
    # count as a direct board: that crawl only fetches an unlabeled title when
    # it names the entry level ("Engineer I", "Associate", "New College Grad").
    # Community-list Workday rows still do not qualify.
    if portal not in PORTALS and not (portal == "workday" and job.get("source") == "workday"):
        return None
    if classifier.should_drop_title(title):
        return None
    if classifier.detect_job_type(title, job.get("description", ""), job.get("commitment", "")):
        return None  # labelled after all; the classifier rejected it for another reason
    if not _ENG_TITLE.search(title) or _SENIOR.search(title) or _YEARS.search(title):
        return None
    domains = classifier.real_role_domains_in(title)
    if not domains or domains[0] not in personal_config.TARGET_ROLE_DOMAINS:
        return None
    return Classification(job_type="newgrad", role_domain=domains[0], needs_review=False)
