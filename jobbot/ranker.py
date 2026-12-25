"""LLM-based candidate-to-job scoring for the pipeline.

Sits downstream of `jobbot.personal.filter_rows()`. Where the policy filter
answers "should this job even be considered" (role targeting + eligibility),
this module answers "how good a fit is this job for THIS candidate" --
replacing keyword-only filtering with a genuine LLM judgment so the pipeline
can output a ranked shortlist instead of an unordered pass/fail list.

Who the candidate is comes from the profile (`jobbot.profile`), never from
this file: the brief is profile/candidate_profile.md
(`profile.candidate_profile_text()`), and the graduation dates, start dates,
countries and work authorization in the rules below are filled in from
search.yml and answers.yml (`candidate_rules()`). Preferences (company size,
kinds of work) belong in candidate_profile.md.

Model: `claude-haiku-5-5` via the official `anthropic` SDK (never raw HTTP).

Cost control (the whole point of this module):
  * Message Batches API (`client.messages.batches.*`) — 50% cheaper than
    synchronous calls. This runs unattended on a nightly schedule, so the
    extra latency of batch processing is irrelevant.
  * Prompt caching on the candidate profile — it is byte-identical across
    every request in a run, so it is placed in the `system` block with an
    ephemeral `cache_control` breakpoint (1-hour TTL, see CACHE_CONTROL) and
    reused (~90% cheaper) across all rows.
  * A result memo (RESULT_CACHE_PATH): a request byte-identical to one already
    answered -- same model, prompt, profile and posting -- reuses that answer
    instead of being sent again. Most of a night's rows are the same postings
    as the night before.
  * Effort `medium` (`output_config.effort`, see _EFFORT) — enough to think
    before scoring; the answer is still a score and one sentence. Haiku 5.5 thinks adaptively by default and its thinking shares
    `max_tokens`, so the cap leaves room for a short thinking block.
  * Structured output (`output_config.format` / `json_schema`) so the score
    comes back as valid, directly-parseable JSON: score, reason, confidence.
  * No sampling parameters: Haiku 5.5 rejects temperature/top_p/top_k with a
    400. Run-to-run stability now comes from the fixed prompt, the schema and
    the result memo (an unchanged posting is not re-asked at all).

Before scoring, `fill_descriptions` fetches the public posting for rows that
arrived without a description (Simplify / SpeedyApply / zshah). After it,
jobbot/drop_review.py gives the rows scored under the threshold a second look.

Graceful degradation is mandatory: this module must NEVER raise to its
caller. `ANTHROPIC_API_KEY` is not set in every environment this pipeline
runs in (e.g. local dev, CI). If the key is missing, the SDK errors, the
batch fails, or anything else goes wrong, we log to stderr and return the
input rows unchanged and unranked (no 'score' key added) so the rest of the
pipeline still produces output — a nightly run must never crash because
ranking was unavailable.
"""

from __future__ import annotations

import json
import os
import html
import re
import sys
import time
from pathlib import Path

from . import personal_config

#: How much of the description head to keep. The head carries the role summary
#: and responsibilities. It does NOT reliably carry the requirements — those sit
#: in a "Who you are" section near the end, which is exactly what a head
#: truncation drops. `_eligibility_sentences` recovers those separately; do not
#: assume this budget alone is sufficient.
_MAX_DESCRIPTION_CHARS = 2500
_MODEL = "claude-haiku-5-5"
#: Haiku 5.5 thinks adaptively and thinking tokens count toward max_tokens.
#: The JSON answer is ~100 tokens; the rest is headroom so a thinking block
#: cannot truncate it (a cap, not a charge -- only generated tokens bill).
_MAX_TOKENS = 2500
#: "medium", not "low" (smoke test 2026-11-17, a new-grad SWE posting): at low
#: effort Haiku 5.5 skipped thinking, wrote score 0 first and then reasoned its
#: way to "this is eligible" inside `reason`; at medium it thought first and
#: scored 75 with a coherent reason (Haiku 4.5 had 85). ~500 output tokens a
#: row, about $0.25 per 2,000 rows at batch prices.
_EFFORT = "medium"
_POLL_INTERVAL_SEC = 10
_MAX_POLL_SEC = 30 * 60  # batches should finish in minutes; bail out well before the 24h SLA
#: After cancelling an overrun batch, how long to wait for it to end.
_CANCEL_WAIT_SEC = 5 * 60
#: Concurrency for the direct-call fallback when a batch overruns.
_SYNC_WORKERS = 8

_SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer"},
        "reason": {"type": "string"},
        # How much the score rests on the posting's own words. "low" whenever
        # there was no description, so a title-only guess is never mistaken
        # for a judgment of the posting.
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
    },
    "required": ["score", "reason", "confidence"],
    "additionalProperties": False,
}

#: 2026-09-27: one posting scored 45 on one pass and 0 on the next, so
#: requests were sent at temperature 0. Haiku 5.5 (2026-11-17) returns a 400
#: for temperature/top_p/top_k, so none are sent; `_direct_params` strips them
#: defensively. An unchanged posting is not re-scored at all (the result memo).
_SAMPLING_PARAMS = ("temperature", "top_p", "top_k")


# ---------------------------------------------------------------------------
# The candidate, from the profile
# ---------------------------------------------------------------------------

COUNTRY_NAMES = {"US": "United States", "UK": "United Kingdom"}
#: "the right to work in the UK", "a required US citizenship".
_COUNTRY_THE = {"US": "the US", "UK": "the UK"}
_JOB_TYPE_TEXT = {"newgrad": "new-grad / entry-level full-time roles", "internship": "internships"}
_DOMAIN_TEXT = {
    "SWE": "software engineering",
    "AI": "machine learning / AI",
    "DSAE": "data science, analytics and data engineering",
    "Quant": "quantitative research and trading",
    "Hardware": "hardware / embedded engineering",
    "Cybersecurity": "security engineering",
    "PM": "product management",
}
#: The same domains as a job title would name them.
_DOMAIN_TITLE = {"SWE": "software", "AI": "ML / AI", "DSAE": "data science / data engineering",
                 "Quant": "quant", "Hardware": "hardware", "Cybersecurity": "security",
                 "PM": "product"}


def _or_list(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " or " + items[-1]
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
#: The season names a graduation month is called by in postings ("Spring
#: 2028 graduates"). May and June count as both Spring and Summer.
_SEASONS_OF_MONTH = {1: ("Winter",), 2: ("Winter",), 3: ("Winter", "Spring"), 4: ("Spring",),
                     5: ("Spring", "Summer"), 6: ("Spring", "Summer"), 7: ("Summer",),
                     8: ("Summer",), 9: ("Fall",), 10: ("Fall",), 11: ("Fall",),
                     12: ("Fall", "Winter")}


def _month_year(text: str) -> tuple[str, int, int] | None:
    """("May", 5, 2027) from "May 2027"; None when it is not a month and year."""
    m = re.search(r"\b([A-Za-z]+)\.?\s+(\d{4})\b", str(text or ""))
    if not m:
        return None
    name = m.group(1).lower()
    for i, month in enumerate(_MONTHS, 1):
        if len(name) >= 3 and month.startswith(name):
            return month.capitalize(), i, int(m.group(2))
    return None


def _season_year(text: str) -> tuple[str, int] | None:
    """("Summer", 2027) from "Summer 2027"; None otherwise."""
    m = re.search(r"\b(spring|summer|fall|autumn|winter)\s+(\d{4})\b", str(text or ""), re.I)
    return (m.group(1).capitalize(), int(m.group(2))) if m else None


def _profiles() -> dict[str, dict]:
    try:
        from . import profile

        return profile.application_profiles()
    except Exception:
        return {}


def _countries() -> dict[str, dict]:
    try:
        from . import profile

        return profile.countries()
    except Exception:
        return {}


def _work_auth(country: str) -> dict | None:
    try:
        from . import profile

        return profile.work_auth(country)
    except Exception:
        return None


def _needs_sponsorship(country: str) -> bool | None:
    try:
        from . import profile

        return profile.needs_sponsorship(country)
    except Exception:
        return None


def _education() -> dict:
    try:
        from . import profile

        return profile.education()
    except Exception:
        return {}


def _preferences() -> dict:
    try:
        from . import profile

        return profile.preferences()
    except Exception:
        return {}


def _graduation_seasons(grad: str) -> str:
    """'A May 2027 graduation IS a "Spring ..." and a "Summer ..." graduation.'"""
    my = _month_year(grad)
    if not my:
        return ""
    _, month, year = my
    names = " and a ".join(f'"{s} {year}"' for s in _SEASONS_OF_MONTH[month])
    return f"A {grad} graduation IS a {names} graduation. "


def _profile_lines(profs: dict[str, dict]) -> list[str]:
    lines = []
    intern = profs.get("internship")
    if intern:
        grad = intern.get("expected_graduation") or "(see the candidate profile)"
        back = ("a continuing student who returns to school after the internship"
                if intern.get("returning_to_school", True) else "a student")
        start = intern.get("start_date")
        lines.append(
            "  - INTERNSHIP or CO-OP (any posting whose job type is internship, or whose "
            f"title says intern, internship or co-op): {back}, graduating in {grad.upper()}"
            + (f", available for {start}" if start else "") + ".\n")
    full = profs.get("full_time")
    if full:
        grad = full.get("expected_graduation") or "(see the candidate profile)"
        start = full.get("start_date")
        lines.append(
            f"  - FULL-TIME / NEW-GRAD (everything else): graduating in {grad.upper()}"
            + (f", available to start from {start}" if start else "")
            + ("" if full.get("returning_to_school") else ", with no further education planned")
            + ".\n")
    return lines


def _targeting_lines(countries: dict[str, dict]) -> list[str]:
    lines = []
    for cc, spec in countries.items():
        types = " and ".join(_JOB_TYPE_TEXT.get(t, t) for t in spec.get("job_types", [])) or "roles"
        domains = spec.get("role_domains") or []
        what = ", ".join(_DOMAIN_TEXT.get(d, d) for d in domains)
        lines.append(f"  - {COUNTRY_NAMES.get(cc, cc)}: {types}" + (f" in {what}" if what else "") + ".\n")
    return lines


def _work_auth_lines(countries: dict[str, dict]) -> list[str]:
    lines = []
    for cc in countries:
        wa, needs = _work_auth(cc), _needs_sponsorship(cc)
        if wa is None or needs is None:
            continue
        name, the = COUNTRY_NAMES.get(cc, cc), _COUNTRY_THE.get(cc, cc)
        status = str(wa.get("visa_status") or "").strip()
        status = f" ({status})" if status else ""
        if needs:
            text = (f"  - {name}: needs visa sponsorship{status}. A posting that refuses "
                    "sponsorship makes the candidate ineligible there.")
        else:
            text = (f"  - {name}: has the right to work, no visa or sponsorship needed{status}. "
                    f"\"Must have the right to work in {the}\" or \"we cannot sponsor visas\" "
                    "does not make the candidate ineligible there.")
        if not wa.get("citizen"):
            text += f" Not a {cc} citizen: a required {cc} citizenship makes them ineligible."
        if not wa.get("security_clearance"):
            text += " Holds no security clearance."
        lines.append(text + "\n")
    return lines


def _internship_term_rule(intern: dict | None) -> str:
    start = (intern or {}).get("start_date") or ""
    sy = _season_year(start)
    if sy and sy[0] == "Summer":
        y = sy[1]
        return (f"a stated Summer {y} term is eligible, including one that starts in May or June "
                f"{y} or runs May-August. A stated Winter or Spring {y} term, or stated dates that "
                f"START between January and April {y} -- even when they run into the summer, as "
                f"in \"January - June {y}\" -- are INELIGIBLE because the candidate is in class. "
                f"A stated term in {y - 1} (\"Summer {y - 1}\", \"Fall {y - 1}\") is INELIGIBLE.")
    if start:
        return (f"a stated term that matches the candidate's internship availability ({start}) is "
                "eligible. A stated term or dates that start before then are INELIGIBLE because "
                "the candidate is in class, and a stated term that has already passed is "
                "INELIGIBLE.")
    return ("a stated term the candidate profile says they cannot take, or one that has already "
            "passed, is INELIGIBLE.")


def _graduation_window_rule(profs: dict[str, dict]) -> str:
    out = ("  4. Graduation windows compare by date, and a season names its months: "
           "\"Spring\" graduations include May and June, \"Fall\" ones December. ")
    intern = (profs.get("internship") or {}).get("expected_graduation") or ""
    full = (profs.get("full_time") or {}).get("expected_graduation") or ""
    for grad in dict.fromkeys(g for g in (full, intern) if g):
        out += _graduation_seasons(grad)
    my = _month_year(intern)
    if my:
        y = my[2]
        out += (f"An internship window that includes {intern} (\"graduating December {y - 1} or "
                f"{intern}\", \"between December {y - 1} and {intern}\") is eligible; one that "
                f"excludes it is INELIGIBLE. Open-ended windows compare by date: {intern} is "
                f"AFTER December {y - 1}, so \"graduating December {y - 1} or later\" INCLUDES "
                f"the candidate, and \"graduating by December {y - 1}\" excludes them. ")
    elif intern:
        out += (f"An internship window that includes {intern} is eligible; one that excludes it "
                "is INELIGIBLE. ")
    my = _month_year(full)
    if my:
        _, month, y = my
        last = _SEASONS_OF_MONTH[month][-1]
        out += (f"A full-time window that includes {full} (\"Class of {y}\", \"graduating by "
                f"{last} {y}\", \"between December {y - 1} and {full}\") is eligible; one that "
                f"excludes it (\"December {y - 1} graduates\", \"graduated by December {y - 1}\") "
                "is INELIGIBLE.")
    elif full:
        out += f"A full-time window that includes {full} is eligible; one that excludes it is INELIGIBLE."
    return out.rstrip() + "\n"


def _degree_note() -> str:
    edu = _education()
    degree = str(edu.get("degree") or "").strip()
    if not degree:
        return "A required degree level the candidate will not hold does."
    major = str(edu.get("major") or "").strip()
    held = degree + (f" in {major}" if major else "")
    if re.search(r"bachelor|\bB\.?S\b|\bB\.?A\b|undergrad", degree, re.I):
        return (f"A required graduate degree or current enrollment in a Master's/PhD program does "
                f"(the candidate is an undergraduate: {held}).")
    return f"A required degree level the candidate will not hold does (the candidate's degree: {held})."


def candidate_rules() -> str:
    """The candidate's application profiles, targets, work authorization and
    the timing rules, built from the profile at call time. Shared verbatim
    with the dropped-job reviewer (jobbot/drop_review.py) so the two can never
    disagree about who the candidate is.

    The timing rules were rewritten 2026-09-27 after a re-score of 60 dropped
    jobs showed the old wording producing: a posting DATE compared against
    the graduation date ("dated August, after the candidate's graduation,
    making it impossible"); a past cycle guessed from a posting date ("likely
    last summer's cycle"); "cannot verify" as a reason to score 0; and a
    graduation month that was not the candidate's.
    """
    profs = _profiles()
    countries = _countries()
    domains = []
    for spec in countries.values():
        for d in spec.get("role_domains") or []:
            if d not in domains:
                domains.append(d)
    domain_text = _or_list([_DOMAIN_TITLE.get(d, d) for d in domains]) or "target-domain"
    relocate = (" The candidate will relocate within these countries."
                if _preferences().get("willing_to_relocate") else "")

    lines = _profile_lines(profs)
    text = ""
    if lines:
        text += (
            f"CANDIDATE PROFILES. The candidate presents {'exactly two profiles' if len(lines) == 2 else 'one profile'}, "
            "chosen by the kind of role. Judge every posting against the one that applies:\n"
            + "".join(lines) +
            "Never apply the full-time graduation date to an internship or co-op, or the "
            "internship one to a full-time role. Never describe the candidate as graduating in "
            "any other month or year. These profiles override anything the candidate profile "
            "below says about graduation or start dates.\n")
    targets = _targeting_lines(countries)
    if targets:
        text += ("\nTARGETS, by country:\n" + "".join(targets)
                 + (relocate.strip() + "\n" if relocate else ""))
    auth = _work_auth_lines(countries)
    if auth:
        text += "\nWORK AUTHORIZATION, by the country of the role:\n" + "".join(auth)
    intern = profs.get("internship")
    text += (
        "\nTIMING RULES. These decide eligibility and override everything else.\n"
        "  1. When a job was LISTED is not its start date, term, class year or "
        "deadline. You are deliberately not shown the listing date. Never infer a "
        "term, a cycle (\"last summer's\"), or \"already started / already past\" from "
        "when a job was posted, and never compare a listing date with a graduation "
        "date.\n"
        "  2. Only an EXPLICITLY STATED term, start date, graduation window or class "
        "year, in the title or the description, can make the candidate ineligible. When "
        "one does, quote its exact words in the reason.\n"
        "  3. Internships and co-ops: " + _internship_term_rule(intern) + " The word "
        "\"co-op\" by itself states no term: only when no dates appear anywhere in the "
        "posting is a co-op eligible by default.\n"
        + _graduation_window_rule(profs) +
        "  5. If nothing is stated, the candidate is eligible. Do not guess a term. A "
        "full-time role that states no start date is eligible.\n"
        "  6. Only REQUIRED qualifications count. \"Preferred\", \"ideally\", \"nice to "
        "have\" and \"strong candidates often\" never make the candidate ineligible. "
        + _degree_note() + "\n\n"
        "MISSING INFORMATION IS NOT A DISQUALIFIER. \"Cannot verify\" is never a "
        "reason for a low score. If the job details say no description is available, "
        "score on the title, company and level alone with a neutral prior: a clearly "
        f"relevant new-grad, entry-level or intern {domain_text} title lands 55-65; a "
        "relevant title whose level is not stated lands 45-60; a clearly senior title, "
        "or a clearly unrelated domain (sales, mechanical, clinical, legal, ...), stays "
        "low. A term stated in the title still applies (rule 3).\n\n"
    )
    return text


def system_preamble() -> str:
    """The ranker's system prompt, before the candidate profile."""
    profs = _profiles()
    intern_start = (profs.get("internship") or {}).get("start_date")
    full_start = (profs.get("full_time") or {}).get("start_date")
    high = []
    if intern_start:
        high.append(f"an internship in the candidate's available term ({intern_start})")
    if full_start:
        high.append(f"a new-grad role hiring for a start the candidate can make (from {full_start})")
    high_text = " or ".join(high) or "a role in the candidate's targets that they are eligible for"
    return (
        "You are a hiring-fit scorer for a single job-seeking candidate. You are given "
        "the candidate's profile (below, as trusted context) and, per request, one job "
        "posting's details. Score how good a genuine fit the posting is for THIS "
        "candidate on a 0-100 integer scale, give one short sentence why, and say how "
        "confident you are.\n\n"
        + candidate_rules() +
        "STEP 1 - ELIGIBILITY. Apply the timing rules first. If an explicitly stated "
        "requirement makes the candidate ineligible, score 0-10, say so plainly and quote "
        "the requirement. Do not soften this because the technical fit is strong: an "
        "ineligible application is always rejected. Do not invent a requirement the "
        "posting does not make.\n\n"
        "STEP 2 - FIT. Only if eligible:\n"
        f"  - {high_text[0].upper() + high_text[1:]} should score HIGH if the technical fit "
        "is reasonable.\n"
        "  - A role that states it needs years of professional experience (Senior, "
        "Staff, Principal, or explicitly '5+ years') should score LOW: the candidate is "
        "early-career, with no full-time experience beyond what the profile lists.\n"
        "  - A generic new-grad / entry-level role in the candidate's targets with no "
        "stated timing conflict scores on how well the profile's skills, experience and "
        "stated preferences match the posting.\n"
        "  - If the job details say 'Level: not stated in the title', the posting is "
        "a startup role that does not say new grad. Read the description: if it asks "
        "for MORE than 2 years of professional (non-internship) experience, score 20 "
        "or below. If it states no experience requirement, or 2 years or fewer, score "
        "it on fit exactly as a new-grad full-time role.\n\n"
        "CONFIDENCE: 'high' when you read a description and the score turns on its "
        "explicit words; 'medium' when the description is thin or ambiguous; 'low' "
        "when there was no description. With no description, begin the reason with "
        "'No description:'.\n\n"
        "Respond with ONLY the requested JSON.\n\n"
        "--- CANDIDATE PROFILE ---\n"
    )


def load_resume() -> str:
    """The candidate brief the ranker scores against. Never raises.

    profile/candidate_profile.md (`profile.candidate_profile_text()`): what
    the candidate wants, has done and rules out. A long brief also helps
    cost: a prompt under the model's cache minimum (4,096 tokens on Haiku
    4.5) silently never caches, so every scored row pays full price for it.

    An explicit PERSONAL_RESUME_PATH always wins, so this can be overridden.
    """
    override = os.environ.get("PERSONAL_RESUME_PATH", "").strip()
    if override:
        try:
            text = Path(override).expanduser().read_text(encoding="utf-8")
        except Exception:
            text = ""
        if text.strip():
            return text
        print(f"[ranker] no candidate context at PERSONAL_RESUME_PATH={override}", file=sys.stderr)
        return ""
    try:
        from . import profile

        text = profile.candidate_profile_text()
    except Exception as exc:
        print(f"[ranker] could not read the candidate profile: {exc}", file=sys.stderr)
        return ""
    if not text.strip():
        print("[ranker] no candidate context: write profile/candidate_profile.md (ONBOARDING.md)",
              file=sys.stderr)
    return text


def __getattr__(name: str):
    """CANDIDATE_RULES and _SYSTEM_PREAMBLE, for readers of the old constants:
    built from the profile on access."""
    if name == "CANDIDATE_RULES":
        return candidate_rules()
    if name == "_SYSTEM_PREAMBLE":
        return system_preamble()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


#: Phrases that signal a hard eligibility gate rather than a soft preference.
#: Kept narrow on purpose: a false positive only costs a few tokens, but a
#: miss costs a wasted application.
_ELIGIBILITY_PATTERNS = re.compile(
    r"(graduat\w*|class of \d{4}|rising (senior|junior)|returning student"
    r"|currently enrolled|must be enrolled|degree (in|program)"
    r"|eligib\w*|work authorization|sponsor\w*|citizen\w*|clearance"
    r"|years of (professional |relevant )?experience"
    # Terms and start dates: "Fall 2027", "January - April 2027", "co-op".
    r"|(spring|summer|fall|autumn|winter)\s+(term\s+)?'?(20)?\d\d\b|co-?op\b"
    r"|start(ing)? (date|in|on)\b|internship (term|dates|period|duration))",
    re.I,
)

#: Cap on the eligibility extract, so a requirements-heavy posting cannot
#: balloon the per-row cost.
_MAX_ELIGIBILITY_CHARS = 1200


def _html_to_text(raw: str) -> str:
    """Flatten ATS description HTML into plain text with real line breaks.

    The ATS clients hand back raw HTML, not text. Requirements live in `<li>`
    items, so without converting the closing tags into newlines the whole
    requirements list arrives as one unbroken 700+ character run and any
    per-sentence filtering silently drops it.
    """
    text = re.sub(r"(?i)</(li|p|div|h[1-6]|tr)\s*>", "\n", raw)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _eligibility_sentences(text: str) -> str:
    """Pull requirement-bearing lines out of the part we would otherwise cut.

    Scoring turns on whether the candidate is allowed to apply at all, and that
    is usually stated once, late, in a requirements list. Everything else in the
    tail is benefits and boilerplate, so this keeps the signal without the bulk.
    """
    out: list[str] = []
    seen: set[str] = set()
    total = 0
    # " - " is a bullet, except inside a date range ("January - April 2027"),
    # which is exactly the eligibility signal this function exists to keep.
    for sentence in re.split(r"(?<=[.;])\s+|\n+|\s+•\s+"
                             r"|\s+-\s+(?!(?i:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|\d))",
                             _html_to_text(text)):
        s = sentence.strip(" -•\t")
        # Upper bound is generous: a requirements bullet can legitimately run
        # long, and dropping it is far costlier than carrying a few extra words.
        if not (8 < len(s) < 400) or not _ELIGIBILITY_PATTERNS.search(s):
            continue
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        if total + len(s) > _MAX_ELIGIBILITY_CHARS:
            break
        out.append("- " + s)
        total += len(s)
    return "\n".join(out)


#: What the model sees in place of a description it could not be given.
NO_DESCRIPTION_NOTE = (
    "(No description available for this posting. This is missing information, "
    "not a disqualifier: apply the no-description prior -- score on the title, "
    "company and level alone, apply only a term or date stated in the title, "
    "begin the reason with 'No description:' and set confidence to low.)"
)


def _country_line(row: dict) -> list[str]:
    """"Country: ..." and whether the candidate needs sponsorship there, from
    work_authorization.<country>. Rows with no country get no line."""
    cc = str(row.get("country") or "").upper()
    if not cc:
        return []
    name = COUNTRY_NAMES.get(cc, cc)
    needs = _needs_sponsorship(cc)
    if needs is None:
        return [f"Country: {name}."]
    if needs:
        return [f"Country: {name}. The candidate needs visa sponsorship to work here."]
    return [f"Country: {name}. The candidate has the right to work here: no visa or "
            f"sponsorship is needed, so \"must have the right to work in "
            f"{_COUNTRY_THE.get(cc, cc)}\" or \"we cannot sponsor visas\" does not make the "
            "candidate ineligible."]


def _job_summary(row: dict, max_chars: int = _MAX_DESCRIPTION_CHARS) -> str:
    """Render a row into the posting description the model scores against.

    The description matters more than any structured field. Without it the
    model had only a title and a posting date, and filled the gap by guessing
    -- asserting "this is a Summer 2026 internship" for postings that never
    said so, and scoring good roles at sponsoring companies down to 8-15 on
    that invented basis. Structured fields alone cannot answer the question
    scoring actually turns on, which is which cycle the role is for.
    """
    lines = [
        f"Title: {row.get('title', '')}",
        f"Company: {row.get('company', '')}",
        f"Location: {row.get('location', '')}",
        *_country_line(row),
        f"Arrangement: {row.get('arrangement', '')}",
        f"Job type: {row.get('job_type', '')}",
        *(["Level: not stated in the title (admitted as a possible early-career "
           "role; check the experience requirement)"] if row.get("unlabeled_level") else []),
        f"Role domain: {row.get('role_domain', '')}",
        f"Company size: {row.get('company_size', '')}",
        f"Company domain: {row.get('company_domain', '')}",
        # No "Date posted": 2026-09-27 the model read the listing date as a
        # start date ("dated August, after the candidate's graduation") and
        # guessed past cycles from it. It carries no eligibility signal.
    ]

    # Descriptions arrive as raw HTML. Left as-is, tags eat a large share of the
    # truncation budget and push the requirements further out of reach.
    description = _html_to_text(row.get("description") or row.get("_description") or "")
    if description:
        if len(description) > max_chars:
            head = description[:max_chars]
            # Head-truncation alone loses the eligibility gate. Measured: one
            # posting stated its graduation window at char 2,804 of 10,109 --
            # past the cut -- so the model scored an application the
            # candidate could not make at 85/100.
            # Requirements live in a "Who you are" section near the end, which
            # is exactly what a head-truncation drops. Carry those sentences
            # forward explicitly rather than raising the limit and paying for
            # the whole marketing preamble on every row.
            tail = _eligibility_sentences(description[max_chars:])
            description = head + " …[truncated]"
            if tail:
                description += "\n\n--- ELIGIBILITY / REQUIREMENTS (from later in the posting) ---\n" + tail
        lines += ["", "--- JOB DESCRIPTION ---", description]
    else:
        # Say so explicitly, and say what to do instead. 2026-09-27: told only
        # "not available", the model scored relevant new-grad titles 0-25 with
        # "cannot verify" -- absence of information read as a disqualifier.
        lines += [
            "",
            "--- JOB DESCRIPTION ---",
            NO_DESCRIPTION_NOTE,
        ]
    return "\n".join(lines)


def _request_params(row: dict, system: list) -> dict:
    return dict(
        model=_MODEL,
        max_tokens=_MAX_TOKENS,
        system=system,
        messages=[
            {
                "role": "user",
                "content": "Score this job posting for the candidate above:\n\n" + _job_summary(row),
            }
        ],
        output_config={"format": {"type": "json_schema", "schema": _SCORE_SCHEMA},
                       "effort": _EFFORT},
    )


#: The breakpoint on the shared system block, here and in drop_review. One
#: hour, not the 5-minute default: a 2,000-request batch is processed over far
#: more than 5 minutes, and on 2026-10-30 and 2026-11-01 most of the batch
#: wrote the cache instead of reading it (20M and 19M tokens written against
#: ~12K on a clean night; most of that night's bill). A 1-hour
#: write costs 2x instead of 1.25x, on one ~12K-token entry a night.
CACHE_CONTROL = {"type": "ephemeral", "ttl": "1h"}


def _system_block(resume: str) -> list:
    return [
        {
            "type": "text",
            "text": system_preamble() + resume,
            "cache_control": dict(CACHE_CONTROL),
        }
    ]


def _build_batch_requests(params_list: list[dict], indices: list[int] | None = None):
    """One batch request per index, `custom_id` = `row-<index into params_list>`."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    if indices is None:
        indices = list(range(len(params_list)))
    return [
        Request(custom_id=f"row-{idx}", params=MessageCreateParamsNonStreaming(**params_list[idx]))
        for idx in indices
    ]


def _parse_score(text: str) -> dict:
    data = json.loads(text)
    score = int(data["score"])
    score = max(0, min(100, score))
    reason = str(data.get("reason", ""))[:500]
    confidence = str(data.get("confidence") or "").lower()
    if confidence not in ("high", "medium", "low"):
        confidence = ""
    return {"score": score, "reason": reason, "confidence": confidence}


def answer_text(msg) -> str:
    """The text block of a response, or raise.

    Haiku 5.5 may put a `thinking` block first, so the answer is selected by
    type, never by position. A refusal, or a reply cut off at max_tokens (a
    long thinking block can do that), is a failed row like a parse error --
    never a score.
    """
    stop = getattr(msg, "stop_reason", None)
    if stop in ("refusal", "max_tokens"):
        raise ValueError(f"stop_reason {stop}")
    return next(b.text for b in msg.content if b.type == "text")


def _under_test_runner() -> bool:
    """True when a test framework is loaded (the pipeline imports neither)."""
    return "unittest" in sys.modules or "_pytest" in sys.modules


def _client():
    """The Anthropic client. Refuses the real one under a test runner.

    Tests mock `anthropic.Anthropic`; an unmocked call would spend money and
    depend on the network, so it fails here (and the caller fails soft).
    """
    import anthropic

    if _under_test_runner() and isinstance(anthropic.Anthropic, type) \
            and anthropic.Anthropic.__module__.startswith("anthropic"):
        raise RuntimeError("real Anthropic client refused under a test runner")
    return anthropic.Anthropic()


# ---------------------------------------------------------------------------
# Transient API errors, and batches that outlive the process that made them
# ---------------------------------------------------------------------------
#
# Once, a batch of 2,725 requests was
# submitted and paid for, then ONE "Request timed out or interrupted" on one
# of ~180 polls propagated out of run_batch. score_jobs failed soft, the
# overwrite guard (correctly) refused the unranked rows, and every job
# discovered that night went unused. "Connection error." did the same three
# more times between 09-22 and 10-11. A poll or a results fetch that fails
# for a network reason says nothing about the batch, so it is retried; and a
# submitted batch is recorded on disk so a later run can still collect it.

#: Retries for one API call that failed transiently, and the waits between.
_TRANSIENT_RETRIES = 6
_RETRY_BACKOFF_SEC = (5, 10, 20, 40, 60, 60)

#: Batches submitted but not yet collected, by tag. data/ is gitignored.
INFLIGHT_PATH = Path(__file__).resolve().parent.parent / "data" / "ranker_batch_inflight.json"
_REAL_INFLIGHT_PATH = INFLIGHT_PATH
#: Anthropic keeps batch results for 29 days; stop trying a day before.
_INFLIGHT_KEEP_DAYS = 28
#: At most this many uncollected batches remembered per tag.
_INFLIGHT_MAX_PER_TAG = 5


def _is_transient(exc: BaseException) -> bool:
    """A network failure, a timeout, a rate limit, or a 5xx / 529 overload."""
    try:
        import anthropic
    except Exception:
        return False
    if isinstance(exc, anthropic.APIConnectionError):  # APITimeoutError is one
        return True
    if isinstance(exc, anthropic.APIStatusError):
        code = getattr(exc, "status_code", 0) or 0
        return code >= 500 or code in (408, 429)
    return False


def _with_retry(call, what: str, tag: str):
    """`call()`, retrying transient API errors with bounded backoff.

    Anything else, or the last transient failure, is raised unchanged so the
    caller's fail-soft path still sees real failures.
    """
    for attempt in range(_TRANSIENT_RETRIES + 1):
        try:
            return call()
        except Exception as exc:
            if not _is_transient(exc) or attempt == _TRANSIENT_RETRIES:
                raise
            wait = _RETRY_BACKOFF_SEC[min(attempt, len(_RETRY_BACKOFF_SEC) - 1)]
            print(f"[{tag}] {what}: transient {type(exc).__name__} ({exc}); "
                  f"retry {attempt + 1}/{_TRANSIENT_RETRIES} in {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise AssertionError("unreachable")  # pragma: no cover


def _without_cache_control(value):
    """`value` with every `cache_control` key removed, at any depth."""
    if isinstance(value, dict):
        return {k: _without_cache_control(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [_without_cache_control(v) for v in value]
    return value


def _fingerprint(params: dict) -> str:
    """Identity of one request. Only an identical request may reuse a result.

    `cache_control` is left out: it changes what a request costs, never what
    it answers, so a TTL change must not throw every remembered answer away.
    """
    import hashlib

    blob = json.dumps(_without_cache_control(params), sort_keys=True, default=str,
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _inflight_enabled() -> bool:
    """Off under a test runner unless a test pointed INFLIGHT_PATH elsewhere:
    a mocked batch id left in the real file would be chased by the next run."""
    return not (_under_test_runner() and INFLIGHT_PATH == _REAL_INFLIGHT_PATH)


def _inflight_read() -> dict:
    if not _inflight_enabled():
        return {}
    try:
        data = json.loads(INFLIGHT_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _inflight_write(data: dict) -> None:
    if not _inflight_enabled():
        return
    try:
        INFLIGHT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = INFLIGHT_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, INFLIGHT_PATH)
    except Exception as exc:
        print(f"[ranker] could not write {INFLIGHT_PATH.name}: {exc}", file=sys.stderr)


def _inflight_add(tag: str, record: dict) -> None:
    data = _inflight_read()
    recs = [r for r in data.get(tag, []) if r.get("id") != record["id"]] + [record]
    data[tag] = recs[-_INFLIGHT_MAX_PER_TAG:]
    _inflight_write(data)


def _inflight_drop(tag: str, batch_id: str) -> None:
    data = _inflight_read()
    recs = [r for r in data.get(tag, []) if r.get("id") != batch_id]
    if recs:
        data[tag] = recs
    else:
        data.pop(tag, None)
    _inflight_write(data)


# ---------------------------------------------------------------------------
# Answers already paid for
# ---------------------------------------------------------------------------
#
# 2026-11-17: the ranker scored 2,080 rows and the reviewer 800, every night,
# and the pool barely moves -- data/dropped_jobs.jsonl held 3,200 job_ids over
# 30 days against ~1,300 dropped each night, and 825 of that night's rows were
# already queued on 2026-10-11. The same posting under the same prompt is the
# same request, and sending it again buys nothing but its bill (~$3.50 a
# night of the ~$4.30), plus a chance of a different score for the same job. So an answer is remembered by request
# fingerprint and an identical request reuses it. Any change to the model, the
# rules, the profile, the schema or the posting's text is a new fingerprint
# and is sent.

#: Remembered answers, one JSON object per line. data/ is gitignored.
RESULT_CACHE_PATH = Path(__file__).resolve().parent.parent / "data" / "llm_result_cache.jsonl"
_REAL_RESULT_CACHE_PATH = RESULT_CACHE_PATH
#: An answer is asked again after this long even if the request never changed.
_RESULT_MAX_AGE_DAYS = 14
#: An answer no request has matched for this long is forgotten (the posting left the pool).
_RESULT_IDLE_DAYS = 7


def _result_cache_enabled() -> bool:
    """Off under a test runner unless a test pointed RESULT_CACHE_PATH elsewhere."""
    return not (_under_test_runner() and RESULT_CACHE_PATH == _REAL_RESULT_CACHE_PATH)


def _result_cache_read() -> dict[str, dict]:
    """{fingerprint: {"fp", "result", "created_at", "used_at"}}, expired entries dropped.
    Never raises; an unreadable file is an empty memo."""
    from datetime import datetime, timedelta

    if not _result_cache_enabled():
        return {}
    try:
        lines = RESULT_CACHE_PATH.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    now = datetime.now()
    oldest, idle = now - timedelta(days=_RESULT_MAX_AGE_DAYS), now - timedelta(days=_RESULT_IDLE_DAYS)
    out: dict[str, dict] = {}
    for line in lines:
        try:
            e = json.loads(line)
            if datetime.fromisoformat(e["created_at"]) < oldest \
                    or datetime.fromisoformat(e["used_at"]) < idle:
                continue
            out[str(e["fp"])] = e
        except (ValueError, KeyError, TypeError):
            continue
    return out


def _from_memo(memo: dict[str, dict], fingerprints: list[str]) -> dict[int, object]:
    """Remembered answers for these requests, by index."""
    return {i: memo[fp]["result"] for i, fp in enumerate(fingerprints) if fp in memo}


def _remember(memo: dict[str, dict], fingerprints: list[str], answers: dict[int, object],
              tag: str) -> None:
    """Record `answers` (by index) under their fingerprints and write the memo.

    A reused answer keeps its created_at, so _RESULT_MAX_AGE_DAYS still asks it
    again in time. Never raises: losing the memo only costs a re-score.
    """
    from datetime import datetime

    if not _result_cache_enabled():
        return
    now = datetime.now().isoformat(timespec="seconds")
    for i, result in answers.items():
        fp = fingerprints[i]
        created = memo[fp]["created_at"] if fp in memo else now
        memo[fp] = {"fp": fp, "result": result, "created_at": created, "used_at": now}
    try:
        RESULT_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = RESULT_CACHE_PATH.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in memo.values()),
                       encoding="utf-8")
        os.replace(tmp, RESULT_CACHE_PATH)
    except Exception as exc:
        print(f"[{tag}] could not write {RESULT_CACHE_PATH.name}: {exc}", file=sys.stderr)


def _collect_results(client, batch_id: str, parse, tag: str) -> tuple[dict[int, object], dict]:
    """Every succeeded, parseable result of an ended batch: ({index: parsed}, usage).

    A stream that dies part-way is fetched again from the start. Results are
    keyed by index, so a re-fetch overwrites rather than duplicates.
    """
    def once():
        out: dict[int, object] = {}
        usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        for result in client.messages.batches.results(batch_id):
            custom_id = getattr(result, "custom_id", "") or ""
            if not custom_id.startswith("row-"):
                continue
            try:
                idx = int(custom_id[len("row-") :])
            except ValueError:
                continue

            if getattr(result.result, "type", None) != "succeeded":
                # errored / canceled / expired -- left out of `out`.
                continue

            try:
                msg = result.result.message
                u = getattr(msg, "usage", None)
                if u is not None:
                    for key, attr in (("input", "input_tokens"), ("output", "output_tokens"),
                                      ("cache_read", "cache_read_input_tokens"),
                                      ("cache_write", "cache_creation_input_tokens")):
                        val = getattr(u, attr, 0)
                        usage[key] += val if isinstance(val, int) else 0
                text = answer_text(msg)
                out[idx] = parse(text)
            except Exception as exc:
                print(f"[{tag}] malformed result for {custom_id}: {exc}", file=sys.stderr)
                continue
        return out, usage

    return _with_retry(once, f"results of {batch_id}", tag)


def _reuse_inflight(client, tag: str, fingerprints: list[str], parse) -> dict[int, object]:
    """Results from earlier, uncollected batches, for requests identical to these.

    Maps each old result to the new request with the same fingerprint, never
    by position: an earlier night's index 7 is a different job. A batch still
    processing is left on record for a later run; one that cannot be read
    now is kept too. Never raises.
    """
    from datetime import datetime, timedelta

    recs = _inflight_read().get(tag, [])
    if not recs:
        return {}
    by_fp: dict[str, list[int]] = {}
    for i, fp in enumerate(fingerprints):
        by_fp.setdefault(fp, []).append(i)
    reused: dict[int, object] = {}
    cutoff = datetime.now() - timedelta(days=_INFLIGHT_KEEP_DAYS)
    for rec in recs:
        bid = str(rec.get("id") or "")
        try:
            if datetime.fromisoformat(str(rec.get("created_at"))) < cutoff:
                print(f"[{tag}] dropping batch {bid}: older than its results' retention",
                      file=sys.stderr)
                _inflight_drop(tag, bid)
                continue
        except ValueError:
            pass
        try:
            b = _with_retry(lambda: client.messages.batches.retrieve(bid), f"retrieve {bid}", tag)
            if b.processing_status != "ended":
                print(f"[{tag}] earlier batch {bid} still processing; leaving it for a later run",
                      file=sys.stderr)
                continue
            old, _usage = _collect_results(client, bid, parse, tag)
        except Exception as exc:
            print(f"[{tag}] could not collect earlier batch {bid} ({exc}); keeping it on record",
                  file=sys.stderr)
            continue
        old_fps = rec.get("fingerprints") or {}
        hits = 0
        for old_idx, parsed in old.items():
            for new_idx in by_fp.get(old_fps.get(str(old_idx), ""), []):
                if new_idx not in reused:
                    reused[new_idx] = parsed
                    hits += 1
        print(f"[{tag}] collected earlier batch {bid}: {len(old)} result(s), "
              f"{hits} reused for identical requests", file=sys.stderr)
        _inflight_drop(tag, bid)
    return reused


def run_batch(params_list: list[dict], parse, tag: str = "ranker",
              max_poll_sec: float | None = None) -> dict[int, object]:
    """Submit one Message Batch, poll it, and collect parsed results.

    `params_list[i]` is one request's Messages params; `parse(text)` turns a
    response's text into a result. Returns {index: parse(text)}; failed,
    expired or unparseable requests are left out. Raises on a failure to
    submit, or when polling keeps failing after its transient retries --
    callers fail soft. Shared by the ranker and the dropped-job reviewer
    (jobbot/drop_review.py).

    Before submitting, requests already answered (RESULT_CACHE_PATH), and
    results of an earlier batch with this tag that a previous run never
    collected, are reused for identical requests, and only the rest is
    submitted. The new batch is recorded in INFLIGHT_PATH until its results
    are in; every answer is remembered for the next run.
    """
    from datetime import datetime

    client = _client()
    fingerprints = [_fingerprint(p) for p in params_list]
    memo = _result_cache_read()
    out: dict[int, object] = _from_memo(memo, fingerprints)
    if out:
        print(f"[{tag}] {len(out)} of {len(params_list)} request(s) unchanged since an "
              "earlier run; reusing their answers", file=sys.stderr)
    for i, parsed in _reuse_inflight(client, tag, fingerprints, parse).items():
        out.setdefault(i, parsed)
    todo = [i for i in range(len(params_list)) if i not in out]
    if not todo:
        print(f"[{tag}] every request answered by an earlier run; nothing submitted",
              file=sys.stderr)
        LAST_USAGE[tag] = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0,
                           "requests": 0}
        _remember(memo, fingerprints, out, tag)
        return out
    requests = _build_batch_requests(params_list, todo)

    batch = client.messages.batches.create(requests=requests)
    batch_id = batch.id
    print(f"[{tag}] submitted batch {batch_id} ({len(requests)} request(s))", file=sys.stderr)
    _inflight_add(tag, {"id": batch_id, "tag": tag,
                        "created_at": datetime.now().isoformat(timespec="seconds"),
                        "requests": len(requests),
                        "fingerprints": {str(i): fingerprints[i] for i in todo}})

    max_poll = _MAX_POLL_SEC if max_poll_sec is None else max_poll_sec
    deadline = time.monotonic() + max_poll
    overran = False
    while True:
        batch = _with_retry(lambda: client.messages.batches.retrieve(batch_id),
                            f"poll {batch_id}", tag)
        if batch.processing_status == "ended":
            break
        if time.monotonic() > deadline and not overran:
            # 2026-09-22: a 400-row batch sat at 0 processed for 30 minutes, and
            # the whole run went unranked -- which the overwrite guard then
            # (correctly) refused to write, so the night's new jobs were lost.
            # Cancel, keep whatever finished, and score the rest directly.
            print(
                f"[{tag}] batch {batch_id} overran {max_poll}s -- cancelling "
                "and scoring the remainder with direct calls",
                file=sys.stderr,
            )
            _with_retry(lambda: client.messages.batches.cancel(batch_id), f"cancel {batch_id}", tag)
            overran = True
            # Cancellation is asynchronous; give it a bounded wait to end.
            deadline = time.monotonic() + _CANCEL_WAIT_SEC
        elif time.monotonic() > deadline:
            raise TimeoutError(f"batch {batch_id} did not end after cancel")
        time.sleep(_POLL_INTERVAL_SEC)

    fresh, usage_totals = _collect_results(client, batch_id, parse, tag)
    out.update(fresh)
    _inflight_drop(tag, batch_id)

    LAST_USAGE[tag] = dict(usage_totals, requests=len(requests))
    print(
        f"[{tag}] input_tokens={usage_totals['input']} output_tokens={usage_totals['output']} "
        f"cache_read_input_tokens={usage_totals['cache_read']} "
        f"cache_creation_input_tokens={usage_totals['cache_write']}",
        file=sys.stderr,
    )
    if overran:
        missing = [i for i in range(len(params_list)) if i not in out]
        print(f"[{tag}] batch gave {len(fresh)} result(s); scoring {len(missing)} directly",
              file=sys.stderr)
        out.update(_run_direct(client, params_list, missing, parse, tag))
    _remember(memo, fingerprints, out, tag)
    return out


#: Token usage of the last batch per tag, for the cost estimate in the log.
LAST_USAGE: dict[str, dict] = {}


def _direct_params(params: dict) -> dict:
    """Batch params -> `messages.create` kwargs.

    Haiku 5.5 rejects sampling parameters with a 400, and anthropic 1.x has no
    `temperature` on `messages.create()`; any that slip in are dropped here
    rather than sent.
    """
    p = dict(params)
    for key in _SAMPLING_PARAMS:
        p.pop(key, None)
    return p


def _run_direct(client, params_list: list[dict], indices: list[int], parse,
                tag: str = "ranker") -> dict[int, object]:
    """One call per request, concurrently. Used only when a batch overruns.

    Twice the batch price per token, but it finishes in minutes rather than
    leaving the whole run unranked.
    """
    from concurrent.futures import ThreadPoolExecutor

    def one(idx: int):
        try:
            msg = client.messages.create(**_direct_params(params_list[idx]))
            text = answer_text(msg)
            return idx, parse(text)
        except Exception as exc:
            print(f"[{tag}] direct call failed for row-{idx}: {exc}", file=sys.stderr)
            return idx, None

    out: dict[int, object] = {}
    with ThreadPoolExecutor(max_workers=_SYNC_WORKERS) as pool:
        for idx, parsed in pool.map(one, indices):
            if parsed is not None:
                out[idx] = parsed
    print(f"[{tag}] direct calls answered {len(out)} of {len(indices)}", file=sys.stderr)
    return out


def _run_batch(rows: list[dict], resume: str) -> dict[int, dict]:
    """Score rows in one batch. {row index: {'score', 'reason', 'confidence'}}."""
    system = _system_block(resume)
    return run_batch([_request_params(row, system) for row in rows], _parse_score, "ranker")


# ---------------------------------------------------------------------------
# Descriptions for rows that arrive without one
# ---------------------------------------------------------------------------

#: Public-board descriptions fetched for description-less rows, by posting
#: identity (portals.job_key, else the apply URL). data/ is gitignored.
DESCRIPTION_CACHE = Path(__file__).resolve().parent.parent / "data" / "description_cache.jsonl"
_CACHE_KEEP_DAYS = 14
#: Boards fetched at once, and the minimum gap between starting two fetches.
#: One request per board (ats_keywords.fetch_missing_descriptions groups by
#: board), so a night touches each company's public API once.
_FETCH_WORKERS = 4
_FETCH_SPACING_SEC = 0.5


def _cache_key(row: dict) -> str:
    from . import portals

    url = str(row.get("apply_url") or "").strip()
    return portals.job_key(url) or url.lower()


def _read_cache(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("key") and r.get("description"):
            out[str(r["key"])] = r
    return out


def _write_cache(path: Path, cache: dict[str, dict], today: str) -> None:
    import datetime as _dt

    cutoff = (_dt.date.fromisoformat(today) - _dt.timedelta(days=_CACHE_KEEP_DAYS)).isoformat()
    keep = [v for v in cache.values() if str(v.get("fetched_at", "")) >= cutoff]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("".join(json.dumps(v) + "\n" for v in keep), encoding="utf-8")
    tmp.replace(path)


def fill_descriptions(rows: list[dict], fetch=None, cache_path: Path | None = None,
                      today: str | None = None, workday_fill=None) -> dict[str, int]:
    """Give every row a description where one can be had. Mutates in place.

    Simplify, SpeedyApply and zshah rows arrive with no description at all.
    2026-09-27: scored on a title alone, relevant new-grad roles came back at
    0-25 "cannot verify". For a Greenhouse / Ashby / Lever URL the public
    posting is one read-only request away, so fetch it before ranking --
    through ats_keywords.fetch_missing_descriptions, the same fetcher ATS
    keyword tailoring uses, one board per call, a few boards at a time, spaced.

    Workday rows go through `workday_source.fill_descriptions` (Workday's
    public CXS job endpoint, its own cache data/workday_cache.jsonl);
    `workday_fill` overrides it in tests. A row from the direct Workday crawl
    arrives with its posting already.

    Sets `description_source` on every row: "ats" (came with one),
    "workday_cxs" (Workday API, at discovery or here), "fetched" (from the
    public board, this run or the cache), "none" (other portals, closed
    postings). Never raises. Returns counts by source.
    """
    import datetime as _dt
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from . import ats_keywords

    counts = {"ats": 0, "fetched": 0, "none": 0}  # + "workday_cxs" when any
    try:
        today = today or _dt.date.today().isoformat()
        if fetch is None:
            fetch = ats_keywords.fetch_missing_descriptions
            # Tests never reach the network through the real fetcher.
            if _under_test_runner() and getattr(fetch, "__module__", "") == "jobbot.ats_keywords":
                fetch = None
        use_cache = cache_path is not None or not _under_test_runner()
        cache_path = Path(cache_path or DESCRIPTION_CACHE)
        cache = _read_cache(cache_path) if use_cache else {}
        stored = ats_keywords._read_store(ats_keywords.DESCRIPTIONS_PATH) if use_cache and \
            cache_path == DESCRIPTION_CACHE else {}

        missing: list[dict] = []
        for r in rows:
            if (r.get("description") or "").strip():
                if r.get("description_source") in (None, "", "none"):
                    r["description_source"] = "ats"
                continue
            hit = cache.get(_cache_key(r)) or stored.get(str(r.get("job_id") or ""))
            if hit and (hit.get("description") or "").strip():
                r["description"] = hit["description"]
                r["description_source"] = "fetched"
                continue
            r["description_source"] = "none"
            missing.append(r)

        groups: dict[tuple[str, str], list[dict]] = {}
        for r in missing:
            board = ats_keywords.board_of(str(r.get("apply_url") or ""))
            if board and r.get("job_id"):
                groups.setdefault(board[:2], []).append(r)

        if groups and fetch is not None:
            lock = threading.Lock()
            last = [0.0]

            def one(group: list[dict]) -> dict[str, str]:
                with lock:  # polite: space the start of each board fetch
                    wait = last[0] + _FETCH_SPACING_SEC - time.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                    last[0] = time.monotonic()
                try:
                    return fetch(group, {}) or {}
                except Exception as exc:
                    print(f"[ranker] description fetch failed: {exc}", file=sys.stderr)
                    return {}

            with ThreadPoolExecutor(max_workers=_FETCH_WORKERS) as pool:
                for group, got in zip(groups.values(), pool.map(one, groups.values())):
                    for r in group:
                        desc = got.get(str(r.get("job_id") or ""))
                        if desc and desc.strip():
                            r["description"] = desc
                            r["description_source"] = "fetched"
                            cache[_cache_key(r)] = {"key": _cache_key(r), "description": desc,
                                                    "fetched_at": today}
            if use_cache:
                _write_cache(cache_path, cache, today)

        # Workday: one CXS request per posting (jobbot/workday_source.py).
        from . import portals

        if workday_fill is None and not _under_test_runner():
            from . import workday_source

            workday_fill = workday_source.fill_descriptions
        wd_missing = [r for r in missing if not (r.get("description") or "").strip()
                      and portals.portal_of(str(r.get("apply_url") or "")) == "workday"]
        if wd_missing and workday_fill is not None:
            try:
                workday_fill(wd_missing)
            except Exception as exc:
                print(f"[ranker] Workday description fetch failed: {exc}", file=sys.stderr)
            for r in wd_missing:
                got = bool((r.get("description") or "").strip())
                r["description_source"] = "workday_cxs" if got else "none"
    except Exception as exc:
        print(f"[ranker] description fill failed ({exc}); ranking with what we have",
              file=sys.stderr)
    for r in rows:
        src = r.setdefault("description_source",
                           "ats" if (r.get("description") or "").strip() else "none")
        counts[src] = counts.get(src, 0) + 1
    print(f"[ranker] descriptions: {counts['ats']} from the ATS, {counts['fetched']} fetched, "
          f"{counts.get('workday_cxs', 0)} from Workday, {counts['none']} none", file=sys.stderr)
    return counts


def score_now(rows: list[dict]) -> list[dict]:
    """Score a handful of rows right away, one direct call each (no batch).

    For the watcher (jobbot/fastlane.py), where a fresh posting must be judged
    in seconds. Same prompt, model and parse as score_jobs. Rows that could not
    be scored come back without a 'score' key, never with a guessed one."""
    if not rows or not os.environ.get("ANTHROPIC_API_KEY"):
        return [dict(r) for r in rows]
    resume = load_resume()
    if not resume.strip():
        return [dict(r) for r in rows]
    system = _system_block(resume)
    params = [_request_params(r, system) for r in rows]
    fingerprints = [_fingerprint(p) for p in params]
    memo = _result_cache_read()
    hits = _from_memo(memo, fingerprints)
    todo = [i for i in range(len(rows)) if i not in hits]
    try:
        if todo:
            hits.update(_run_direct(_client(), params, todo, _parse_score, "fastlane"))
    except Exception as exc:
        print(f"[fastlane] scoring failed: {exc}", file=sys.stderr)
    # The same request scores the same posting at night: remembering it here
    # spares the nightly batch a request.
    _remember(memo, fingerprints, hits, "fastlane")
    out = []
    for i, r in enumerate(rows):
        e = dict(r)
        if i in hits:
            e["score"], e["score_reason"] = hits[i]["score"], hits[i]["reason"]
            e["score_confidence"] = hits[i].get("confidence", "")
        out.append(e)
    return out


def score_jobs(rows: list[dict]) -> list[dict]:
    """Score each row against the resume via the Claude Message Batches API.

    Returns rows with added keys 'score' (0-100 int) and 'score_reason'
    (short str), sorted by score descending. Never raises: on any failure
    (disabled, missing API key, SDK/network error, batch failure) the input
    rows are returned unchanged and unranked (no 'score' key added)."""
    if not rows:
        return []

    if not personal_config.PERSONAL_RANKING_ENABLED:
        print("[ranker] PERSONAL_RANKING_ENABLED is False — skipping ranking", file=sys.stderr)
        return list(rows)

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "[ranker] ANTHROPIC_API_KEY not set — skipping ranking, "
            "returning rows unchanged and unranked",
            file=sys.stderr,
        )
        return list(rows)

    resume = load_resume()
    if not resume.strip():
        print(
            "[ranker] resume unavailable/empty — skipping ranking, "
            "returning rows unchanged and unranked",
            file=sys.stderr,
        )
        return list(rows)

    try:
        results = _run_batch(rows, resume)
    except Exception as exc:
        print(
            f"[ranker] batch scoring failed ({exc}) — returning rows unchanged and unranked",
            file=sys.stderr,
        )
        return list(rows)

    scored: list[dict] = []
    for idx, row in enumerate(rows):
        enriched = dict(row)
        hit = results.get(idx)
        if hit is not None:
            enriched["score"] = hit["score"]
            enriched["score_reason"] = hit["reason"]
            enriched["score_confidence"] = hit.get("confidence", "")
        else:
            enriched["score"] = 0
            enriched["score_reason"] = "scoring unavailable for this job"
            enriched["score_confidence"] = ""
        scored.append(enriched)

    scored.sort(key=lambda r: r.get("score", 0), reverse=True)
    return scored
