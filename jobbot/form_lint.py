"""Check a filled form's answers before the submit click.

Audits of submitted forms find mistakes no prompt rule stops: a visa status
the profile does not state, an authorization answer that contradicts the
profile, a wrong enrollment answer, "Other" picked for field of study, an
empty graduation date, a degree start year autofill got wrong, a past job
called current. Each is a fact in profile/answers.yml or profile/search.yml,
so each is checked here, in code, against the profile (jobbot.profile).
Nothing in this file knows who the candidate is.

A worker writes `<pdf>-answers.json` with form_dump.js, then runs

    .venv/bin/python -m jobbot.form_lint <answers.json> --profile <application_profile> --country <work_country>

Exit 1 means at least one BLOCK: fix that field in the form, dump again, and
re-run. Never submit while a BLOCK stands; park if it cannot be fixed.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from jobbot import profile as P

#: Required fields a portal hides and never asks for (one big-name portal's
#: Submit goes straight to success without ever showing this radio).
KNOWN_HIDDEN = re.compile(r"choose your ai preference", re.I)

#: Says the candidate holds OPT / CPT today. Blocked unless one of the
#: profile's own visa_status texts says so (see `_holds_now`).
ON_OPT = re.compile(
    r"\b(i am|i'm|currently|presently)\b[^.]{0,30}\bon (an? )?(f-1 )?(opt|cpt)\b"
    r"|\b(f-1 )?student on (opt|cpt)\b|\bon f-1 opt\b|\b(opt|cpt) (is )?(currently )?active\b"
    r"|\bi (currently )?hold (an? )?(opt|cpt)\b",
    re.I,
)
HOLDS_EAD = re.compile(r"\bi (currently )?(hold|have) (an? )?(ead|employment authori[sz]ation document)\b", re.I)
#: A visa_status that mentions OPT / CPT only as something still to come.
OPT_LATER = re.compile(
    r"\b(expect|will|plan|intend|going|eligible|apply|applying)\w*\b[^.;]{0,30}\b(opt|cpt)\b"
    r"|\b(no|not yet|without)\b[^.;]{0,15}\b(opt|cpt)\b",
    re.I,
)
PLACEHOLDER = re.compile(r"\[(company|role|name|position)\]|\blorem ipsum\b|\bTODO\b|\{\{|\}\}", re.I)

# ------------------------------------------------- work-authorization questions
UNRESTRICTED = re.compile(
    r"any employer|all employers|unrestricted|without restriction"
    r"|without (the need for |requiring |company |employer |visa )?(any )?sponsor", re.I)
#: "...on a permanent basis": only a citizen, a permanent resident or someone
#: authorized for any employer says Yes.
PERMANENT_BASIS = re.compile(r"permanent basis|permanently (authori[sz]ed|eligible)", re.I)
#: Inverted phrasing: Yes means NO sponsorship is needed.
DOES_NOT_REQUIRE = re.compile(r"(do|does|will) not (require|need)|don't (require|need)", re.I)
REQUIRES_SPONSOR = re.compile(
    r"(require|need)[^?]{0,80}sponsor|sponsor[^?]{0,40}(now or|in the future)"
    r"|(require|need)[^?]{0,40}\b(visa|work permit)\b", re.I)
SPONSOR_NOW_ONLY = re.compile(r"\b(currently|at this time|right now|at present|presently)\b", re.I)
SPONSOR_FUTURE = re.compile(r"\bfuture\b|\blater\b|\bat any (point|time)\b|\bever\b", re.I)
SPONSOR_NOW = re.compile(r"\bnow\b|\bcurrently\b|\bpresently\b", re.I)
AUTH_TO_WORK = re.compile(r"(legally )?authori[sz]ed to work|legally (eligible|able) to work|eligible to work", re.I)
RIGHT_TO_WORK = re.compile(r"right to work|(have|hold) (a |an )?(valid )?work permit", re.I)
CLEARANCE = re.compile(
    r"\b(hold|have|possess)\b[^?]{0,40}\b(security )?clearance|\b(active|current) (security )?clearance", re.I)
CLEARANCE_ELIGIBILITY = re.compile(r"obtain|eligible|able to|willing|could you|can you get", re.I)

CITIZEN_TERMS = re.compile(
    r"\bcitizen|permanent resident|green card|lawful permanent|indefinite leave|settled status"
    r"|\bu\.?s\.? persons?\b", re.I)
ASKS_CITIZEN = re.compile(r"\bcitizen", re.I)
ASKS_PR = re.compile(r"permanent resident|green card|lawful permanent|indefinite leave|settled status", re.I)
ASKS_US_PERSON = re.compile(r"\bu\.?s\.? persons?\b", re.I)
ARE_YOU_A = re.compile(
    r"\bare you (a|an)\b[^?]{0,40}(citizen|permanent resident|green card|u\.?s\.? person)", re.I)
#: A place a question names: "work in <Place>", "citizen of <Place>", "a
#: <Place> citizen". Only the lead-in is case-insensitive; the place is the
#: capitalised run after it. A place that is no supported country ("an EU
#: citizen", "authorized to work in Canada") means the question is not judged.
NAMED_PLACE = (
    re.compile(r"(?i:\b(?:work(?:ing)?|reside|resident|live|living|based)\s+in"
               r"|\b(?:citizen(?:ship)?|national|resident)\s+of)\s+(?i:the\s+)?"
               r"(?P<place>[A-Z][\w.]*(?:\s+[A-Z][\w.]*)*)"),
    re.compile(r"(?i:\ban?)\s+(?P<place>[A-Z][\w.]*(?:\s+[A-Z][\w.]*)*)\s+(?i:citizen|national|passport)"),
)
#: Capitalised words that are not a place ("work in The Country Where...").
NOT_A_PLACE = {"country", "countries", "any", "this", "that", "your", "our", "which", "where",
               "location", "office", "person", "persons", "valid", "current", "citizen", "u"}

VISA_STATUS_Q = re.compile(
    r"visa|immigration|work authori[sz]ation status|citizenship status|work status|residency status"
    r"|current status", re.I)
#: Visa words that identify one country's status ("F-1", "H-1B", "skilled worker").
VISA_TOKENS = re.compile(
    r"\bf-?1\b|\bj-?1\b|\bh-?1-?b\b|\bopt\b|\bcpt\b|\bead\b|\bl-?1\b|\bo-?1\b|\be-?3\b"
    r"|\btn visa\b|green card|skilled worker|graduate (?:route|visa)|indefinite leave|\bilr\b"
    r"|settled status|tier ?\d", re.I)
SAYS_NEEDS_SPONSOR = re.compile(r"\b(require|need)s?\b[^.;]{0,30}\bsponsor|\bsponsorship (is )?(required|needed)", re.I)
SAYS_NO_SPONSOR = re.compile(
    r"\b(no|not|never|without|n't)\b[^.;]{0,20}\b(require|need)\w*\b[^.;]{0,20}\bsponsor"
    r"|\bno (visa |employer )?sponsorship\b|\bwithout (visa |employer )?sponsorship\b", re.I)

#: How a question names a supported country (profile.SUPPORTED_COUNTRIES).
COUNTRY_WORDS = {
    "US": re.compile(
        r"united states|\bu\.\s?s\.(\s?a\.?)?|\busa\b|\bus (citizen|person|persons|employer|employers"
        r"|work|government|national)\b|\bin the us\b|\bamerica|h-?1-?b|green card|\bopt\b|\bcpt\b"
        r"|\bf-?1\b", re.I),
    "UK": re.compile(
        r"united kingdom|\bu\.\s?k\.?|\buk\b|\bbritain\b|\bbritish\b|\bengland\b|\bscotland\b"
        r"|\bwales\b|northern ireland|indefinite leave|settled status|\bilr\b", re.I),
}
#: A free-text value claiming citizenship of a supported country.
CLAIMS_CITIZEN = {
    "US": re.compile(r"\b(u\.?\s?s\.?(\s?a\.?)?|united states|american)\s+(citizen|national)", re.I),
    "UK": re.compile(r"\b(u\.?\s?k\.?|united kingdom|british)\s+(citizen|national)", re.I),
}

# ------------------------------------------------------------- other questions
FIELD_OF_STUDY = re.compile(
    r"^(discipline|field of study|major|major / field of study|area of study|what (is|was) your major.*)$", re.I)
STILL_STUDENT = re.compile(
    r"still (a )?student|currently enrolled|currently a student|are you a (current )?student", re.I)
RETURNING = re.compile(
    r"return(ing)? to (school|university|college|your (studies|degree|program))|returning student", re.I)
CURRENT_EMPLOYER_FIELD = re.compile(
    r"current (company|employer|organi[sz]ation)|present (company|employer)", re.I)
CURRENTLY_EMPLOYED_Q = re.compile(r"currently employed|are you employed", re.I)
NOT_EMPLOYED_VALUE = re.compile(
    r"^(n/?a|none|-+|not (currently )?employed|unemployed|not applicable|student|no)\.?$", re.I)
#: "I currently work as an X at Org", "I'm currently an intern at Org", "my
#: current employer is Org". The organisation is the capitalised run after the
#: lead-in; only the lead-in is case-insensitive.
CURRENT_CLAIM = re.compile(
    r"(?i:\b(?:i|i'm|i am)\s+(?:am\s+)?(?:currently|presently|now)\s+"
    r"(?:(?:working|work|employed|interning)(?:\s+as\s+(?:an?\s+)?[\w\-/ ]{1,40}?)?"
    r"|(?:an?\s+)?[\w\-/ ]{1,40}?)\s+(?:at|for|with)"
    r"|\bmy\s+current\s+(?:employer|company|role|job|position|internship)\s+(?:is\s+)?(?:at\s+|with\s+)?)"
    r"\s*(?:the\s+)?(?P<org>[A-Z][\w&.\-]*(?:\s+(?:[A-Z0-9][\w&.\-]*|of|for|and|&))*)")

#: A lead-in about a job wanted, not held.
NOT_A_JOB = re.compile(r"\b(looking|seeking|applying|apply|interested|excited|hoping|hope|eager|keen|aiming)\b", re.I)

MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")

# ------------------------------------------------------ education start / end
#: Labels an education entry uses for its dates. Greenhouse repeats "Start
#: date month/year" and "End date month/year" in its employment block, and
#: Workday uses "From" / "To" for jobs too, so a bare label counts only in
#: the education section: school / degree labels open it, company / job
#: title labels open the job section. "Education: From" names its own section.
EDU_START_LABELS = {"start date month", "start date year", "start month", "start year", "from"}
EDU_END_LABELS = {"end date month", "end date year", "end month", "end year", "to",
                  "to (actual or expected)", "to (expected)"}
EDU_PREFIX = re.compile(r"^(education|academic history|academics)\s*[:\-–—]\s*", re.I)
JOB_PREFIX = re.compile(r"^(work experience|employment(?: history)?|work history|experience)\s*[:\-–—]\s*",
                        re.I)
JOB_SECTION_LABELS = ("company name", "company", "title", "job title", "employer", "employer name",
                      "position title")
#: A question about the degree start that names the school: "Start date at
#: current school:", "Degree start date", "When did you start your degree?".
_SCHOOL_WORD = r"(school|university|college|degree|program|programme|studies|education)"
EDU_START_Q = re.compile(
    rf"\b(start|began|begin|enrol+(?:ed|ment)?|matriculat\w*)\w*(\s+(date|year|month|term))?"
    rf"\s+(at|of|in|for)\s+(your\s+)?(current\s+|the\s+)?{_SCHOOL_WORD}\b"
    rf"|\b{_SCHOOL_WORD}\s+(start|begin|enrol+ment)"
    rf"|\b(when|what year|which year) did you (start|begin|enrol+)\b[^?]{{0,30}}\b{_SCHOOL_WORD}\b"
    rf"|\byear (you )?(started|began|entered|enrol+ed)\b[^?]{{0,20}}\b{_SCHOOL_WORD}\b", re.I)
#: ...but not a question about the job's start or the graduation.
NOT_EDU_START = re.compile(r"earliest|availab|internship|position|role\b|job\b|employ|work|graduat|expect", re.I)
#: The field naming an education entry's school, and a school that is not the
#: degree in answers.yml (a high school): that entry's dates are not judged.
SCHOOL_NAME_LABEL = re.compile(
    r"^(school|university|college|institution)( or university| name|/university)?:?$"
    r"|^name of (school|institution):?$|^high school( name)?:?$", re.I)
OTHER_SCHOOL = re.compile(r"high school|secondary school|sixth form", re.I)
#: The months a term name can start in ("Fall 2023").
SEASON_MONTHS = {"spring": {1, 2, 3, 4}, "summer": {5, 6, 7}, "fall": {8, 9, 10}, "autumn": {8, 9, 10},
                 "winter": {12, 1, 2}}


# ------------------------------------------------------------------- helpers

def _value(field: dict) -> str:
    v = field.get("value")
    if isinstance(v, list):
        v = " / ".join(str(x) for x in v)
    return re.sub(r"\s+", " ", str(v if v is not None else "")).strip()


def _label(field: dict) -> str:
    return re.sub(r"\s+", " ", str(field.get("label") or "")).strip()


def _yes(v: str) -> bool:
    return bool(re.match(r"(yes|true|i am|i do|i will|i have)\b(?! not)", v, re.I))


def _no(v: str) -> bool:
    return bool(re.match(r"(no|false|i am not|i'm not|i do not|i don't|i will not|i won't|i have not)\b", v, re.I))


def _yn(b: bool) -> str:
    return "Yes" if b else "No"


def _truthy(v) -> bool:
    """A YAML value that may be a bool or a "Yes"/"No" string."""
    if isinstance(v, bool):
        return v
    return _yes(str(v or ""))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _url_key(url: str) -> str:
    """linkedin.com/in/handle, from any spelling of the URL."""
    u = re.sub(r"^https?://", "", (url or "").strip().lower())
    return re.sub(r"^www\.", "", u).rstrip("/")


def _wa(cc: str) -> dict | None:
    try:
        return P.work_auth(cc)
    except P.ProfileError:
        return None


def _visa_status(cc: str) -> str:
    return str((_wa(cc) or {}).get("visa_status") or "").strip()


def _needs_sponsor(wa: dict) -> bool:
    return bool(wa.get("require_sponsorship_now") or wa.get("require_sponsorship_future"))


def _collapsed(wa: dict) -> bool:
    """The answer to one question covering "now or in the future"."""
    v = wa.get("collapsed_now_or_future")
    return _needs_sponsor(wa) if v is None or v == "" else _truthy(v)


def _tokens(text: str) -> set[str]:
    return {_norm(m.group(0)) for m in VISA_TOKENS.finditer(text or "")}


def _named_countries(low: str) -> list[str]:
    return [cc for cc, rx in COUNTRY_WORDS.items() if rx.search(low)]


def _names_other_place(label: str) -> bool:
    """Does the question name a place that is none of the supported countries?"""
    for rx in NAMED_PLACE:
        for m in rx.finditer(label):
            place = m.group("place")
            if place.split()[0].strip(".").lower() in NOT_A_PLACE:
                continue
            if not (_named_countries(place.lower()) or place.upper() in COUNTRY_WORDS):
                return True
    return False


def _target_country(label: str, form_cc: str) -> str | None:
    """Whose answers a question takes: the form's country, or another country
    the question names ("authorized to work in the United States?" on a UK
    form) when the profile has answers for it. None when it names only a
    country the profile has no answers for: such a question is not judged."""
    named = _named_countries(label.lower())
    if not named:
        return None if _names_other_place(label) else form_cc
    if form_cc in named:
        return form_cc
    for cc in named:
        if _wa(cc) is not None:
            return cc
    return None


def _holds_now(rx: re.Pattern) -> bool:
    """Does any of the profile's visa_status texts say the candidate holds this now?"""
    for cc in P.countries():
        s = _visa_status(cc)
        if s and rx.search(s) and not OPT_LATER.search(s):
            return True
    return False


_MONTH_NAME = (r"(january|february|march|april|may|june|july|august|september|sept|october"
               r"|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\.?")


def _month(v: str) -> int | None:
    """Month number from a bare "September" / "Sep" / "09", or from a month
    next to a year ("September 2030", "2030-09", "09/2030"). Anything else (a
    "may" in a sentence) is no month at all."""
    s = (v or "").strip().lower()
    m = (re.fullmatch(_MONTH_NAME, s) or re.search(rf"\b{_MONTH_NAME},?\s+(?:19|20)\d\d\b", s))
    if m:
        return MONTHS.index(m.group(1)[:3]) + 1
    m = (re.fullmatch(r"(0?[1-9]|1[0-2])", s) or re.search(r"\b(?:19|20)\d\d[-/](0?[1-9]|1[0-2])\b", s)
         or re.search(r"\b(0?[1-9]|1[0-2])[-/](?:19|20)\d\d\b", s))
    return int(m.group(1)) if m else None


def _graduation(profile: str | None) -> tuple[str | None, int | None, str]:
    """(year, month number, text) of the profile's expected_graduation."""
    if not profile:
        return None, None, ""
    text = str(P.application_profile(profile).get("expected_graduation") or "")
    y = re.search(r"\b(19|20)\d\d\b", text)
    return (y.group(0) if y else None), _month(text), text


def _education_start() -> tuple[int | None, str | None, str]:
    """(month number, year, text) of answers.yml education.start_month / start_year."""
    month, year = P.education_start()
    y = re.search(r"\b(19|20)\d\d\b", year)
    return _month(month), (y.group(0) if y else None), " ".join(x for x in (month, year) if x)


def _date_conflict(v: str, want_month: int | None, want_year: str | None, first: bool,
                   core: str = "") -> bool:
    """Does a date value contradict (want_month, want_year)? The value may be
    a month ("September", "Sep", "09"), a year, both, or a term ("Fall 2023").
    `first`: judge the first year in the value (a start), else the last (an
    end). A field labelled "... year" / "... month" must hold one."""
    years = re.findall(r"\b(?:19|20)\d\d\b", v)
    if core.endswith("year") and want_year and not years:
        return True
    if core.endswith("month") and want_month and _month(v) is None:
        return True
    if years and want_year and (years[0] if first else years[-1]) != want_year:
        return True
    month = _month(v)
    if month and want_month:
        return month != want_month
    season = re.search(r"\b(spring|summer|fall|autumn|winter)\b", v, re.I)
    return bool(season and want_month and want_month not in SEASON_MONTHS[season.group(1).lower()])


def _employer_ok(org: str, allowed: list[str]) -> bool:
    o = _norm(re.sub(r"^the\s+", "", org, flags=re.I))
    return bool(o) and any(a and (o in a or a in o) for a in allowed)


def _employer_note(current: str) -> str:
    return f"preferences.current_company is '{current}'" if current else \
        "preferences.current_company is empty (not currently employed)"


# -------------------------------------------------------- work authorization

def _work_auth(label: str, low: str, v: str, form_cc: str, add) -> None:
    """One yes/no work-authorization question, judged against
    answers.yml work_authorization.<country>."""
    yes, no = _yes(v), _no(v)
    if not (yes or no):
        return
    target = _target_country(label, form_cc)
    wa = _wa(target) if target else None
    if wa is None:
        return
    src = f"work_authorization.{target}"
    citizen, pr = bool(wa.get("citizen")), bool(wa.get("permanent_resident"))
    auth_terms = (UNRESTRICTED.search(low) or REQUIRES_SPONSOR.search(low) or AUTH_TO_WORK.search(low)
                  or RIGHT_TO_WORK.search(low) or DOES_NOT_REQUIRE.search(low))

    # 1. "Are you a <country> citizen / permanent resident / U.S. person?"
    if CITIZEN_TERMS.search(low) and (not auth_terms or ARE_YOU_A.search(low)):
        ok_yes = bool((ASKS_CITIZEN.search(low) and citizen) or (ASKS_PR.search(low) and pr)
                      or (ASKS_US_PERSON.search(low) and (citizen or pr)))
        if DOES_NOT_REQUIRE.search(low):
            ok_yes = ok_yes and not _needs_sponsor(wa)
        if yes and not ok_yes:
            add("BLOCK", label, f"answered Yes -> {src}: citizen {_yn(citizen)}, "
                                f"permanent resident {_yn(pr)}, so: No")
        elif no and ok_yes and target in _named_countries(low):
            add("BLOCK", label, f"answered No -> {src}: citizen {_yn(citizen)}, "
                                f"permanent resident {_yn(pr)}, so: Yes")
        return

    # 2. Authorized for any employer / without sponsorship / without restriction.
    if UNRESTRICTED.search(low):
        want = bool(wa.get("authorized_any_employer"))
        if want != yes:
            add("BLOCK", label, f"answered {_yn(yes)} -> {src} authorized_any_employer is {_yn(want)}")
        return
    if PERMANENT_BASIS.search(low):
        want = bool(wa.get("authorized_any_employer") or citizen or pr)
        if want != yes:
            add("BLOCK", label, f"answered {_yn(yes)} -> {src}: authorized on a permanent basis: {_yn(want)}")
        return

    # 3. Sponsorship. "...and do not require sponsorship?" is the inverse question.
    if DOES_NOT_REQUIRE.search(low) and re.search(r"sponsor|visa", low):
        want = not _collapsed(wa)
        if want != yes:
            add("BLOCK", label, f"answered {_yn(yes)} -> {src} collapsed_now_or_future is "
                                f"{_yn(_collapsed(wa))}, so: {_yn(want)}")
        return
    if REQUIRES_SPONSOR.search(low):
        now_only = SPONSOR_NOW_ONLY.search(low) and not SPONSOR_FUTURE.search(low)
        future_only = SPONSOR_FUTURE.search(low) and not SPONSOR_NOW.search(low)
        if now_only:
            want, why = bool(wa.get("require_sponsorship_now")), "require_sponsorship_now"
        elif future_only:
            want, why = bool(wa.get("require_sponsorship_future")), "require_sponsorship_future"
        else:  # "now or in the future", or a plain "do you require sponsorship?"
            want, why = _collapsed(wa), "collapsed_now_or_future"
        if want != yes:
            add("BLOCK", label, f"answered {_yn(yes)} -> {src} {why} is {_yn(want)}")
        return

    # 4. Plain "are you authorized / eligible / do you have the right to work?"
    if (AUTH_TO_WORK.search(low) or RIGHT_TO_WORK.search(low)) and not re.search(r"sponsor", low):
        want = bool(wa.get("authorized_to_work"))
        if want != yes:
            add("BLOCK", label, f"answered {_yn(yes)} -> {src} authorized_to_work is {_yn(want)}")
        return

    # 5. "Do you hold an active security clearance?"
    if CLEARANCE.search(low) and not CLEARANCE_ELIGIBILITY.search(low):
        want = bool(wa.get("security_clearance"))
        if want != yes:
            add("BLOCK", label, f"answered {_yn(yes)} -> {src} security_clearance is {_yn(want)}")


def _visa_status_text(label: str, low: str, v: str, form_cc: str, add) -> None:
    """A free-text visa / immigration / citizenship status answer: never
    another country's status, never a sponsorship need the profile does not
    have (or the reverse), never a citizenship it does not hold."""
    if not (VISA_STATUS_Q.search(low) or CITIZEN_TERMS.search(low)):
        return
    if re.fullmatch(r"(yes|no|true|false|y|n)\b.{0,3}", v, re.I) or (_no(v) and len(v) < 40):
        return  # a yes/no answer: _work_auth's
    target = _target_country(label, form_cc) or form_cc
    wa = _wa(target)
    if wa is None:
        return
    mine = _visa_status(target)
    for cc in P.countries():
        other = _visa_status(cc)
        if cc == target or not other or _norm(other) == _norm(mine):
            continue
        if _norm(other) in _norm(v):
            add("BLOCK", label, f"'{v[:60]}' is the {cc} visa_status -> a {target} form takes '{mine}'")
            return
        foreign = _tokens(other) - _tokens(mine)
        hit = next((m.group(0) for m in VISA_TOKENS.finditer(v) if _norm(m.group(0)) in foreign), None)
        if hit:
            add("BLOCK", label, f"'{hit}' belongs to the {cc} status (work_authorization.{cc}.visa_status) "
                                f"-> a {target} form takes '{mine}'")
            return
    if _needs_sponsor(wa) and SAYS_NO_SPONSOR.search(v):
        add("BLOCK", label, f"says no sponsorship is needed -> work_authorization.{target} needs it: '{mine}'")
    elif not _needs_sponsor(wa) and SAYS_NEEDS_SPONSOR.search(v) and not SAYS_NO_SPONSOR.search(v):
        add("BLOCK", label, f"says sponsorship is needed -> work_authorization.{target} needs none: '{mine}'")
    for cc, rx in CLAIMS_CITIZEN.items():
        m = rx.search(v)
        if not m or re.search(r"\b(not|non)\b[^.;]{0,6}$", v[:m.start()], re.I):
            continue
        cwa = _wa(cc)
        if cwa is not None and not cwa.get("citizen"):
            add("BLOCK", label, f"claims {cc} citizenship -> work_authorization.{cc} citizen is No")


# ---------------------------------------------------------------------- lint

def lint(dump: dict, profile: str | None = None, country: str | None = None) -> list[tuple[str, str, str]]:
    """[(level, label, message)] for one form dump. level is BLOCK or WARN.

    `profile` is the slice row's `application_profile` (a key of search.yml
    application_profiles); `country` is its `work_country` (a key of
    search.yml countries; default the first one listed)."""
    form_cc = (country or next(iter(P.countries()), "US")).upper()
    out: list[tuple[str, str, str]] = []

    def add(level: str, label: str, msg: str) -> None:
        out.append((level, label[:90], msg))

    for err in dump.get("errors") or []:
        e = str(err)
        if re.search(r"required|invalid|must|error|correct|please (enter|select|fill|provide)|can't be blank", e, re.I):
            add("BLOCK", "form", f"the page shows a validation error: {e[:140]}")
        else:
            add("WARN", "form", f"message on the page: {e[:140]}")

    ident = P.identity()
    first, last, preferred = P.first_name(), P.last_name(), P.preferred_name()
    middle = str(ident.get("middle_name") or "")
    full_names = {n for n in (P.full_name(), ident.get("legal_full_name")) if n}
    emails = {e.lower() for e in P.emails()}
    linkedin, github = _url_key(ident.get("linkedin", "")), _url_key(ident.get("github", ""))
    edu = P.education()
    fields_of_study = [str(x) for x in (edu.get("field_of_study_fallbacks") or []) if x] \
        or [str(x) for x in (edu.get("major"), edu.get("major_second")) if x]
    enrolled = edu.get("currently_enrolled")
    current = P.current_company()
    occupation = str(P.preferences().get("current_occupation") or "")
    allowed_current = [_norm(x) for x in (current, edu.get("school")) if x]
    opt_now = _holds_now(re.compile(r"\b(opt|cpt)\b", re.I))
    ead_now = _holds_now(re.compile(r"\bead\b|employment authori[sz]ation", re.I))
    grad_year, grad_month, grad_text = _graduation(profile)
    returning = P.application_profile(profile).get("returning_to_school") if profile else None
    start_month, start_year, start_text = _education_start()
    high_school = _norm(str(edu.get("high_school") or ""))

    section = None
    other_school = False  # the current education entry is not the degree (a high school)
    for f in dump.get("fields") or []:
        label, v, kind = _label(f), _value(f), f.get("kind")
        low = label.lower()
        hidden = bool(KNOWN_HIDDEN.search(label))

        # Which block of the form this field sits in ("Education: From" says so itself).
        core = low
        if (m := EDU_PREFIX.match(low)) is not None:
            section, core = "edu", low[m.end():].strip()
        elif (m := JOB_PREFIX.match(low)) is not None:
            section, core = "job", low[m.end():].strip()
        if core in ("school", "degree", "discipline", "field of study", "university") or "school" in core and kind != "file":
            if section != "edu":
                other_school = False
            section = "edu"
            if v and SCHOOL_NAME_LABEL.match(core):
                other_school = bool(core.startswith("high school") or OTHER_SCHOOL.search(v)
                                    or (high_school and _norm(v) == high_school))
        elif core in JOB_SECTION_LABELS:
            section = "job"

        if f.get("invalid") and not hidden:
            add("BLOCK", label, f"the portal marks this field invalid (value '{v[:60]}')")
        if f.get("required") and not v and kind != "search" and not hidden:
            add("BLOCK", label, "required and empty")
        if not v:
            continue

        # identity (answers.yml identity)
        if low in ("first name", "legal first name") and v != first:
            add("BLOCK", label, f"'{v}' -> must be '{first}'" + (" (the middle name has its own field)" if middle else ""))
        elif low in ("preferred first name", "preferred name") and v != preferred:
            add("BLOCK", label, f"'{v}' -> must be '{preferred}'")
        elif low in ("middle name", "legal middle name") and v != middle:
            add("BLOCK", label, f"'{v}' -> must be '{middle}'" if middle
                else f"'{v}' -> answers.yml has no middle name: leave it empty")
        elif low in ("last name", "legal last name", "surname", "family name") and v != last:
            add("BLOCK", label, f"'{v}' -> must be '{last}'")
        elif low in ("name", "full name", "legal name", "legal full name") and v not in full_names:
            add("WARN", label, f"'{v}' -> answers.yml says '{P.full_name()}'")
        if (kind == "email" or low in ("email", "email address")) and v.lower() not in emails:
            add("BLOCK", label, f"'{v}' is not one of the candidate's addresses (answers.yml identity)")
        # A label naming other sites too ("Personal Site / LinkedIn / Github / X")
        # takes any of the candidate's links; only a LinkedIn-only field must hold LinkedIn.
        linkedin_only = "linkedin" in low and not re.search(r"github|website|personal|portfolio|site|twitter|\bx\b", low)
        if linkedin_only and kind != "file" and not (_yes(v) or _no(v)):
            if linkedin and linkedin not in _url_key(v):
                add("BLOCK", label, f"'{v[:60]}' -> must be {ident.get('linkedin')}")
            elif not linkedin and "linkedin.com" in v.lower():
                add("BLOCK", label, f"'{v[:60]}' -> answers.yml has no identity.linkedin: leave it empty")
        if low.startswith("github") and "linkedin" not in low:
            if github and github not in _url_key(v):
                add("BLOCK", label, f"'{v[:60]}' -> must be {ident.get('github')}")
            elif not github and "github.com" in v.lower():
                add("BLOCK", label, f"'{v[:60]}' -> answers.yml has no identity.github: leave it empty")

        # work authorization (answers.yml work_authorization.<country>)
        _work_auth(label, low, v, form_cc, add)
        _visa_status_text(label, low, v, form_cc, add)

        # student status (answers.yml education; search.yml application_profiles)
        if STILL_STUDENT.search(low) and enrolled is not None and (_yes(v) or _no(v)) \
                and bool(enrolled) != _yes(v):
            add("BLOCK", label, f"answered {_yn(_yes(v))} -> education.currently_enrolled is {_yn(bool(enrolled))}")
        if RETURNING.search(low) and returning is not None and (_yes(v) or _no(v)) \
                and _truthy(returning) != _yes(v):
            add("BLOCK", label, f"answered {_yn(_yes(v))} -> the {profile} profile's returning_to_school "
                                f"is {_yn(_truthy(returning))}")

        # education
        if FIELD_OF_STUDY.match(low):
            if v.lower() in ("other", "other (please specify)", "n/a"):
                add("BLOCK", label, f"'Other' -> pick the first of {fields_of_study} that the list offers")
            elif fields_of_study and not any(_norm(x) in _norm(v) or _norm(v) in _norm(x) for x in fields_of_study):
                add("WARN", label, f"'{v[:60]}' is none of answers.yml's fields of study {fields_of_study}")
        # Degree start: the same for every profile (answers.yml education.start_*).
        edu_entry = section == "edu" and not other_school
        if (start_year or start_month) and kind != "file" and (
                (edu_entry and core in EDU_START_LABELS)
                or (EDU_START_Q.search(core) and not NOT_EDU_START.search(core))):
            if _date_conflict(v, start_month, start_year, first=True, core=core):
                add("BLOCK", label, f"'{v[:40]}' -> the degree started {start_text} (answers.yml "
                                    "education.start_month / start_year); only the end date changes with the profile")
        # Degree end: the row's profile graduation (search.yml expected_graduation).
        if (grad_year or grad_month) and edu_entry and core in EDU_END_LABELS and kind != "file":
            if _date_conflict(v, grad_month, grad_year, first=False, core=core):
                add("BLOCK", label, f"'{v}' -> {profile} says {grad_text}")
        if grad_year and re.search(r"graduat", low) and "high school" not in low and kind != "file":
            years = set(re.findall(r"\b(?:19|20)\d\d\b", v))
            if years and (grad_year not in years or (grad_month and _month(v) not in (None, grad_month))):
                add("BLOCK", label, f"'{v[:40]}' -> {profile} graduates {grad_text}")

        # current employer (answers.yml preferences.current_company; empty = not employed)
        if CURRENT_EMPLOYER_FIELD.search(low) and kind != "file" and not (
                NOT_EMPLOYED_VALUE.match(v) or _employer_ok(v, allowed_current)
                or (occupation and _norm(v) == _norm(occupation))):
            add("BLOCK", label, f"'{v[:60]}' -> {_employer_note(current)}")
        if CURRENTLY_EMPLOYED_Q.search(low) and (_yes(v) or _no(v)) and _yes(v) != bool(current):
            add("BLOCK", label, f"answered {_yn(_yes(v))} -> {_employer_note(current)}")
        for m in CURRENT_CLAIM.finditer(v):
            org = m.group("org").rstrip(".,;:)")
            if NOT_A_JOB.search(v[m.start():m.start("org")]):
                continue  # "I am currently looking for a role at X"
            if not _employer_ok(org, allowed_current):
                add("BLOCK", label, f"calls '{org}' current -> {_employer_note(current)}")
                break

        # free text and every other value
        if not opt_now and ON_OPT.search(v):
            add("BLOCK", label, "says the candidate is on OPT/CPT now -> no visa_status in answers.yml says so; "
                                f"use '{_visa_status(form_cc)}'")
        if not ead_now and HOLDS_EAD.search(v):
            add("BLOCK", label, "says the candidate holds an EAD -> no visa_status in answers.yml says so")
        if PLACEHOLDER.search(v):
            add("BLOCK", label, f"placeholder text left in: '{PLACEHOLDER.search(v).group(0)}'")
    return out


def main(argv: list[str] | None = None) -> int:
    try:
        profiles = sorted(P.application_profiles())
        countries = list(P.countries())
    except P.ProfileError as exc:
        print(f"BLOCK form: the profile is unreadable: {exc}")
        return 1
    default_cc = countries[0] if countries else "US"
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("answers", type=Path, help="<pdf>-answers.json written by form_dump.js")
    ap.add_argument("--profile", choices=profiles, help="the slice row's application_profile")
    ap.add_argument("--country", choices=countries, default=default_cc, type=str.upper,
                    help=f"the slice row's work_country (default {default_cc})")
    args = ap.parse_args(argv)
    try:
        dump = json.loads(args.answers.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"BLOCK form: cannot read {args.answers}: {exc}")
        return 1
    try:
        issues = lint(dump, args.profile, args.country)
    except P.ProfileError as exc:
        print(f"BLOCK form: the profile is unreadable: {exc}")
        return 1
    for level, label, msg in issues:
        print(f"{level} {label}: {msg}")
    blocks = sum(1 for level, _, _ in issues if level == "BLOCK")
    print(f"{'FAIL' if blocks else 'OK'}: {blocks} block(s), {len(issues) - blocks} warning(s)")
    return 1 if blocks else 0


if __name__ == "__main__":
    sys.exit(main())
