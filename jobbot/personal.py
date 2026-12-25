"""The applicant's policy layer: which discovered rows may be applied to.

Sits downstream of row production (`jobbot.run_personal`, `jobbot.rows`).
Applies ONE applicant's policy, read from the profile (`jobbot.profile`), on
top of the generic classification:

  * role targeting  — only the role domains the profile targets, per country
  * eligibility     — a posting that requires citizenship, "US person"
                      status or a security clearance the applicant does not
                      have (work_authorization.<country> in answers.yml) is
                      dropped
  * sponsorship     — for a country where the applicant needs visa
                      sponsorship (profile.needs_sponsorship), a posting
                      that refuses sponsorship is dropped, and the
                      community-dataset hint (`jobbot.sponsorship`) plus
                      H-1B filing evidence (`jobbot.h1b`) set how confident
                      the keep is. For a country where no sponsorship is
                      needed, neither applies: the row gets a neutral
                      verdict ("<CC> role: no sponsorship needed").
  * volume          — cap rows per run

Sponsorship policy (countries where sponsorship is needed):

  **Only the posting can eliminate a job.** Postings usually say outright
  whether they sponsor, so read the job and eliminate on what it says, never
  drop a good job on a company label. Company labels are aggregated from a
  few postings -- SpaceX was flagged on 29 of 275, Anduril on 53 of 212 --
  and Boeing has 15 USCIS filings yet was once dropped as "citizenship
  required".

  * posting refuses sponsorship / requires citizenship or clearance -> DROP
  * SPONSOR_CITIZENSHIP -> KEEP, confidence low, reason says READ THE POSTING
  * SPONSOR_UNLIKELY    -> KEEP, confidence low, reason says READ THE POSTING
  * SPONSOR_H1B         -> KEEP, confidence high (explicit positive signal)
  * SPONSOR_UNKNOWN     -> KEEP always (most postings are unlabeled and many
                            do sponsor — dropping unknowns would gut volume).
                            Confidence is high when the company has H-1B
                            filing history, low otherwise.

All access to `jobbot.h1b` is defensive: any failure degrades to "no
evidence", so this module never raises on it.
"""

from __future__ import annotations

import html
import re

from . import personal_config, sponsorship
from .models import SPONSOR_CITIZENSHIP, SPONSOR_H1B, SPONSOR_UNLIKELY, SPONSOR_UNKNOWN

try:  # degrade gracefully if h1b.py is absent or broken
    from . import h1b as _h1b
except Exception:  # pragma: no cover - exercised only when h1b.py is absent/broken
    _h1b = None

DECISION_KEEP = "keep"
DECISION_DROP = "drop"

CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"

_NO_EVIDENCE: dict = {"sponsors": False, "filings": 0, "last_fy": None, "matched_name": None}


def _h1b_evidence(company: str) -> dict:
    """Best-effort H-1B filing evidence for `company`. Never raises."""
    if _h1b is None:
        return dict(_NO_EVIDENCE)
    try:
        evidence = _h1b.lookup_company(company)
    except Exception:
        return dict(_NO_EVIDENCE)
    if not isinstance(evidence, dict):
        return dict(_NO_EVIDENCE)
    return evidence


def _has_h1b_evidence(evidence: dict) -> bool:
    if evidence.get("sponsors"):
        return True
    filings = evidence.get("filings") or 0
    try:
        return int(filings) > 0
    except (TypeError, ValueError):
        return False


def sponsorship_verdict(company: str) -> dict:
    """Combine `sponsorship.lookup_company()` with H-1B filing evidence.

    Returns {"decision": "drop" | "keep", "confidence": "high"|"medium"|"low",
    "reason": str}.
    """
    hint = sponsorship.lookup_company(company)

    # A company label is a warning, not a verdict: it comes from a handful of
    # that employer's postings, and this posting may say the opposite. Keep the
    # job and tell the applying agent to read this posting before the form.
    if hint in (SPONSOR_CITIZENSHIP, SPONSOR_UNLIKELY):
        what = ("US citizenship / clearance" if hint == SPONSOR_CITIZENSHIP
                else "no sponsorship")
        evidence = _h1b_evidence(company)
        filings = f"; {evidence['filings']} H-1B filing(s) on record" if _has_h1b_evidence(evidence) else ""
        return {
            "decision": DECISION_KEEP,
            "confidence": CONFIDENCE_LOW,
            "reason": (f"READ THE POSTING: some {company} postings say {what}{filings}. "
                       "Eliminate only if this one does."),
        }

    if hint == SPONSOR_H1B:
        return {
            "decision": DECISION_KEEP,
            "confidence": CONFIDENCE_HIGH,
            "reason": "company dataset indicates it offers H-1B sponsorship",
        }

    # SPONSOR_UNKNOWN (and any other/unrecognized value): never drop — most
    # postings are unlabeled and many of those companies do sponsor. Confidence
    # depends solely on whether we have independent H-1B filing evidence.
    evidence = _h1b_evidence(company)
    if _has_h1b_evidence(evidence):
        filings = evidence.get("filings")
        last_fy = evidence.get("last_fy")
        detail = f"{filings} H-1B filing(s)" if filings else "H-1B filing history"
        if last_fy:
            detail += f", most recent FY{last_fy}"
        return {
            "decision": DECISION_KEEP,
            "confidence": CONFIDENCE_HIGH,
            "reason": f"sponsorship unlabeled, but {detail} found",
        }

    return {
        "decision": DECISION_KEEP,
        "confidence": CONFIDENCE_LOW,
        "reason": "sponsorship unlabeled and no H-1B filing evidence found",
    }


# ---------------------------------------------------------------- profile

def _country(row: dict) -> str:
    """The row's country; rows from before the country field are US rows."""
    return str(row.get("country") or "US").upper()


def _work_auth(country: str) -> dict:
    """work_authorization.<country> from answers.yml; {} when the profile has
    no block for it (then nothing is assumed: not a citizen, no clearance)."""
    try:
        from . import profile

        return profile.work_auth(country) or {}
    except Exception:
        return {}


def needs_sponsorship(country: str) -> bool:
    """Would an employer in `country` have to sponsor a visa for the
    applicant? Unknown (no work_authorization block) counts as yes, so the
    sponsorship screen still runs."""
    try:
        from . import profile

        return profile.needs_sponsorship(country)
    except Exception:
        return True


def on_student_visa(country: str) -> bool:
    """The applicant's visa status in `country` names an F-1 / J-1 student
    visa, so a posting that excludes F-1/J-1 holders excludes them."""
    status = str(_work_auth(country).get("visa_status") or "")
    return bool(re.search(r"\b[FJ]-?1\b|\bstudent\b", status, re.I))


def no_sponsorship_verdict(country: str) -> dict:
    """The sponsorship fields of a row in a country where no sponsorship is
    needed: neutral, never a drop."""
    return {
        "sponsorship_decision": DECISION_KEEP,
        "sponsorship_confidence": CONFIDENCE_HIGH,
        "sponsorship_reason": f"{country} role: no sponsorship needed",
    }


def _no_company_data_verdict(country: str) -> dict:
    return {
        "decision": DECISION_KEEP,
        "confidence": CONFIDENCE_LOW,
        "reason": (f"{country} role: visa sponsorship needed and no company sponsorship data "
                   f"for {country}. READ THE POSTING."),
    }


def _passes_role_filter(row: dict) -> bool:
    """The row's role domain is targeted: in TARGET_ROLE_DOMAINS (every
    country's, or the env override) and in its own country's list."""
    domain = row.get("role_domain", "")
    targets = personal_config.TARGET_ROLE_DOMAINS
    if targets and domain not in targets:
        return False
    if row.get("country"):
        try:
            domains = personal_config.role_domains(_country(row))
        except Exception:
            domains = []
        if domains and domain not in domains:
            return False
    return True


def _country_wanted(row: dict) -> bool:
    """A row placed in a country the profile does not apply in is dropped
    (region_of does this at discovery; this catches rows from elsewhere)."""
    if not row.get("country"):
        return True
    try:
        return _country(row) in personal_config.countries()
    except Exception:
        return True


def _passes_score_threshold(row: dict) -> bool:
    """Rows carrying an optional 'score' field must clear the configured
    threshold. Rows without a score (no ranking stage has run yet) pass."""
    if "score" not in row:
        return True
    try:
        score = float(row["score"])
    except (TypeError, ValueError):
        return True
    return score >= personal_config.SCORE_THRESHOLD


# ---------------------------------------------------------------- posting text

#: Explicit refusals to sponsor. The posting is the only authority on whether a
#: SPECIFIC role sponsors -- company-level H-1B history says whether the employer
#: has ever sponsored, which is a different question and can flatly contradict
#: the posting. Observed: an employer with a strong filing record whose posting
#: read "This role is not eligible for immigration sponsorship."
#:
#: Written to require the negation and the sponsorship term together, so
#: "we sponsor visas" and "sponsorship available" do not match.
_NO_SPONSORSHIP = re.compile(
    r"(?:"
    r"not?\s+(?:be\s+)?eligible\s+for\s+(?:\w+\s+){0,2}sponsorship"
    r"|(?:will|can|are|is|do(?:es)?)\s+not\s+(?:be\s+able\s+to\s+)?(?:offer|provide|sponsor)"
    r"\s*(?:\w+\s+){0,3}(?:sponsor\w*|visa)"
    r"|(?:un(?:able|willing)|not\s+able)\s+to\s+(?:offer|provide|sponsor)"
    r"\s*(?:\w+\s+){0,3}(?:sponsor\w*|visa)"
    r"|no\s+(?:visa\s+|immigration\s+)?sponsorship\s+(?:is\s+)?(?:available|offered|provided)"
    r"|without\s+(?:the\s+need\s+for\s+)?(?:current\s+or\s+future\s+)?(?:visa\s+|immigration\s+)?sponsorship"
    r"|sponsorship\s+is\s+not\s+(?:available|offered|provided)"
    # "It is not available for any work sponsorship." The alternatives above
    # all require the negation to sit next to offer/provide/sponsor; this
    # phrasing inverts that order and slipped straight through.
    r"|not\s+(?:available|open|offered|provided)\s+(?:for|to)\s+(?:\w+\s+){0,3}sponsor\w*"
    # "This role is not open to candidates requiring sponsorship."
    r"|not\s+open\s+to\s+(?:\w+\s+){0,4}(?:requir\w+|need\w*)\s+(?:\w+\s+){0,2}sponsor\w*"
    r")",
    re.I,
)

#: "This position is not eligible for F1 and J1 students." A visa-class
#: exclusion is a sponsorship refusal for an applicant on a student visa
#: (on_student_visa) even when the word "sponsorship" never appears.
_STUDENT_VISA_EXCLUDED = re.compile(
    r"(?:"
    r"not\s+(?:be\s+)?(?:eligible|available|open)\s+(?:for|to)\s+(?:\w+\s+){0,3}[FJ]-?1\b"
    r"|[FJ]-?1\s+(?:(?:and|or)\s+[FJ]-?1\s+)?(?:visa\s+|student\s+|students\s+)*"
    r"(?:holders?\s+|candidates?\s+|applicants?\s+)?(?:are\s+|is\s+)?not\s+eligible"
    r")",
    re.I,
)

#: Citizenship REQUIREMENTS, by the country whose citizenship they ask for.
#: Written to need requirement wording: "U.S. citizens and visa holders
#: welcome" and "we sponsor" must not match.
_US_CITIZENSHIP_REQUIRED = re.compile(
    r"(?:"
    r"must\s+be\s+an?\s+U\.?S\.?\s+citizen"
    r"|U\.?S\.?\s+citizenship\s+(?:is\s+)?(?:required|mandatory)"
    r"|requires?\s+(?:\w+\s+){0,2}U\.?S\.?\s+citizenship"
    r"|(?:only\s+)?U\.?S\.?\s+citizens\s+only"
    r"|open\s+(?:only\s+)?to\s+U\.?S\.?\s+citizens(?!\s+and)"
    r")",
    re.I,
)
_UK_CITIZENSHIP_REQUIRED = re.compile(
    r"(?:"
    r"must\s+be\s+an?\s+(?:British|U\.?K\.?)\s+(?:citizen|national)"
    r"|(?:British|U\.?K\.?)\s+(?:citizenship|nationality)\s+(?:is\s+)?(?:required|mandatory)"
    r"|open\s+(?:only\s+)?to\s+(?:British|U\.?K\.?)\s+(?:citizens|nationals)(?!\s+and)"
    r"|(?:British|U\.?K\.?)\s+(?:citizens|nationals)\s+only"
    r")",
    re.I,
)
#: "US person" (export control: citizens and permanent residents).
_US_PERSON_REQUIRED = re.compile(
    r"must\s+be\s+an?\s+U\.?S\.?\s+person|U\.?S\.?\s+person\s+status\s+(?:is\s+)?required",
    re.I,
)

_CLEARANCE_KIND = r"(?:(?:security|secret|top\s+secret|TS/SCI|SC|DV)\s+){1,2}clearance"

#: A clearance the applicant must already HOLD.
_CLEARANCE_HELD = re.compile(
    r"(?:"
    r"(?:active|current)\s+(?:\w+\s+){0,2}(?:secret|top\s+secret|TS/SCI|security|SC|DV)\s+clearance\s+(?:is\s+)?required"
    r"|(?:secret|top\s+secret|TS/SCI)\s+clearance\s+(?:is\s+)?required"
    r"|must\s+(?:hold|possess|maintain|have)\s+(?:and\s+maintain\s+)?an?\s+"
    r"(?:active\s+)?(?:U\.?S\.?\s+)?(?:government\s+)?" + _CLEARANCE_KIND +
    r")",
    re.I,
)

#: A clearance the applicant must be ABLE TO OBTAIN, which in practice needs
#: citizenship of the country granting it. Bulleted requirement lists state
#: it as a noun phrase with no "must" ("You Have: Ability to obtain a Secret
#: clearance"): one employer's thirty such rows once each spent a worker
#: attempt parking unopened. "clearance preferred" and "clearance ... is a
#: plus" do not match: they lack "to obtain".
_CLEARANCE_OBTAINABLE = re.compile(
    r"(?:"
    r"must\s+(?:be\s+able\s+to\s+)?obtain\s+(?:and\s+maintain\s+)?an?\s+"
    r"(?:active\s+)?(?:U\.?S\.?\s+)?(?:government\s+)?" + _CLEARANCE_KIND +
    r"|(?:ability|able|eligible|eligibility)\s+to\s+obtain\s+(?:and\s+maintain\s+)?(?:an?\s+)?"
    r"(?:active\s+)?(?:U\.?S\.?\s+)?(?:government\s+)?" + _CLEARANCE_KIND +
    r")",
    re.I,
)

_REQUIREMENT_PATTERNS = (_US_CITIZENSHIP_REQUIRED, _UK_CITIZENSHIP_REQUIRED, _US_PERSON_REQUIRED,
                         _CLEARANCE_HELD, _CLEARANCE_OBTAINABLE)


def _plain(description: str) -> str:
    # Strip tags first: the ATS clients return HTML, and a phrase can straddle
    # markup ("not eligible for <b>immigration sponsorship</b>").
    text = re.sub(r"<[^>]+>", " ", description)
    return re.sub(r"\s+", " ", html.unescape(text))


def posting_requires_citizenship(description: str) -> str | None:
    """The matched phrase if the posting itself requires a citizenship, "US
    person" status or a security clearance; else None. Says nothing about
    whether the applicant meets it: see posting_eligibility_block."""
    if not description:
        return None
    text = _plain(description)
    for pat in _REQUIREMENT_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(0).strip()
    return None


def posting_eligibility_block(description: str, country: str) -> str | None:
    """The requirement in the posting that the applicant cannot meet for a
    role in `country`, judged from answers.yml work_authorization; else None.

      * "must be a U.S. citizen"            -> work_authorization.US.citizen
      * "must be a British citizen"         -> work_authorization.UK.citizen
      * "must be a U.S. person"             -> US citizen or permanent resident
      * "active Secret clearance required"  -> <country>.security_clearance
      * "ability to obtain a clearance"     -> <country>.security_clearance,
                                               or citizen of <country>
    """
    if not description:
        return None
    text = _plain(description)
    us, uk, here = _work_auth("US"), _work_auth("UK"), _work_auth(country)
    checks = (
        (_US_CITIZENSHIP_REQUIRED, bool(us.get("citizen"))),
        (_UK_CITIZENSHIP_REQUIRED, bool(uk.get("citizen"))),
        (_US_PERSON_REQUIRED, bool(us.get("citizen") or us.get("permanent_resident"))),
        (_CLEARANCE_HELD, bool(here.get("security_clearance"))),
        (_CLEARANCE_OBTAINABLE, bool(here.get("security_clearance") or here.get("citizen"))),
    )
    for pat, meets in checks:
        if meets:
            continue
        m = pat.search(text)
        if m:
            return m.group(0).strip()
    return None


def posting_excludes_sponsorship(description: str, student_visa: bool = True) -> str | None:
    """Return the matched phrase if the posting refuses sponsorship, else None.

    With `student_visa`, an exclusion of F-1 / J-1 holders counts as a refusal.
    Deterministic and free, and it runs before any model call -- a candidate
    who needs sponsorship is disqualified by such a posting no matter how good
    the fit, so there is no reason to pay to score it.
    """
    if not description:
        return None
    text = _plain(description)
    m = _NO_SPONSORSHIP.search(text) or (student_visa and _STUDENT_VISA_EXCLUDED.search(text))
    return m.group(0).strip() if m else None


#: Why rows were dropped on the last filter_rows() call, so every run can say
#: how much each rule prunes instead of leaving it to be guessed.
last_drop_counts: dict[str, int] = {}


def filter_rows(rows: list[dict]) -> list[dict]:
    """Apply the applicant's policy to discovered rows.

    Drops rows outside the profile's countries and target role domains, rows
    whose posting states a requirement the applicant cannot meet, and -- in a
    country where the applicant needs sponsorship -- rows whose posting
    refuses it. Optionally enforces a score threshold, and caps the result at
    MAX_APPLICATIONS_PER_RUN. Only the posting's own text can drop a row on
    sponsorship grounds; see sponsorship_verdict. Kept rows are returned as
    new dicts (inputs are not mutated) enriched with sponsorship_decision /
    sponsorship_confidence / sponsorship_reason.
    """
    cap = personal_config.MAX_APPLICATIONS_PER_RUN
    out: list[dict] = []
    drops = last_drop_counts
    drops.clear()
    sponsorship_needed: dict[str, bool] = {}
    student_visa: dict[str, bool] = {}

    def drop(reason: str) -> None:
        drops[reason] = drops.get(reason, 0) + 1

    for row in rows:
        if not _country_wanted(row):
            drop("country not in profile")
            continue
        if not _passes_role_filter(row):
            drop("role domain")
            continue

        country = _country(row)
        if country not in sponsorship_needed:
            sponsorship_needed[country] = needs_sponsorship(country)
            student_visa[country] = on_student_visa(country)
        description = row.get("description", "")

        # Posting-level refusal beats every other sponsorship signal, including
        # a strong company filing history. Checked here, before ranking, so a
        # disqualifying posting never costs a model call. Only where the
        # applicant needs sponsorship: elsewhere "we cannot sponsor visas" does
        # not concern them.
        if sponsorship_needed[country] and posting_excludes_sponsorship(
                description, student_visa=student_visa[country]):
            drop("posting refuses sponsorship")
            continue
        if posting_eligibility_block(description, country):
            drop("posting requires citizenship/clearance")
            continue
        if not _passes_score_threshold(row):
            drop("score threshold")
            continue

        if not sponsorship_needed[country]:
            out.append(dict(row, **no_sponsorship_verdict(country)))
        else:
            # The company datasets (Simplify, ambicuity, USCIS H-1B) are about
            # US sponsorship; they say nothing about another country's visas.
            verdict = (sponsorship_verdict(row.get("company", "")) if country == "US"
                       else _no_company_data_verdict(country))
            if verdict["decision"] == DECISION_DROP:
                drop("company sponsorship label")
                continue
            enriched = dict(row)
            enriched["sponsorship_decision"] = verdict["decision"]
            enriched["sponsorship_confidence"] = verdict["confidence"]
            enriched["sponsorship_reason"] = verdict["reason"]
            out.append(enriched)

        if cap > 0 and len(out) >= cap:
            break

    return out
