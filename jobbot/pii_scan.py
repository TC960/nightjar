"""Refuse to publish your own facts.

Builds a list of terms from YOUR real profile (``profile/answers.yml``, plus
any extra terms you keep outside the repo) and searches every file git would
commit for them. Run it before every push, and before opening a pull request
from your fork:

    python -m jobbot.pii_scan                       # scans tracked + staged files
    python -m jobbot.pii_scan --extra ~/my-terms.txt   # employers, schools, people
    python -m jobbot.pii_scan --history             # every commit, not just HEAD

Exit 1 when anything matches. The example profile (``profile.example/``) is
fictional and is never a source of terms.

The extra-terms file is one term per line (``#`` comments allowed). Keep it
outside the repository: a list of your private facts is itself private.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# Answer values that are on every application and identify nobody.
_GENERIC = {
    "yes", "no", "true", "false", "none", "n/a", "na", "other", "male", "female",
    "decline", "prefer not to say", "i don't wish to answer", "united states",
    "united kingdom", "usa", "us", "uk", "remote", "hybrid", "onsite", "full-time",
    "full time", "internship", "linkedin", "bachelor's", "bachelor of science",
    "master's", "computer science", "data science", "english", "python",
    "not a veteran", "i am not a protected veteran", "asian", "white", "single",
}
_MIN_LEN = 4


# answers.yml keys whose values are form-label keywords ("university",
# "email"), not facts about you.
_SKIP_KEYS = ("matchers", "never_auto_answer")


def _strings(node):
    if isinstance(node, dict):
        for k, v in node.items():
            if not str(k).startswith(_SKIP_KEYS):
                yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)
    elif isinstance(node, str):
        yield node
    elif isinstance(node, int) and not isinstance(node, bool) and node >= 1000:
        yield str(node)  # SAT scores, postcodes, years are too generic below 1000


def terms_from_answers(path: Path) -> set[str]:
    """Distinctive values from an answers.yml: names, contacts, schools, employers."""
    data = yaml.safe_load(path.read_text()) or {}
    out: set[str] = set()
    ident = data.get("identity") or {}
    for key in ("first_name", "middle_name", "last_name", "preferred_name"):
        v = str(ident.get(key) or "").strip()
        if len(v) >= 3:
            out.add(v)
    for key in ("email", "email_edu"):
        v = str(ident.get(key) or "").strip()
        if "@" in v:
            out.add(v)
            out.add(v.split("@", 1)[0])
    phone = re.sub(r"\D", "", str(ident.get("phone") or ident.get("phone_digits") or ""))
    if len(phone) >= 7:
        out.add(phone[-7:])
    for s in _strings(data):
        s = s.strip()
        if len(s) < _MIN_LEN or s.lower() in _GENERIC or len(s) > 120:
            continue
        if re.fullmatch(r"(19|20)\d\d", s) or re.fullmatch(r"[a-z]+", s):
            continue  # a bare year or a lowercase word ("future") names nobody
        out.add(s)
    return out


def terms_from_file(path: Path) -> set[str]:
    out = set()
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line)
    return out


def _pattern(term: str) -> re.Pattern:
    body = re.escape(term)
    # Whole words for word-like terms, so "Ana" does not hit "banana".
    if re.match(r"\w", term):
        body = r"(?<!\w)" + body
    if re.search(r"\w$", term):
        body = body + r"(?!\w)"
    return re.compile(body, re.IGNORECASE)


def _files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                         cwd=ROOT, capture_output=True, text=True, check=True).stdout
    # profile.example/ is scanned too: it must stay fictional.
    return [f for f in out.splitlines() if f]


def scan_text(text: str, patterns: dict[str, re.Pattern]) -> list[tuple[int, str, str]]:
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        for term, pat in patterns.items():
            if pat.search(line):
                hits.append((n, term, line.strip()[:160]))
    return hits


def scan_tree(patterns: dict[str, re.Pattern]) -> list[tuple[str, int, str, str]]:
    hits = []
    for rel in _files():
        p = ROOT / rel
        try:
            text = p.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        hits += [(rel, n, t, line) for n, t, line in scan_text(text, patterns)]
    return hits


def scan_history(patterns: dict[str, re.Pattern]) -> list[tuple[str, int, str, str]]:
    log = subprocess.run(["git", "log", "-p", "--all", "--format=commit %H%n%an <%ae>%n%B"],
                         cwd=ROOT, capture_output=True, text=True).stdout
    return [("<history>", n, t, line) for n, t, line in scan_text(log, patterns)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--profile-dir", default=os.environ.get("PROFILE_DIR", str(ROOT / "profile")),
                    help="folder holding YOUR real answers.yml (default: ./profile)")
    ap.add_argument("--extra", action="append", default=[],
                    help="file of extra private terms, one per line (repeatable)")
    ap.add_argument("--allow", action="append", default=[],
                    help="file of terms from your profile that are fine to publish (a city, say)")
    ap.add_argument("--history", action="store_true", help="also scan every commit")
    args = ap.parse_args(argv)

    terms: set[str] = set()
    answers = Path(args.profile_dir) / "answers.yml"
    if answers.exists():
        terms |= terms_from_answers(answers)
    else:
        print(f"no {answers}: scanning only --extra terms", file=sys.stderr)
    for extra in args.extra:
        terms |= terms_from_file(Path(extra).expanduser())
    allowed = set()
    for allow in args.allow:
        allowed |= {a.lower() for a in terms_from_file(Path(allow).expanduser())}
    terms = {t for t in terms if t.lower() not in allowed}
    if not terms:
        print("nothing to scan for: no profile and no --extra file", file=sys.stderr)
        return 2
    patterns = {t: _pattern(t) for t in sorted(terms)}

    hits = scan_tree(patterns)
    if args.history:
        hits += scan_history(patterns)
    for rel, n, term, line in hits:
        print(f"{rel}:{n}: private term #{sorted(terms).index(term)} | {line}")
    print(f"{'FAIL' if hits else 'OK'}: {len(hits)} hit(s) for {len(terms)} private term(s)",
          file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
