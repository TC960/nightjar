"""Work-experience text read back out of the resume a row uploads.

Some forms (Workday's "Role Description", any per-job description box) must
never be left blank, and answers.yml has no per-role descriptions. The resume
is the source: take the bullets for that role from the row's `resume_pdf`,
verbatim.

Reading the uploaded PDF, not the .tex, keeps the form and the resume
identical, including for keyword-tailored rebuilds (they change only Skills).

Expected layout (plain `pdftotext`): an experience heading ("Work
Experience", "Experience", ...), then per role a header line
"<Title> — <Company, City>", a date line "Mon YYYY - Mon YYYY" (or
"- Present") before or after it, and "•" bullets.

    python -m jobbot.resume_text roles <resume_pdf>            # every role, JSON, in
                                                               # answers.yml experience_priority order
    python -m jobbot.resume_text role <resume_pdf> "Acme"      # one description, plain text
"""
from __future__ import annotations

import json
import re
import subprocess
import sys

_DATES = re.compile(
    r"^(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4}\s*[-–]\s*"
    r"((Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4}|Present)$"
)
_BULLET = "•"
#: Headings that start the roles, and headings that end them.
_EXPERIENCE_HEADINGS = ("Work Experience", "Experience", "Professional Experience",
                        "Research Experience", "Relevant Experience", "Employment",
                        "Employment History")
_OTHER_HEADINGS = ("Projects", "Achievements and Activities", "Achievements", "Activities",
                   "Skills", "Technical Skills", "Education", "Publications", "Awards",
                   "Honors", "Leadership", "Certifications", "Volunteering", "Interests")


def pdf_text(pdf: str) -> str:
    """Plain (not -layout) pdftotext output: one header per line, bullets wrapped."""
    return subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True,
                          check=True).stdout


def parse_roles(text: str) -> list[dict]:
    """Roles between the experience heading and the next section, in resume order.

    Each: title, company (the rest of the header after the dash), dates,
    start / end as MM/YYYY for Workday's date boxes (end "" and current True
    for "Present"), and description -- the bullets, one per line, prefixed
    "• ", wrapped lines joined.
    """
    lines = [l.strip() for l in text.splitlines()]
    start = next((i + 1 for i, l in enumerate(lines) if l in _EXPERIENCE_HEADINGS), None)
    if start is None:
        return []
    roles: list[dict] = []
    pending_dates = ""
    for line in lines[start:]:
        if line in _OTHER_HEADINGS:
            break
        if line in _EXPERIENCE_HEADINGS:  # a second experience section: keep going
            continue
        if not line:
            continue
        if _DATES.match(line):
            if roles and not roles[-1]["dates"]:
                roles[-1]["dates"] = line
            else:
                pending_dates = line
            continue
        if line.startswith(_BULLET):
            if roles:
                roles[-1]["bullets"].append(line.lstrip(_BULLET).strip())
            continue
        if " — " in line and (not roles or roles[-1]["bullets"]):
            title, _, company = line.partition(" — ")
            roles.append({"title": title.strip(), "company": company.strip(),
                          "dates": pending_dates, "bullets": []})
            pending_dates = ""
            continue
        if roles and roles[-1]["bullets"]:
            roles[-1]["bullets"][-1] += " " + line
    for r in roles:
        r["start"], r["end"], r["current"] = _mm_yyyy(r["dates"])
        r["description"] = "\n".join(f"{_BULLET} {b}" for b in r.pop("bullets"))
    return roles


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _mm_yyyy(dates: str) -> tuple[str, str, bool]:
    """"May 2026 - Aug 2026" -> ("05/2026", "08/2026", False); "Present" -> ("..", "", True)."""
    parts = [p.strip() for p in re.split(r"[-–]", dates) if p.strip()]

    def one(p: str) -> str:
        mon, _, year = p.partition(" ")
        n = _MONTHS.get(mon[:3].lower())
        return f"{n:02d}/{year}" if n and year.isdigit() else ""

    if len(parts) != 2:
        return "", "", False
    current = parts[1].lower() == "present"
    return one(parts[0]), ("" if current else one(parts[1])), current


def find_role(roles: list[dict], needle: str) -> dict | None:
    """First role whose company or title contains `needle` (case-insensitive)."""
    n = needle.lower()
    return next((r for r in roles if n in r["company"].lower() or n in r["title"].lower()), None)


def by_priority(roles: list[dict], priority: list[str]) -> list[dict]:
    """Roles in the candidate's order (answers.yml `preferences.experience_priority`).

    Each role takes the rank of the first priority entry its company or title
    contains; unlisted roles keep resume order after the listed ones.
    """
    def rank(r: dict) -> int:
        hay = f"{r['company']} {r['title']}".lower()
        return next((i for i, p in enumerate(priority) if p.lower() in hay), len(priority))

    return sorted(roles, key=rank)  # stable: ties keep resume order


def experience_priority() -> list[str]:
    """answers.yml `preferences.experience_priority` (company or title
    fragments, most important first), or [] if unset or unreadable."""
    try:
        from . import profile

        return [str(x) for x in profile.preferences().get("experience_priority") or []]
    except Exception:
        return []


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) >= 2 and argv[0] == "roles":
        roles = by_priority(parse_roles(pdf_text(argv[1])), experience_priority())
        print(json.dumps(roles, indent=2, ensure_ascii=False))
        return 0
    if len(argv) >= 3 and argv[0] == "role":
        role = find_role(parse_roles(pdf_text(argv[1])), argv[2])
        if role is None:
            print(f"no role matching {argv[2]!r} in {argv[1]}", file=sys.stderr)
            return 1
        print(role["description"])
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
