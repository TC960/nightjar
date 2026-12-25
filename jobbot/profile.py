"""The one place the pipeline learns who it is applying for.

Everything personal lives in ``profile/`` (gitignored):

- ``answers.yml``: every fact a form can ask about (identity, education,
  work authorization per country, demographics, preferences).
- ``search.yml``: which countries / job types / roles to look for, and the
  application profiles (graduation date, start date, resume per kind of job).
- ``candidate_profile.md``: the brief the ranker scores jobs against.
- ``free_text_answers.md``: long answers you approved, pasted verbatim.
- ``resumes/``: the PDFs agents upload. Never created or edited by code.
- ``skills_pool.yml`` / ``skills_core.yml``: optional, for resume keyword tailoring.

``profile.example/`` holds a fictional person with the same layout. Code never
reads the example unless ``PROFILE_DIR`` points at it (the test suite does).
Nothing in ``jobbot/`` may hard-code a fact about a person: read it here.
"""
from __future__ import annotations

import functools
import os
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = ROOT / "profile.example"
DEFAULT_DIR = ROOT / "profile"

#: Countries the location classifier understands. Adding one means adding its
#: location markers in config.py and a work_authorization block.
SUPPORTED_COUNTRIES = ("US", "UK")
JOB_TYPES = ("newgrad", "internship")


class ProfileError(RuntimeError):
    """The profile is missing or does not say something the pipeline needs."""


def _under_test_runner() -> bool:
    return "unittest" in sys.modules and any(
        "unittest" in a or "pytest" in a for a in sys.argv[:2]) or "pytest" in sys.modules


def profile_dir() -> Path:
    """PROFILE_DIR if set; the fictional example under a test runner (so a
    test can never read, or leak, a real profile); else ./profile."""
    env = os.environ.get("PROFILE_DIR")
    if env:
        return Path(env).expanduser().resolve()
    return EXAMPLE_DIR if _under_test_runner() else DEFAULT_DIR


def is_example() -> bool:
    """True when running on the fictional example. Never apply for real then."""
    return profile_dir().resolve() == EXAMPLE_DIR.resolve()


def path(name: str) -> Path:
    return profile_dir() / name


def _load_yaml(name: str) -> dict:
    p = path(name)
    if not p.exists():
        raise ProfileError(
            f"{p} is missing. Run onboarding (ONBOARDING.md) or copy profile.example/ to profile/.")
    data = yaml.safe_load(p.read_text()) or {}
    if not isinstance(data, dict):
        raise ProfileError(f"{p} must be a YAML mapping")
    return data


@functools.lru_cache(maxsize=None)
def _cached(name: str, key: str) -> dict:
    # `key` is the directory, so a test that switches PROFILE_DIR gets a fresh read.
    return _load_yaml(name)


def answers() -> dict:
    return _cached("answers.yml", str(profile_dir()))


def search() -> dict:
    return _cached("search.yml", str(profile_dir()))


def reload() -> None:
    """Forget cached files (tests, or after onboarding rewrote them)."""
    _cached.cache_clear()


# ---------------------------------------------------------------- identity

def identity() -> dict:
    return answers().get("identity") or {}


def full_name() -> str:
    i = identity()
    return i.get("full_name") or " ".join(
        p for p in (i.get("first_name"), i.get("middle_name"), i.get("last_name")) if p)


def first_name() -> str:
    return identity().get("first_name", "")


def last_name() -> str:
    return identity().get("last_name", "")


def preferred_name() -> str:
    return identity().get("preferred_name") or first_name()


def emails() -> list[str]:
    """Addresses an application may use: the primary first."""
    i = identity()
    return [e for e in (i.get("email"), i.get("email_edu")) if e]


def education() -> dict:
    return answers().get("education") or {}


def education_start() -> tuple[str, str]:
    """(month, year) the degree started, as answers.yml education.start_month
    and start_year spell them ("August", "2024"); "" for what is unset.

    Forms ask it as "From" / "Start date" on the education entry. It is the
    same for every application profile: only the END date changes with one.
    Without it a worker guesses, and real forms went in with the wrong year."""
    e = education()
    return str(e.get("start_month") or "").strip(), str(e.get("start_year") or "").strip()


def preferences() -> dict:
    return answers().get("preferences") or {}


def current_company() -> str:
    """Where they work now; empty when not employed. Forms must not call a
    past employer current."""
    return (preferences().get("current_company") or "").strip()


# ------------------------------------------------------- work authorization

def countries() -> dict[str, dict]:
    """{country: {"job_types": [...], "role_domains": [...]}} from search.yml."""
    raw = search().get("countries") or {"US": {}}
    out = {}
    for cc, spec in raw.items():
        cc = str(cc).upper()
        if cc not in SUPPORTED_COUNTRIES:
            raise ProfileError(f"search.yml country {cc!r}: supported are {', '.join(SUPPORTED_COUNTRIES)}")
        spec = spec or {}
        out[cc] = {
            "job_types": [str(t) for t in spec.get("job_types", JOB_TYPES)],
            "role_domains": [str(d) for d in spec.get("role_domains", ())],
        }
    return out


def work_auth(country: str) -> dict:
    wa = (answers().get("work_authorization") or {}).get(country.upper())
    if wa is None:
        raise ProfileError(f"answers.yml has no work_authorization.{country.upper()} block")
    return wa


def needs_sponsorship(country: str) -> bool:
    """Would an employer in this country have to sponsor a visa, now or later?"""
    wa = work_auth(country)
    return bool(wa.get("require_sponsorship_now") or wa.get("require_sponsorship_future"))


def authorized_any_employer(country: str) -> bool:
    return bool(work_auth(country).get("authorized_any_employer"))


def _resolve(value: str) -> Path:
    """A path from search.yml: absolute as is; "profile/..." from the repo
    root; anything else from the profile folder ("resumes/resume.pdf")."""
    p = Path(value).expanduser()
    if p.is_absolute():
        return p
    if p.parts and p.parts[0] == "profile":
        return ROOT / p
    return profile_dir() / p


# --------------------------------------------------- application profiles

def application_profiles() -> dict[str, dict]:
    """{name: {expected_graduation, returning_to_school, start_date, resume_pdf}}."""
    profs = search().get("application_profiles") or {}
    if not profs:
        raise ProfileError("search.yml has no application_profiles")
    out = {}
    for name, spec in profs.items():
        spec = dict(spec or {})
        resume = spec.get("resume_pdf")
        if resume:
            spec["resume_pdf"] = str(_resolve(resume))
        out[str(name)] = spec
    return out


def application_profile(name: str) -> dict:
    profs = application_profiles()
    if name not in profs:
        raise ProfileError(f"search.yml application_profiles has no {name!r}")
    return profs[name]


def apply_profiles() -> list[str]:
    return [str(p) for p in search().get("apply_profiles") or application_profiles()]


def further_education(profile_name: str) -> str:
    plans = (answers().get("extended") or {}).get("further_education_plans") or {}
    return plans.get(profile_name, "")


def limits() -> dict:
    return search().get("limits") or {}


def limit(key: str, default):
    v = limits().get(key)
    return default if v is None else type(default)(v)


# ------------------------------------------------------------- free text

def candidate_profile_text() -> str:
    p = path("candidate_profile.md")
    return p.read_text() if p.exists() else ""


def free_text_path() -> Path:
    return path("free_text_answers.md")


def consent(name: str) -> bool | None:
    """The recorded decision for a consent question, or None: park, never guess."""
    v = (answers().get("consents") or {}).get(name)
    return v if isinstance(v, bool) else None


def document(name: str) -> Path | None:
    """A required document (search.yml `documents`), or None when not provided."""
    v = (search().get("documents") or {}).get(name)
    if not v:
        return None
    return _resolve(v)


def never_auto_answer() -> list[str]:
    return [str(x) for x in answers().get("never_auto_answer") or []]


# ------------------------------------------------------------------- check

#: answers.yml keys the pipeline cannot work without. Anything else missing
#: just parks the questions that need it. The degree start is here because a
#: form that asks it ("From", "Start date year") is otherwise filled by guess.
REQUIRED = ("identity.first_name", "identity.last_name", "identity.email",
            "education.school", "education.degree", "education.major",
            "education.start_month", "education.start_year")

_MONTH_NAMES = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _is_month(value) -> bool:
    s = str(value or "").strip().lower()
    return s[:3] in _MONTH_NAMES or (s.isdigit() and 1 <= int(s) <= 12)


def _year_in(text) -> int | None:
    m = re.search(r"\b(19|20)\d\d\b", str(text or ""))
    return int(m.group(0)) if m else None


def _get(d: dict, dotted: str):
    for part in dotted.split("."):
        if not isinstance(d, dict):
            return None
        d = d.get(part)
    return d


def problems() -> list[str]:
    """What is missing or inconsistent, in plain words. Empty means ready."""
    out = []
    try:
        a, cs, profs = answers(), countries(), application_profiles()
    except ProfileError as e:
        return [str(e)]
    out += [f"answers.yml: {k} is empty" for k in REQUIRED if not _get(a, k)]
    start_month, start_year = education_start()
    if start_month and not _is_month(start_month):
        out.append(f"answers.yml: education.start_month {start_month!r} is not a month (e.g. \"September\")")
    if start_year and not (start_year.isdigit() and len(start_year) == 4):
        out.append(f"answers.yml: education.start_year {start_year!r} is not a year (e.g. \"2023\")")
    for cc in cs:
        try:
            wa = work_auth(cc)
        except ProfileError as e:
            out.append(str(e))
            continue
        for k in ("authorized_to_work", "require_sponsorship_now", "require_sponsorship_future"):
            if not isinstance(wa.get(k), bool):
                out.append(f"answers.yml: work_authorization.{cc}.{k} must be true or false")
    for name in apply_profiles():
        if name not in profs:
            out.append(f"search.yml: apply_profiles names {name!r}, which application_profiles lacks")
            continue
        spec = profs[name]
        if not spec.get("expected_graduation"):
            out.append(f"search.yml: application_profiles.{name}.expected_graduation is empty")
        grad_year = _year_in(spec.get("expected_graduation"))
        if grad_year and start_year.isdigit() and grad_year < int(start_year):
            out.append(f"search.yml: application_profiles.{name}.expected_graduation "
                       f"({spec['expected_graduation']}) is before education.start_year ({start_year})")
        if spec.get("resume_pdf") and not Path(spec["resume_pdf"]).exists():
            out.append(f"search.yml: application_profiles.{name}.resume_pdf {spec['resume_pdf']} does not exist")
    wanted = {t for c in cs.values() for t in c["job_types"]}
    if "internship" in wanted and "internship" not in profs:
        out.append("search.yml: a country wants internships but there is no internship application profile")
    if "newgrad" in wanted and "full_time" not in profs:
        out.append("search.yml: a country wants new-grad roles but there is no full_time application profile")
    if not candidate_profile_text().strip():
        out.append("candidate_profile.md is missing or empty (the ranker scores jobs against it)")
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python -m jobbot.profile")
    ap.add_argument("command", choices=["check", "show"], nargs="?", default="check")
    args = ap.parse_args(argv)
    print(f"profile: {profile_dir()}{'  (the FICTIONAL example)' if is_example() else ''}")
    if args.command == "show":
        try:
            print(f"name: {full_name()} | emails: {', '.join(emails())}")
            for cc, spec in countries().items():
                print(f"{cc}: {', '.join(spec['job_types'])} in {', '.join(spec['role_domains'])}; "
                      f"needs sponsorship: {'yes' if needs_sponsorship(cc) else 'no'}")
            for name, spec in application_profiles().items():
                print(f"{name}: graduates {spec.get('expected_graduation')}, resume {spec.get('resume_pdf')}")
        except ProfileError as e:
            print(e)
            return 1
    found = problems()
    for p in found:
        print(f"  - {p}")
    print("ready" if not found else f"{len(found)} problem(s)")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
