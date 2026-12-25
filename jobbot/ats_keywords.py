"""ATS keyword tailoring: front-load the posting's skills in the Skills section.

Only the keywords change, never projects or bullets. Design and rules:
docs/ats-keywords.md. In short:

1. Only skills in the reviewed pool (`profile/skills_pool.yml`, plus later
   approvals in `profile/skills_approved.yml`) can be written. A posting
   keyword outside the pool is reported, never added.
2. Only the Skills section of the .tex changes: items are reordered so the
   posting's skills come first, a pool skill the posting names but the
   section leaves out is added, and a skill the posting spells differently is
   written with the posting's spelling in parentheses. Core skills
   (`profile/skills_core.yml`) are never removed; with ATS_KEYWORDS_SWAP an
   optional skill the posting does not mention may make room for one it
   does. The builder asserts everything outside the section is
   byte-identical before compiling.
3. Built before apply from the .tex the row's application profile names
   (`resume_tailoring.sources` in search.yml; an internship base says the
   internship graduation date) and kept only if every hard gate passes: one
   page, no new Overfull \\hbox, no Skills list on more lines, every other
   line at the same position, same fonts, bottom margin no smaller
   (`jobbot/resume_gates.py`), identical to the base PDF's text outside
   Skills, and the profile's graduation date present. Recorded in a manifest
   the anti-fabrication invariant checks. Any failure keeps the base resume.

Off unless search.yml has `resume_tailoring: {enabled: true, ...}`.
Matching is deterministic (regexes over pool names and aliases); no model
writes anything here. Nothing in this module raises to its caller from the
top-level entry points: on any failure a row keeps its base resume.
"""
from __future__ import annotations

import datetime as _dt
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import profile as _profile

_REPO_ROOT = Path(__file__).resolve().parent.parent
#: Report-only vocabulary: generic, so it lives with the code.
VOCAB_PATH = Path(__file__).resolve().parent / "ats_vocabulary.yml"
#: Profile files, read at call time (a test may switch profiles).
POOL_FILE = "skills_pool.yml"
APPROVED_FILE = "skills_approved.yml"
#: Skills never removed from a tailored resume.
CORE_FILE = "skills_core.yml"
#: job_id -> description text, written at discovery (run_personal). Beside the
#: queue, not in it: the queue is hashed by an invariant and stays small.
DESCRIPTIONS_PATH = _REPO_ROOT / "data" / "job_descriptions.jsonl"
DESCRIPTIONS_KEEP_DAYS = 30
RESUMES_DIR = _REPO_ROOT / "out" / "resumes"
TAILORED_DIR = RESUMES_DIR / "tailored"
MANIFEST_NAME = "manifest.json"
RUN_MANIFEST_NAME = "ats_keywords.json"

#: Most pool skills added to one resume. The one-page ladder may use fewer.
MAX_ADDED = 8
#: A `context` term (R, C, Spark, Modal) only counts when it sits in a list
#: with another skill: nothing but separators between them ("Python, R",
#: "C/C++", "R and SQL"). "Series C" and "a modal dialog" do not count.
_LIST_GAP = re.compile(r"^[\s,/;&()|]*(?:(?:and|or|and/or|&)\b)?[\s,/;&()|]*$", re.I)
#: Parallel latexmk compiles.
WORKERS = 4


def _pool_file() -> Path:
    return _profile.path(POOL_FILE)


def _approved_file() -> Path:
    return _profile.path(APPROVED_FILE)


def _core_file() -> Path:
    return _profile.path(CORE_FILE)


def settings():
    """search.yml `resume_tailoring`, resolved (tailor.Settings)."""
    from .tailor import settings as _settings
    return _settings()


def _log(msg: str) -> None:
    print(f"[ats_keywords] {msg}", file=sys.stderr)


def slug(job_id: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(job_id or "")).strip("._")
    return s[:120] or "job"


def sha256_file(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Pool and vocabulary
# ---------------------------------------------------------------------------


@dataclass
class Term:
    name: str
    aliases: list[str] = field(default_factory=list)
    category: str = "other"
    case_sensitive: bool = False
    context: bool = False
    source: str = "pool"  # pool | approved | vocab

    @property
    def spellings(self) -> list[str]:
        return [self.name, *self.aliases]


def _terms_from(data, source: str) -> list[Term]:
    items = []
    if isinstance(data, dict):
        items = data.get("skills") or data.get("terms") or []
    elif isinstance(data, list):
        items = data
    out = []
    for it in items:
        if isinstance(it, str):
            it = {"name": it}
        if not isinstance(it, dict) or not str(it.get("name") or "").strip():
            continue
        out.append(Term(
            name=str(it["name"]).strip(),
            aliases=[str(a).strip() for a in (it.get("aliases") or []) if str(a).strip()],
            category=str(it.get("category") or "other"),
            case_sensitive=bool(it.get("case_sensitive")),
            context=bool(it.get("context")),
            source=source,
        ))
    return out


def _load_yaml(path: Path):
    import yaml

    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def load_pool(pool_path: Path | None = None, approved_path: Path | None = None) -> list[Term]:
    """The reviewed pool plus the candidate's approvals. Approvals never
    override a pool entry of the same name. [] when the profile has no pool."""
    try:
        pool = _terms_from(_load_yaml(pool_path or _pool_file()), "pool")
    except Exception as exc:  # a malformed pool means nothing may be written
        _log(f"could not read the skills pool ({exc}); nothing will be tailored")
        return []
    names = {t.name.lower() for t in pool}
    try:
        approved = _terms_from(_load_yaml(approved_path or _approved_file()), "approved")
    except Exception as exc:  # a malformed approvals file must not stop tailoring
        _log(f"could not read approvals ({exc}); using the reviewed pool only")
        approved = []
    return pool + [t for t in approved if t.name.lower() not in names]


def load_vocab(pool: list[Term], vocab_path: Path | None = None) -> list[Term]:
    """Report-only terms, minus anything the pool already covers."""
    covered = {s.lower() for t in pool for s in t.spellings}
    return [t for t in _terms_from(_load_yaml(vocab_path or VOCAB_PATH), "vocab")
            if not any(s.lower() in covered for s in t.spellings)]


def approve_skill(name: str, aliases: list[str] | None = None, category: str = "other",
                  note: str = "", path: Path | None = None) -> bool:
    """Add a skill the candidate has approved to profile/skills_approved.yml.

    The one hook for approvals -- the CLI uses it, and the Telegram inbox could
    route "add skill: X" here later (not wired; see docs/ats-keywords.md).
    Returns False if it was already there.
    """
    import yaml

    path = Path(path or _approved_file())
    data = _load_yaml(path) or {}
    skills = data.get("skills") if isinstance(data, dict) else None
    skills = list(skills or [])
    if any(str((s or {}).get("name", "")).lower() == name.strip().lower()
           for s in skills if isinstance(s, dict)):
        return False
    entry = {"name": name.strip(), "aliases": list(aliases or []), "category": category,
             "approved_at": _dt.date.today().isoformat()}
    if note:
        entry["note"] = note
    skills.append(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Skills you approved for ATS tailoring (docs/ats-keywords.md).\n"
                    + yaml.safe_dump({"skills": skills}, sort_keys=False, allow_unicode=True),
                    encoding="utf-8")
    return True


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def _alias_is_cs(term: Term, spelling: str) -> bool:
    # A short all-caps acronym (ML, AWS, DSP) is case-sensitive on its own.
    return term.case_sensitive or (spelling.upper() == spelling and len(spelling) <= 5
                                   and any(c.isalpha() for c in spelling))


def _pattern(spelling: str, context: bool) -> str:
    body = r"[\s\-]*".join(re.escape(w) for w in spelling.split()) if " " in spelling else re.escape(spelling)
    if context:
        # R&D, C-suite, "it's": ordinary words, not skills.
        return rf"(?<![A-Za-z0-9_&'’\-]){body}(?![A-Za-z0-9_+#&'’]|-[A-Za-z])"
    return rf"(?<![A-Za-z0-9_]){body}(?![A-Za-z0-9_+#])"


@dataclass
class _Compiled:
    term: Term
    cs: re.Pattern | None
    ci: re.Pattern | None
    cs_plain: re.Pattern | None  # without the context boundaries, for Skills items
    ci_plain: re.Pattern | None


#: id(list) -> (the list itself, compiled). Holding the list keeps its id valid.
_COMPILED: dict[int, tuple[list, list[_Compiled]]] = {}


def _compile_terms(terms: list[Term]) -> list[_Compiled]:
    hit = _COMPILED.get(id(terms))
    if hit is not None and hit[0] is terms and len(hit[1]) == len(terms):
        return hit[1]
    out = []
    for t in terms:
        cs = sorted((s for s in t.spellings if _alias_is_cs(t, s)), key=len, reverse=True)
        ci = sorted((s for s in t.spellings if not _alias_is_cs(t, s)), key=len, reverse=True)

        def mk(ss, flags, ctx):
            return re.compile("|".join(_pattern(s, ctx) for s in ss), flags) if ss else None

        out.append(_Compiled(t, mk(cs, 0, t.context), mk(ci, re.I, t.context),
                             mk(cs, 0, False), mk(ci, re.I, False)))
    _COMPILED[id(terms)] = (terms, out)
    return out


def _raw_hits(text: str, compiled: list[_Compiled]) -> list[tuple[Term, int, int, str]]:
    hits = []
    for c in compiled:
        for rx in (c.cs, c.ci):
            if rx is None:
                continue
            for m in rx.finditer(text):
                hits.append((c.term, m.start(), m.end(), m.group(0)))
    return hits


def _company_words(company: str) -> set[str]:
    return set(re.findall(r"[a-z0-9.+#]+", (company or "").lower()))


def find_terms(text: str, terms: list[Term], company: str = "",
               anchors: list[tuple[int, int]] | None = None) -> dict[str, dict]:
    """{term name: {"first": pos, "count": n, "spellings": [...], "term": Term}}.

    A `context` term counts only when list punctuation alone separates it from
    another skill (this list's hits, or `anchors` spans). The company's own
    name never counts.
    """
    compiled = _compile_terms(terms)
    hits = _raw_hits(text, compiled)
    cw = _company_words(company)
    anchor_spans = [(s, e) for _, s, e, _ in hits] + list(anchors or [])

    def listed(s: int, e: int) -> bool:
        for as_, ae in anchor_spans:
            if (as_, ae) == (s, e) or (as_ < e and s < ae):
                continue
            if ae <= s and s - ae <= 12 and _LIST_GAP.match(text[ae:s]):
                return True
            if as_ >= e and as_ - e <= 12 and _LIST_GAP.match(text[e:as_]):
                return True
        return False

    out: dict[str, dict] = {}
    for t, s, e, found in sorted(hits, key=lambda h: h[1]):
        words = set(re.findall(r"[a-z0-9.+#]+", t.name.lower()))
        if cw and words and words <= cw:
            continue
        if t.context and not listed(s, e):
            continue
        rec = out.setdefault(t.name, {"first": s, "count": 0, "spellings": [], "term": t})
        rec["count"] += 1
        # Record the POOL spelling that matched, never the posting's raw text:
        # "Google-Cloud" or "HuggingFace" match a pool alias but are not pool
        # strings, and only pool strings may ever be written (rule 1).
        norm = _pool_spelling(t, found)
        if norm not in rec["spellings"]:
            rec["spellings"].append(norm)
    return out


def _pool_spelling(term: Term, found: str) -> str:
    """The name or alias of `term` that the posting text `found` matched."""
    for s in sorted(term.spellings, key=len, reverse=True):
        rx = re.compile(_pattern(s, False), 0 if _alias_is_cs(term, s) else re.I)
        if rx.fullmatch(found):
            return s
    return term.name


def posting_text(row: dict, description: str) -> str:
    from .tailor import _html_to_text

    return f"{row.get('title', '')}\n{_html_to_text(description or '')}"


def match_posting(row: dict, description: str, pool: list[Term], vocab: list[Term]):
    """(matched, unmatched): pool terms the posting names, and report-only
    vocabulary terms it names that the pool does not cover."""
    text = posting_text(row, description)
    company = str(row.get("company") or "")
    matched = find_terms(text, pool, company)
    pool_spans = [(m.start(), m.end()) for c in _compile_terms(pool) for rx in (c.cs, c.ci) if rx
                  for m in rx.finditer(text)]
    unmatched = find_terms(text, vocab, company, anchors=pool_spans)
    return matched, unmatched


# ---------------------------------------------------------------------------
# The Skills section of a .tex
# ---------------------------------------------------------------------------

_SECTION_RE = re.compile(r"\\section\*?\{([^}]*)\}")


@dataclass
class SkillList:
    label: str  # "" for a flat list
    start: int  # absolute offsets of the comma list in the .tex
    end: int
    items: list[str]


def skills_section(tex: str) -> tuple[int, int, str, str] | None:
    """(body_start, body_end, skills_title, next_title) or None."""
    secs = list(_SECTION_RE.finditer(tex))
    for i, m in enumerate(secs):
        if re.fullmatch(r"(Technical\s+)?Skills", m.group(1).strip()):
            end = secs[i + 1].start() if i + 1 < len(secs) else tex.find(r"\end{document}")
            if end < 0:
                return None
            nxt = secs[i + 1].group(1) if i + 1 < len(secs) else ""
            return m.end(), end, m.group(1).strip(), nxt.strip()
    return None


def _brace_arg(tex: str, i: int) -> tuple[int, int] | None:
    """Span of the brace group starting at tex[i] == '{' (contents only)."""
    if i >= len(tex) or tex[i] != "{":
        return None
    depth = 0
    for j in range(i, len(tex)):
        ch = tex[j]
        if ch == "\\":
            continue
        if ch == "{" and (j == 0 or tex[j - 1] != "\\"):
            depth += 1
        elif ch == "}" and tex[j - 1] != "\\":
            depth -= 1
            if depth == 0:
                return i + 1, j
    return None


def split_items(s: str) -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return [x for x in out if x]


def skill_lists(tex: str) -> list[SkillList]:
    sec = skills_section(tex)
    if not sec:
        return []
    b0, b1, _, _ = sec
    body = tex[b0:b1]
    lists: list[SkillList] = []
    for m in re.finditer(r"\\skillgroup(?=\{)", body):
        a1 = _brace_arg(body, m.end())
        if not a1:
            continue
        a2 = _brace_arg(body, a1[1] + 1)
        if not a2:
            continue
        s, e = b0 + a2[0], b0 + a2[1]
        lists.append(SkillList(body[a1[0]:a1[1]], s, e, split_items(tex[s:e])))
    if lists:
        return lists
    for m in re.finditer(r"\\begin\{onecolentry\}(.*?)\\end\{onecolentry\}", body, re.S):
        inner = m.group(1)
        lead = len(inner) - len(inner.lstrip())
        stripped = inner.strip()
        if not stripped or "," not in stripped:
            continue
        s = b0 + m.start(1) + lead
        lists.append(SkillList("", s, s + len(stripped), split_items(stripped)))
    return lists


def _plain(latex: str) -> str:
    return latex.replace(r"\&", "&").replace(r"\%", "%").replace(r"\#", "#").replace(r"\_", "_")


def _escape(text: str) -> str:
    return re.sub(r"(?<!\\)([&%#_$])", r"\\\1", text)


def item_terms(item: str, pool: list[Term]) -> list[Term]:
    """Pool terms an existing Skills item stands for ("AWS (EC2, Lambda, S3)"
    -> AWS, EC2, Lambda, S3). No context rule: inside Skills it is a skill."""
    text = _plain(item)
    return [c.term for c in _compile_terms(pool)
            if (c.cs_plain and c.cs_plain.search(text)) or (c.ci_plain and c.ci_plain.search(text))]


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9][a-z0-9+#.\-]*", _plain(s).lower())


def _covered(spelling: str, text: str) -> bool:
    """Every word of the posting's spelling already appears in `text`
    (singular/plural tolerant): "AWS Lambda" is covered by "AWS (EC2, Lambda)"."""
    have = set()
    for w in _words(text):
        w = w.rstrip(".")
        have |= {w, w + "s", w[:-1] if w.endswith("s") else w}
    return all(w.rstrip(".") in have for w in _words(spelling))


def _respell(item: str, term: Term, spelling: str) -> str:
    """Write the posting's spelling right after the term inside the item:
    "PostgreSQL (Postgres)", "AWS (Amazon Web Services, EC2, Lambda, S3)",
    "LLMs (large language models) \\& VLMs"."""
    sp = _escape(spelling)
    c = next((c for c in _compile_terms([term])), None)
    m = None
    for rx in ((c.cs_plain, c.ci_plain) if c else ()):
        if rx is not None:
            m = rx.search(item)
            if m:
                break
    if m is None:
        return f"{item} ({sp})"
    pos = m.end()
    rest = item[pos:]
    paren = re.match(r"\s*\(", rest)
    if paren:
        at = pos + paren.end()
        return f"{item[:at]}{sp}, {item[at:]}"
    return f"{item[:pos]} ({sp}){rest}"


def _display(term: Term, spellings: list[str]) -> str:
    name = _escape(term.name)
    if not spellings or any(_covered(s, term.name) for s in spellings):
        return name
    return f"{name} ({_escape(spellings[0])})"


_CATEGORY_LABELS = {
    "language": r"language|programming",
    "web": r"framework|web|language|programming",
    "ml": r"\bML\b|\bAI\b|learning|LLM|model",
    "infra": r"infra|compute|cloud|devops|tool",
    "data": r"^data|data$|database|data \\&",
    "research": r"research|statistic|signal|method",
}


def _target_list(lists: list[SkillList], category: str) -> int:
    rx = _CATEGORY_LABELS.get(category)
    if rx:
        for i, sl in enumerate(lists):
            if sl.label and re.search(rx, sl.label, re.I):
                return i
    return len(lists) - 1


@dataclass
class Tailored:
    tex: str
    front: list[str]          # items moved to the front, as written
    added: list[str]
    respelled: list[dict]     # [{"from": item, "to": new}]
    dropped: list[str]        # swap mode: optional items the posting did not ask for
    skills_before: str
    skills_after: str
    group_growth: list[int] = field(default_factory=list)  # chars vs the base, per list


# ---------------------------------------------------------------------------
# Core skills: never removed (profile/skills_core.yml)
# ---------------------------------------------------------------------------


def load_core(pool: list[Term], path: Path | None = None) -> set[str]:
    """Pool names the candidate keeps on every resume. Unknown names are
    logged and ignored; a missing or unreadable file means every skill is core
    (nothing can be dropped), the safe direction."""
    try:
        data = _load_yaml(path or _core_file())
    except Exception as exc:
        _log(f"could not read the core skills file ({exc}); nothing will be dropped")
        return {t.name for t in pool}
    if not isinstance(data, dict) or not isinstance(data.get("core"), list):
        _log("no core skills list; nothing will be dropped")
        return {t.name for t in pool}
    names = {t.name.lower(): t.name for t in pool}
    out = set()
    for n in data["core"]:
        hit = names.get(str(n).strip().lower())
        if hit:
            out.add(hit)
        else:
            _log(f"core skill {n!r} is not in the pool; ignored")
    return out


def is_core_item(item: str, pool: list[Term], core: set[str]) -> bool:
    """An item is core if it names a core skill ("PyTorch/Lightning" names
    PyTorch). An item naming no pool skill at all is optional."""
    return any(t.name in core for t in item_terms(item, pool))


_BREADTH: dict[str, dict[str, int]] = {}


def skill_breadth(source_dir: Path | None, pool: list[Term]) -> dict[str, int]:
    """Pool name -> how many of the candidate's resume sources list it under
    Skills. The wider a skill runs through the resumes, the more central it
    is: used to decide which optional skill goes first. {} when the sources
    are unreadable."""
    if source_dir is None:
        return {}
    key = str(source_dir)
    if key in _BREADTH:
        return _BREADTH[key]
    out: dict[str, set[str]] = {}
    try:
        for name, text in _source_texts(Path(source_dir)).items():
            for sl in skill_lists(text):
                for it in sl.items:
                    for t in item_terms(it, pool):
                        out.setdefault(t.name, set()).add(name)
    except OSError:
        return {}
    _BREADTH[key] = {k: len(v) for k, v in out.items()}
    return _BREADTH[key]


def _primary_term(item: str, pool: list[Term]) -> Term | None:
    """The skill an item leads with: "AWS (EC2, Lambda, S3)" -> AWS."""
    text = _plain(item)
    best = None
    for c in _compile_terms(pool):
        for rx in (c.cs_plain, c.ci_plain):
            m = rx.search(text) if rx else None
            if m and (best is None or (m.start(), -(m.end() - m.start())) < best[0]):
                best = ((m.start(), -(m.end() - m.start())), c.term)
    return best[1] if best else None


def propose_core(source_dir: Path, pool: list[Term], min_sources: int | None = None,
                 base_tex: Path | None = None, first_n: int = 2) -> dict:
    """The deterministic default for skills_core.yml: skills in the Skills
    sections of >= min_sources of the resume sources in `source_dir` (default
    three quarters of them, at least 1), plus the first `first_n` items of
    each Skills group of `base_tex` (the full-time base resume), if given."""
    breadth = skill_breadth(source_dir, pool)
    n_sources = len(_source_texts(Path(source_dir)))
    if min_sources is None:
        min_sources = max(1, -(-3 * n_sources // 4))
    wide = sorted((k for k, v in breadth.items() if v >= min_sources), key=lambda k: (-breadth[k], k))
    base = Path(base_tex).read_text(encoding="utf-8") if base_tex else ""
    lead = []
    for sl in skill_lists(base):
        for it in sl.items[:first_n]:
            t = _primary_term(it, pool)
            if t:
                lead.append(t.name)
    core = list(dict.fromkeys(wide + lead))
    return {"sources": n_sources, "min_sources": min_sources,
            "breadth": {k: breadth[k] for k in core if k in breadth},
            "wide": wide, "lead": lead, "core": core}


@dataclass
class _Entry:
    rank: int | None          # first mention in the posting; None = not mentioned
    text: str
    orig: str | None          # None = an addition
    core: bool = False
    relevance: tuple = ()     # lower = dropped first


def _relevance(item: str, index: int, pool: list[Term], matched: dict[str, dict],
               breadth: dict[str, int]) -> tuple:
    """How relevant an optional, unmentioned item is to this posting and to
    the candidate. Lower sorts first and is dropped first:
    (1) affinity -- how many of the posting's skills share its category (an
        unmentioned PyTorch-adjacent tool matters more on an ML posting);
    (2) breadth -- how many of the candidate's resumes list it;
    (3) position -- later in the list goes first (the candidate's order is
        their priority).
    An item naming no pool skill has no category and no breadth."""
    ts = item_terms(item, pool)
    cats = [str(v["term"].category) for v in matched.values()]
    affinity = max((cats.count(t.category) for t in ts), default=0)
    wide = max((breadth.get(t.name, 0) for t in ts), default=0)
    return (affinity, wide, -index)


def tailor_tex(tex: str, matched: dict[str, dict], pool: list[Term], *,
               max_add: int = MAX_ADDED, respell: bool = True, swap: bool = False,
               core: set[str] | None = None, breadth: dict[str, int] | None = None,
               budgets: dict[int, int] | None = None) -> Tailored | None:
    """Rewrite only the Skills section's comma lists. None if there is none.

    Reorder: the posting's skills come first, in posting order. Respell: the
    posting's spelling in parentheses. Add: pool skills the posting names that
    the section lacks, in the list for their category.

    `budgets` {list index: max characters}: what a list may grow to and still
    render on the same lines (measured from the base PDF by the builder). A
    list over budget pays in this order:
      * `swap` on: drop OPTIONAL items (not in `core`) the posting does not
        mention, least relevant first (_relevance), at most 2 per addition
        and 1 per respelling;
      * then revert the latest posting spelling, then remove the
        latest-mentioned addition, and try again.
    Without `budgets`, `swap` uses each list's base length (never grows) and a
    non-swap call adds everything (the builder's compile decides).
    Core items and anything the posting names are never dropped.
    """
    lists = skill_lists(tex)
    sec = skills_section(tex)
    if not lists or not sec:
        return None
    core = core if core is not None else set()
    breadth = breadth or {}
    present: set[str] = set()
    groups: list[list[_Entry]] = []
    for sl in lists:
        entries = []
        for idx, item in enumerate(sl.items):
            ts = item_terms(item, pool)
            present |= {t.name for t in ts}
            is_core = any(t.name in core for t in ts)
            hit = sorted(((matched[t.name]["first"], t) for t in ts if t.name in matched),
                         key=lambda h: h[0])
            if not hit:
                entries.append(_Entry(None, item, item, is_core,
                                      _relevance(item, idx, pool, matched, breadth)))
                continue
            text = item
            if respell:
                for _, t in hit:
                    sps = matched[t.name]["spellings"]
                    if not any(_covered(s, item) for s in sps):
                        text = _respell(item, t, sps[0])
                        break
            entries.append(_Entry(hit[0][0], text, item, is_core))
        groups.append(entries)

    to_add = sorted(((rec["first"], name) for name, rec in matched.items() if name not in present))
    for rank, name in to_add[:max(0, max_add)]:
        rec = matched[name]
        disp = _display(rec["term"], rec["spellings"] if respell else [])
        groups[_target_list(lists, rec["term"].category)].append(_Entry(rank, disp, None))

    def length(entries):
        return len(", ".join(e.text for e in entries))

    dropped: list[str] = []
    if swap or budgets:
        for gi, (sl, entries) in enumerate(zip(lists, groups)):
            base_len = len(", ".join(sl.items))
            budget = budgets.get(gi, base_len) if budgets else base_len
            while True:
                over = length(entries) - budget
                if over <= 0:
                    break
                adds = [e for e in entries if e.orig is None]
                resp = [e for e in entries if e.orig is not None and e.text != e.orig]
                if not adds and not resp:
                    break  # nothing of ours to give back; the compile decides
                if swap:
                    allowed = 2 * len(adds) + len(resp)
                    cands = sorted((e for e in entries if e.rank is None and not e.core),
                                   key=lambda e: e.relevance)[:allowed]
                    gone, left = [], over
                    for e in cands:
                        if left <= 0:
                            break
                        gone.append(e)
                        left -= len(e.text) + 2
                    if left <= 0:
                        for e in gone:
                            entries.remove(e)
                            dropped.append(e.text)
                        break
                # Cannot pay: revert the latest posting spelling, else remove
                # the latest-mentioned addition, and try again.
                if resp:
                    victim = max(resp, key=lambda e: e.rank)
                    victim.text = victim.orig
                else:
                    entries.remove(max(adds, key=lambda e: e.rank))

    out = tex
    front: list[tuple[int, str]] = []
    added: list[tuple[int, str]] = []
    respelled: list[dict] = []
    for sl, entries in sorted(zip(lists, groups), key=lambda p: -p[0].start):
        hits = sorted((e for e in entries if e.rank is not None), key=lambda e: e.rank)
        rest = [e for e in entries if e.rank is None]
        out = out[:sl.start] + ", ".join(e.text for e in hits + rest) + out[sl.end:]
    for entries in groups:
        for e in entries:
            if e.rank is None:
                continue
            front.append((e.rank, e.text))
            if e.orig is None:
                added.append((e.rank, e.text))
            elif e.text != e.orig:
                respelled.append({"from": e.orig, "to": e.text})

    new_sec = skills_section(out)
    return Tailored(
        tex=out,
        front=[t for _, t in sorted(front, key=lambda f: f[0])],
        added=[t for _, t in sorted(added, key=lambda f: f[0])],
        respelled=respelled,
        dropped=dropped,
        skills_before=tex[sec[0]:sec[1]],
        skills_after=out[new_sec[0]:new_sec[1]] if new_sec else "",
        group_growth=[length(g) - len(", ".join(sl.items)) for sl, g in zip(lists, groups)],
    )


def core_missing(base_tex: str, new_tex: str, pool: list[Term], core: set[str]) -> list[str]:
    """Core skills the base Skills section names that the new one does not.
    Must be empty: a core skill is never removed."""
    def names(tex):
        return {t.name for sl in skill_lists(tex) for it in sl.items for t in item_terms(it, pool)}
    return sorted((names(base_tex) & core) - names(new_tex))


def outside_skills_identical(base: str, new: str) -> bool:
    a, b = skills_section(base), skills_section(new)
    if not a or not b:
        return False
    return base[:a[0]] == new[:b[0]] and base[a[1]:] == new[b[1]:]


def pool_words(pool: list[Term]) -> set[str]:
    return {w for t in pool for s in t.spellings for w in _words(s)}


def foreign_skill_words(base_body: str, new_body: str, pool: list[Term]) -> list[str]:
    """Words in the new Skills section that are neither in the base Skills
    section nor in any pool name/alias. Must be empty."""
    allowed = set(_words(base_body)) | pool_words(pool)
    return sorted({w for w in _words(new_body) if w not in allowed})


def skills_diff(before: str, after: str) -> str:
    return "".join(difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile="base Skills", tofile="tailored Skills", n=0))


# ---------------------------------------------------------------------------
# Descriptions store
# ---------------------------------------------------------------------------


def store_descriptions(rows: list[dict], path: Path | None = None, today: str | None = None) -> int:
    """Merge rows' descriptions into the store; prune entries older than
    DESCRIPTIONS_KEEP_DAYS. Never raises. Returns entries written."""
    if path is None and _under_test_runner():
        return 0  # tests never write the real data/ store
    path = Path(path or DESCRIPTIONS_PATH)
    today = today or _dt.date.today().isoformat()
    try:
        store = _read_store(path)
        for r in rows:
            jid, desc = str(r.get("job_id") or ""), r.get("description") or ""
            if jid and desc:
                store[jid] = {"job_id": jid, "description": desc, "stored_at": today}
        cutoff = (_dt.date.fromisoformat(today) - _dt.timedelta(days=DESCRIPTIONS_KEEP_DAYS)).isoformat()
        keep = [v for v in store.values() if str(v.get("stored_at", "")) >= cutoff]
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(v) + "\n" for v in keep), encoding="utf-8")
        tmp.replace(path)
        return len(keep)
    except Exception as exc:
        _log(f"could not write the description store ({exc})")
        return 0


def _read_store(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("job_id"):
            out[str(r["job_id"])] = r
    return out


# ---------------------------------------------------------------------------
# Building one tailored PDF
# ---------------------------------------------------------------------------


@dataclass
class Base:
    profile: str      # the row's application profile ("full_time", "internship", ...)
    variant: str      # tailor.DEFAULT_VARIANT, or a configured variant name
    tex: Path         # the .tex the base PDF was compiled from; \input files resolve beside it
    pdf: Path         # the base PDF the row would upload


def base_for_row(row: dict, cfg=None) -> tuple[Base | None, str]:
    """The base this row's resume must be built from, per application_profile.

    A row carrying a configured variant (resume_variant in
    resume_tailoring.variants, resume_pdf named resume-<variant>.pdf) builds
    from tex_dir/resume-<variant>.tex. Every other row builds from
    resume_tailoring.sources[<its application_profile>], the .tex its
    profile's resume_pdf was compiled from. A row whose profile has no source
    is not tailored. Whether the .tex still matches the PDF is checked by the
    text_outside_skills gate, and the profile's graduation date by the
    graduation gate."""
    from .tailor import DEFAULT_VARIANT, VARIANT_PROFILE

    cfg = cfg if cfg is not None else settings()
    prof = str(row.get("application_profile") or "")
    if not prof:
        return None, "row has no application_profile"
    pdf = Path(str(row.get("resume_pdf") or ""))
    variant = str(row.get("resume_variant") or "")
    if variant and variant != DEFAULT_VARIANT and variant in cfg.variants:
        if prof != VARIANT_PROFILE:
            return None, f"{prof} row carries the {variant!r} variant, which is for {VARIANT_PROFILE} rows"
        if pdf.name != f"resume-{variant}.pdf":
            return None, f"resume_pdf {pdf.name!r} is not resume-{variant}.pdf"
        if cfg.tex_dir is None:
            return None, "resume_tailoring.tex_dir is not set"
        return Base(prof, variant, cfg.tex_dir / f"resume-{variant}.tex", pdf), ""
    src = cfg.sources.get(prof)
    if src is None:
        return None, f"resume_tailoring.sources names no .tex for the {prof!r} profile"
    return Base(prof, DEFAULT_VARIANT, Path(src), pdf), ""


def graduation_want(profile_name: str, cfg=None) -> str:
    """Text a tailored PDF for this profile must contain: graduation_text in
    resume_tailoring, else the profile's expected_graduation, else ""."""
    cfg = cfg if cfg is not None else settings()
    want = (cfg.graduation_text or {}).get(profile_name)
    if want:
        return str(want)
    try:
        return str(_profile.application_profile(profile_name).get("expected_graduation") or "")
    except Exception:
        return ""


def _pdftotext(pdf: Path) -> str | None:
    try:
        p = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    return p.stdout if p.returncode == 0 else None


def _heading_text(title: str) -> str:
    return re.sub(r"\s+", " ", _plain(title)).strip()


def outside_skills_text(text: str, skills_title: str, next_title: str) -> tuple[list[str], list[str]] | None:
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.splitlines()]
    lines = [l for l in lines if l]
    st, nt = _heading_text(skills_title), _heading_text(next_title)
    try:
        i = lines.index(st)
    except ValueError:
        return None
    j = None
    if nt:
        for k in range(i + 1, len(lines)):
            if lines[k] == nt:
                j = k
                break
    if j is None:
        return None
    return lines[:i], lines[j:]


def _find_latexmk() -> str | None:
    from .tailor import _find_latexmk as f
    return f()


def _page_count(pdf: Path) -> int | None:
    from .tailor import _page_count_via_pdfinfo
    return _page_count_via_pdfinfo(pdf)


def _tex_env(include_dir: Path | None) -> dict | None:
    """Environment whose TEXINPUTS finds `include_dir`'s files (the base's
    \\input'ed macros, class and style files) after the build directory's own.
    "." comes first so the tailored .tex wins over the same-named source;
    the trailing separator keeps TeX's default search path."""
    if include_dir is None:
        return None
    env = dict(os.environ)
    sep = os.pathsep
    env["TEXINPUTS"] = f".{sep}{Path(include_dir).resolve()}{sep}{env.get('TEXINPUTS', '')}"
    return env


def _compile_latex(tex_path: Path, include_dir: Path | None = None) -> tuple[Path | None, str]:
    """Compile `tex_path` to `<its dir>/<stem>.pdf` (+ `.log`, which
    resume_gates.read_log reads for Overfull boxes). Never raises.
    `include_dir`: where files the .tex \\input's live (the base's own
    directory), searched after the build directory.

    latexmk writes into a private `.build-*` directory beside the .tex, and the
    log then the PDF are moved into place with os.replace: two compiles of one
    jobname into one shared outdir once failed with rc=12, and a reader must
    never see a half-written PDF. The PDF goes last, so a PDF on disk always
    has its log beside it. Refuses a destination that is a pinned base
    (tailor._protected_bases) -- builds here only ever land in tailored/<job>/
    or a TemporaryDirectory, but nothing should be able to change that
    silently."""
    from .tailor import ProtectedBaseError, _refuse_protected

    d = tex_path.parent
    pdf = d / (tex_path.stem + ".pdf")
    try:
        _refuse_protected(pdf)
    except ProtectedBaseError as exc:
        return None, f"not compiling into a protected base: {exc}"
    latexmk = _find_latexmk()
    if not latexmk:
        return None, "latexmk not found"
    try:
        work = Path(tempfile.mkdtemp(prefix=".build-", dir=d))
    except OSError as exc:
        return None, f"could not create a build directory: {exc}"
    try:
        try:
            p = subprocess.run([latexmk, "-pdf", "-interaction=nonstopmode", "-halt-on-error", "-g",
                                f"-outdir={work}", tex_path.name], cwd=str(d), capture_output=True,
                               text=True, timeout=120, env=_tex_env(include_dir))
        except Exception as exc:
            return None, f"latexmk failed to run: {exc}"
        built = work / pdf.name
        if p.returncode != 0 or not built.exists():
            return None, f"latexmk rc={p.returncode}: {(p.stdout or '')[-300:]}"
        try:
            log = work / (tex_path.stem + ".log")
            if log.exists():
                os.replace(log, d / log.name)
            _refuse_protected(pdf)
            os.replace(built, pdf)
        except (OSError, ProtectedBaseError) as exc:
            return None, f"could not install the build: {exc}"
        return pdf, ""
    finally:
        shutil.rmtree(work, ignore_errors=True)


#: Gates whose failure ends the build for this job: the base resume is sent.
#: The others (format) send the builder to a smaller change first.
_TERMINAL = ("text_outside_skills", "graduation")
#: Format failures a smaller Skills change can cure.
_TIGHTENABLE = {"one_page", "skills_lines", "layout", "bottom_margin", "overfull_hbox"}
#: Rebuilds per rung after a new wrap, each asking for ~TIGHTEN_CHARS less.
MAX_TIGHTEN = 3
TIGHTEN_CHARS = 6

_REF_LOCK = threading.Lock()


def _base_reference(base: Base, base_tex: str, sec, lists, cache: dict) -> dict:
    """What every tailored build of this base is compared with, once per base:
    the base PDF's measured layout and fonts, and the Overfull warnings of a
    fresh build of the base .tex (the PDF on disk carries no log). The fresh
    build happens in a temporary directory and is deleted."""
    key = ("ref", str(base.pdf), _sha(base_tex), str(base.tex.parent))
    with _REF_LOCK:
        if key in cache:
            return cache[key]
        from . import resume_gates as G

        meas = G.measure(base.pdf, sec[2], sec[3], [sl.label for sl in lists])
        overfull = None
        with tempfile.TemporaryDirectory(prefix="ats-base-") as d:
            tex_path = Path(d) / base.tex.name
            tex_path.write_text(base_tex, encoding="utf-8")
            pdf, _ = _compile_latex(tex_path, include_dir=base.tex.parent)
            if pdf is not None:
                overfull = G.overfull_hboxes(G.read_log(pdf))
        ref = {"measure": meas, "overfull": overfull,
               "budgets": G.budgets(meas, [len(", ".join(sl.items)) for sl in lists])}
        cache[key] = ref
        return ref


def build_for_row(row: dict, description: str, base: Base, out_root: Path, pool: list[Term],
                  vocab: list[Term], run_id: str = "", base_text_cache: dict | None = None, *,
                  core: set[str] | None = None, breadth: dict[str, int] | None = None,
                  swap: bool | None = None, cfg=None) -> dict:
    """Build one tailored resume. Returns its manifest (also written to disk).

    status: tailored | no_match | unchanged | skipped | fallback. Only
    `tailored` changes what is uploaded, and only when every gate passed.

    The ladder, most keywords first; the first rung whose build passes every
    gate wins, else the base resume goes:
      swap    -- additions + posting spellings, paid for by dropping optional
                 skills the posting does not mention (only with swap on);
      add     -- additions + spellings that fit in each list's unused width;
      respell -- reorder + posting spellings, no additions;
      reorder -- reorder only.
    A build that wraps a Skills list onto a new line (or breaks the page) is
    rebuilt up to MAX_TIGHTEN times asking that list for fewer characters.
    """
    from . import resume_gates as G

    core = core if core is not None else {t.name for t in pool}  # unknown: drop nothing
    swap = _swap_allowed() if swap is None else swap
    cfg = cfg if cfg is not None else settings()
    out_dir = Path(out_root) / slug(row.get("job_id", ""))
    m: dict = {
        "job_id": row.get("job_id", ""), "company": row.get("company", ""),
        "title": row.get("title", ""), "run_id": run_id,
        "built_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "profile": base.profile, "base_variant": base.variant,
        "base_tex": str(base.tex), "base_pdf": str(base.pdf), "swap": swap,
        "status": "skipped", "reason": "", "matched": [], "unmatched": [],
        "front_loaded": [], "added": [], "respelled": [], "dropped": [], "core_kept": [],
        "skills_diff": "", "attempts": [], "gates": {}, "gates_failed": [],
        "pdf": "", "sha256": "", "size": 0, "pages": None,
    }

    def finish(status: str, reason: str = "") -> dict:
        m["status"], m["reason"] = status, reason
        if status != "tailored":
            compiled = [a for a in m["attempts"] if a.get("gates")]
            if compiled:
                m["gates"] = compiled[-1]["gates"]
            m["gates_failed"] = sorted(k for k, v in m["gates"].items() if not v.get("pass"))
        try:
            if out_dir.exists() and status != "tailored":
                shutil.rmtree(out_dir)
            if status == "tailored" or m["matched"] or m["unmatched"]:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / MANIFEST_NAME).write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            _log(f"could not write manifest for {m['job_id']}: {exc}")
        return m

    if not description:
        return finish("skipped", "no job description stored")
    matched, unmatched = match_posting(row, description, pool, vocab)
    m["matched"] = [{"skill": k, "spellings": v["spellings"], "count": v["count"]}
                    for k, v in sorted(matched.items(), key=lambda kv: kv[1]["first"])]
    m["unmatched"] = [k for k, _ in sorted(unmatched.items(), key=lambda kv: kv[1]["first"])]
    if not matched:
        return finish("no_match", "the posting names no skill in the pool")
    try:
        base_tex = base.tex.read_text(encoding="utf-8")
    except OSError as exc:
        return finish("skipped", f"base source unreadable: {exc}")
    if not base.pdf.is_file():
        return finish("skipped", f"base PDF missing: {base.pdf}")
    sec = skills_section(base_tex)
    lists = skill_lists(base_tex)
    if not sec or not lists:
        return finish("skipped", "no Skills section found in the base .tex")
    m["base_tex_sha256"] = _sha(base_tex)
    m["include_dir"] = str(base.tex.parent)
    m["base_pdf_sha256"] = sha256_file(base.pdf)
    m["core_kept"] = sorted({t.name for sl in lists for it in sl.items for t in item_terms(it, pool)} & core)

    cache = base_text_cache if base_text_cache is not None else {}
    key = str(base.pdf)
    if key not in cache:
        cache[key] = _pdftotext(base.pdf)
    base_text = cache[key]
    if base_text is None:
        return finish("skipped", "pdftotext could not read the base PDF")
    base_outside = outside_skills_text(base_text, sec[2], sec[3])
    if base_outside is None:
        return finish("skipped", "could not locate the Skills section in the base PDF text")
    ref = _base_reference(base, base_tex, sec, lists, cache)
    m["base_layout"] = ref["measure"].to_json()
    m["budgets"] = ref["budgets"]

    n_missing = sum(1 for k in matched if k not in {t.name for it in lists
                                                     for i in it.items for t in item_terms(i, pool)})
    k = min(MAX_ADDED, n_missing)
    rungs = ([("swap", k, True, True)] if swap else []) + [
        ("add", k, True, False), ("respell", 0, True, False), ("reorder", 0, False, False)]
    base_lens = [len(", ".join(sl.items)) for sl in lists]

    tried: set[str] = set()
    for rung, n_add, respell, do_swap in rungs:
        budgets = dict(ref["budgets"]) if ref["budgets"] else None
        for tighten in range(MAX_TIGHTEN + 1):
            t = tailor_tex(base_tex, matched, pool, max_add=n_add, respell=respell, swap=do_swap,
                           core=core, breadth=breadth, budgets=budgets)
            if t is None:
                return finish("skipped", "no Skills lists found")
            attempt = {"rung": rung, "tighten": tighten, "added": t.added, "dropped": t.dropped,
                       "respelled": len(t.respelled)}
            if t.tex == base_tex:
                attempt["result"] = "identical to base"
                m["attempts"].append(attempt)
                break
            if t.tex in tried:
                break
            if do_swap and not t.dropped:
                attempt["result"] = "no optional skill had to go; the add rung covers this"
                m["attempts"].append(attempt)
                break
            tried.add(t.tex)
            m["attempts"].append(attempt)
            gates: dict[str, dict] = {}
            attempt["gates"] = gates
            # Rule 2 and rule 1, on the text, before anything is compiled.
            gates["tex_outside_skills"] = {"pass": outside_skills_identical(base_tex, t.tex)}
            foreign = foreign_skill_words(t.skills_before, t.skills_after, pool)
            gates["pool_only"] = {"pass": not foreign, **({"foreign": foreign} if foreign else {})}
            lost = core_missing(base_tex, t.tex, pool, core)
            gates["core_kept"] = {"pass": not lost, **({"missing": lost} if lost else {})}
            if not all(g["pass"] for g in gates.values()):
                attempt["result"] = "BUG: " + ", ".join(k for k, g in gates.items() if not g["pass"])
                return finish("fallback", f"BUG: {attempt['result'][5:]} failed before compiling")
            try:
                if out_dir.exists():
                    shutil.rmtree(out_dir)
                out_dir.mkdir(parents=True)
                tex_path = out_dir / base.tex.name
                tex_path.write_text(t.tex, encoding="utf-8")
            except OSError as exc:
                return finish("fallback", f"could not write the build directory: {exc}")
            pdf, err = _compile_latex(tex_path, include_dir=base.tex.parent)
            gates["compiled"] = {"pass": pdf is not None, **({"error": err[-200:]} if err else {})}
            if pdf is None:
                attempt["result"] = err
                break
            pages = _page_count(pdf)
            attempt["pages"] = pages
            gates["one_page"] = {"pass": pages == 1, "pages": pages}
            new_meas = G.measure(pdf, sec[2], sec[3], [sl.label for sl in lists])
            gates.update(G.compare(ref["measure"], new_meas, ref["overfull"],
                                   G.overfull_hboxes(G.read_log(pdf)) if G.read_log(pdf) is not None
                                   else None))
            new_text = _pdftotext(pdf)
            new_outside = outside_skills_text(new_text or "", sec[2], sec[3])
            gates["text_outside_skills"] = {"pass": new_outside == base_outside}
            want = graduation_want(base.profile, cfg)
            gates["graduation"] = ({"pass": want in re.sub(r"\s+", " ", new_text or ""), "want": want}
                                   if want else {"pass": True, "want": "",
                                                 "why": "no expected_graduation for this profile"})
            failed = [k for k, g in gates.items() if not g["pass"]]
            if not failed:
                attempt["result"] = "ok"
                m.update({
                    "front_loaded": t.front, "added": t.added, "respelled": t.respelled,
                    "dropped": t.dropped, "gates": gates, "gates_failed": [],
                    "skills_diff": skills_diff(t.skills_before, t.skills_after),
                    "tailored_tex_sha256": _sha(t.tex), "pages": 1, "pdf": str(pdf),
                    "sha256": sha256_file(pdf), "size": pdf.stat().st_size,
                })
                _clean_build_files(out_dir, keep={pdf.name, tex_path.name})
                return finish("tailored")
            attempt["result"] = "gates failed: " + ", ".join(failed)
            pdf.unlink(missing_ok=True)
            if "text_outside_skills" in failed:
                return finish("fallback", "the tailored PDF differs from the base PDF outside Skills "
                                          "(has the source .tex changed since the base PDF was built?)")
            if "graduation" in failed:
                return finish("fallback", f"tailored PDF does not say {want!r}")
            if not set(failed) <= _TIGHTENABLE or budgets is None:
                break
            grown = [gi for gi, g in enumerate(t.group_growth) if g > 0]
            wrapped = [gi for gi in (gates.get("skills_lines", {}).get("wrapped") or []) if gi in grown]
            targets = wrapped or grown
            if not targets:
                break
            for gi in targets:
                budgets[gi] = base_lens[gi] + t.group_growth[gi] - TIGHTEN_CHARS
    if any(a.get("result") == "identical to base" for a in m["attempts"]) and \
            not any(a.get("gates") for a in m["attempts"]):
        why = "matched skills are already first"
        if n_missing:
            why += f"; the {n_missing} skill(s) to add did not fit on one page"
        return finish("unchanged", why + " — base resume sent")
    compiled = [a for a in m["attempts"] if a.get("gates")]
    if compiled and any(a.get("result") == "identical to base" for a in m["attempts"]):
        return finish("unchanged", "no change passed every format gate; the base already leads with "
                                   "the posting's skills — base resume sent")
    return finish("fallback", "no build passed every gate — base resume sent")


def _swap_allowed() -> bool:
    try:
        from . import personal_config
        return bool(getattr(personal_config, "ATS_KEYWORDS_SWAP", False))
    except Exception:
        return False


def _clean_build_files(d: Path, keep: set[str]) -> None:
    for p in d.iterdir():
        if p.is_file() and p.name not in keep and p.name != MANIFEST_NAME:
            try:
                p.unlink()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Descriptions the store lacks: Simplify / SpeedyApply rows carry none
# ---------------------------------------------------------------------------

_BOARD_URL = [
    ("greenhouse", re.compile(r"(?:job-boards|boards)\.greenhouse\.io/(?!embed/)([^/?#]+)/jobs/(\d+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})")),
    ("lever", re.compile(r"jobs\.lever\.co/([^/?#]+)/([0-9a-f-]{36})")),
]


def board_of(apply_url: str) -> tuple[str, str, str] | None:
    """(portal, board, posting id) from a public ATS URL, or None."""
    from urllib.parse import unquote

    for portal, rx in _BOARD_URL:
        m = rx.search(apply_url or "")
        if m:
            return portal, unquote(m.group(1)), m.group(2)
    return None


def fetch_missing_descriptions(rows: list[dict], store: dict[str, dict]) -> dict[str, str]:
    """Fetch the public posting for rows with no stored description, one
    request per board (the same read-only APIs discovery uses). Never raises.
    Returns {job_id: description}."""
    from . import ats_client

    fetchers = {"greenhouse": ats_client._fetch_greenhouse, "ashby": ats_client._fetch_ashby,
                "lever": ats_client._fetch_lever}
    boards: dict[tuple[str, str], list[dict] | None] = {}
    out: dict[str, str] = {}
    for r in rows:
        jid = str(r.get("job_id") or "")
        if not jid or r.get("description") or (store.get(jid) or {}).get("description"):
            continue
        hit = board_of(str(r.get("apply_url") or ""))
        if not hit:
            continue
        portal, board, pid = hit
        if (portal, board) not in boards:
            try:
                boards[(portal, board)] = fetchers[portal](board)
            except Exception as exc:
                _log(f"could not fetch {portal} board {board!r}: {exc}")
                boards[(portal, board)] = None
        for j in boards[(portal, board)] or []:
            if str(j.get("job_id", "")).endswith(pid) and j.get("description"):
                out[jid] = j["description"]
                break
    return out


# ---------------------------------------------------------------------------
# The apply-phase step: tailor the rows a worker can reach
# ---------------------------------------------------------------------------


def _under_test_runner() -> bool:
    return "unittest" in sys.modules or "_pytest" in sys.modules


def _short(m: dict) -> dict:
    """What a slice row carries: enough for the Telegram line and the brief."""
    return {"status": m.get("status"), "reason": m.get("reason", ""),
            "front_loaded": [_plain(x) for x in m.get("front_loaded", [])][:10],
            "added": [_plain(x) for x in m.get("added", [])],
            "unmatched": list(m.get("unmatched", []))[:12]}


def tailor_slices(run_dir: Path, slices: dict[str, list[dict]], ceilings: dict[str, int], *,
                  out_root: Path | None = None, cfg=None,
                  descriptions_path: Path | None = None,
                  pool: list[Term] | None = None, vocab: list[Term] | None = None,
                  run_id: str = "", fetch_missing: bool | None = None, core: set[str] | None = None,
                  swap: bool | None = None) -> tuple[dict[str, list[dict]], dict]:
    """Build tailored resumes for the first `ceilings[portal]` rows of each
    slice and point those rows' `resume_pdf` at them. Never raises.

    `cfg` is a tailor.Settings (default: search.yml `resume_tailoring`).
    Returns (slices, summary). Rows it does not tailor keep their base resume.
    Writes `<run_dir>/ats_keywords.json`, the only list of tailored PDFs the
    invariant accepts for this run.
    """
    summary: dict = {"tailored": 0, "fallback": 0, "no_match": 0, "unchanged": 0,
                     "skipped": 0, "unmatched": {}, "gates_failed": {}, "dropped": 0, "notes": []}
    if out_root is None and _under_test_runner():
        # Tests pass explicit temp roots; the real out/resumes is never touched.
        summary["notes"].append("ATS keyword tailoring skipped under a test runner")
        return slices, summary
    if fetch_missing is None:
        fetch_missing = not _under_test_runner()  # tests never touch the network
    try:
        cfg = cfg if cfg is not None else settings()
        if not cfg.enabled:
            summary["notes"].append("ATS keyword tailoring is off (search.yml resume_tailoring)")
            return slices, summary
        if not cfg.sources and not cfg.variants:
            summary["notes"].append("ATS keyword tailoring: search.yml resume_tailoring names no "
                                    ".tex sources; base resumes kept")
            return slices, summary
        out_root = Path(out_root or TAILORED_DIR)
        pool = pool if pool is not None else load_pool()
        if not pool:
            summary["notes"].append(f"ATS keyword tailoring: no skills in {POOL_FILE}; "
                                    "base resumes kept")
            return slices, summary
        vocab = vocab if vocab is not None else load_vocab(pool)
        core = core if core is not None else load_core(pool)
        breadth = skill_breadth(cfg.tex_dir, pool)
        swap = _swap_allowed() if swap is None else swap
        store = _read_store(Path(descriptions_path or DESCRIPTIONS_PATH))

        jobs = []
        for portal, rows in slices.items():
            for i, row in enumerate(rows[:max(0, int(ceilings.get(portal, len(rows))))]):
                jobs.append((portal, i, row))

        if fetch_missing:
            fetched = fetch_missing_descriptions([r for _, _, r in jobs], store)
            if fetched:
                summary["notes"].append(f"fetched {len(fetched)} job description(s) the store lacked")
                store_descriptions([{"job_id": k, "description": v} for k, v in fetched.items()],
                                   Path(descriptions_path or DESCRIPTIONS_PATH))
                for k, v in fetched.items():
                    store[k] = {"job_id": k, "description": v}

        cache: dict = {}

        def one(job):
            portal, i, row = job
            base, why = base_for_row(row, cfg)
            if base is None:
                return portal, i, {"job_id": row.get("job_id"), "status": "skipped", "reason": why}
            desc = row.get("description") or (store.get(str(row.get("job_id"))) or {}).get("description", "")
            try:
                return portal, i, build_for_row(row, desc, base, out_root, pool, vocab, run_id, cache,
                                                core=core, breadth=breadth, swap=swap, cfg=cfg)
            except Exception as exc:  # one bad row never stops the rest
                # A crash after a compile could leave an unrecorded PDF, which
                # the invariant would then flag on every later run.
                shutil.rmtree(Path(out_root) / slug(row.get("job_id", "")), ignore_errors=True)
                return portal, i, {"job_id": row.get("job_id"), "status": "fallback",
                                   "reason": f"{type(exc).__name__}: {exc}"}

        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            results = list(ex.map(one, jobs))

        entries = []
        new_slices = {p: [dict(r) for r in rows] for p, rows in slices.items()}
        for portal, i, m in results:
            status = m.get("status", "skipped")
            summary[status] = summary.get(status, 0) + 1
            for u in m.get("unmatched", []):
                summary["unmatched"][u] = summary["unmatched"].get(u, 0) + 1
            if status != "tailored":
                for g in m.get("gates_failed") or []:
                    summary["gates_failed"][g] = summary["gates_failed"].get(g, 0) + 1
            elif m.get("dropped"):
                summary["dropped"] += 1
            row = new_slices[portal][i]
            row["ats_keywords"] = _short(m)
            if status == "tailored":
                row["resume_base_pdf"] = row.get("resume_pdf", "")
                row["resume_pdf"] = m["pdf"]
            entries.append(dict({k: m.get(k) for k in (
                "job_id", "company", "title", "status", "reason", "profile", "base_variant",
                "base_pdf", "pdf", "sha256", "size", "front_loaded", "added", "dropped",
                "core_kept", "unmatched", "gates_failed")},
                           gates={k: bool(v.get("pass")) for k, v in (m.get("gates") or {}).items()}))
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / RUN_MANIFEST_NAME).write_text(json.dumps(
            {"run_id": run_id, "built_at": _dt.datetime.now().isoformat(timespec="seconds"),
             "out_root": str(out_root), "swap": swap, "core": sorted(core),
             "entries": entries}, indent=2) + "\n", encoding="utf-8")
        return new_slices, summary
    except Exception as exc:
        summary["notes"].append(f"ATS keyword tailoring failed, base resumes kept: "
                                f"{type(exc).__name__}: {exc}")
        return slices, summary


def summary_notes(summary: dict) -> list[str]:
    notes = list(summary.get("notes", []))
    built = sum(summary.get(k, 0) for k in ("tailored", "fallback", "no_match", "unchanged", "skipped"))
    if built:
        notes.append(f"ATS keywords: {summary.get('tailored', 0)} resume(s) tailored, "
                     f"{summary.get('fallback', 0)} fell back, {summary.get('no_match', 0)} no match, "
                     f"{summary.get('unchanged', 0)} already in order, {summary.get('skipped', 0)} skipped")
    if summary.get("dropped"):
        notes.append(f"ATS keywords: {summary['dropped']} tailored resume(s) swapped out optional skills "
                     "the posting did not mention (core skills never)")
    gf = sorted((summary.get("gates_failed") or {}).items(), key=lambda kv: (-kv[1], kv[0]))
    if gf:
        notes.append("ATS keywords: format gates that sent the base resume instead: "
                     + ", ".join(f"{k} ×{n}" for k, n in gf))
    top = sorted(summary.get("unmatched", {}).items(), key=lambda kv: (-kv[1], kv[0]))[:15]
    if top:
        notes.append("posting keywords NOT in your skills pool (never added): "
                     + ", ".join(f"{k} ×{n}" for k, n in top))
    return notes


def run_manifest(run_dir: Path) -> dict | None:
    try:
        return json.loads((Path(run_dir) / RUN_MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def job_manifest(job_id: str, out_root: Path | None = None) -> dict | None:
    try:
        return json.loads((Path(out_root or TAILORED_DIR) / slug(job_id) / MANIFEST_NAME)
                          .read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def keywords_line(row: dict, out_root: Path | None = None) -> str:
    """One short Telegram line: which keywords this company's resume led with.

    Empty when the base resume went (nothing was tailored)."""
    info = row.get("ats_keywords")
    if not isinstance(info, dict):
        if out_root is None and _under_test_runner():
            return ""  # never read the real out/resumes from a test
        m = job_manifest(str(row.get("job_id") or ""), out_root)
        info = _short(m) if m else None
    if not info or info.get("status") != "tailored":
        return ""
    added = list(info.get("added") or [])
    front = [x for x in info.get("front_loaded") or [] if x not in added][:6]
    line = "ATS keywords: " + (", ".join(front) or "-")
    if added:
        line += f" (+{', '.join(added[:4])})"
    return line


# ---------------------------------------------------------------------------
# For the anti-fabrication invariant
# ---------------------------------------------------------------------------


def _under(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def tailored_violations(run_dir: Path, slice_rows: list[dict], out_root: Path | None = None) -> list[str]:
    """Tailored PDFs are accepted only if this run's builder listed them."""
    out_root = Path(out_root or TAILORED_DIR)
    out: list[str] = []
    rm = run_manifest(run_dir) or {}
    listed = {str(Path(e["pdf"]).resolve()): e for e in rm.get("entries", [])
              if e.get("status") == "tailored" and e.get("pdf")}
    for e in listed.values():
        p = Path(e["pdf"])
        if sha256_file(p) != e.get("sha256"):
            out.append(f"tailored resume {p.parent.name}/{p.name} changed after it was built")
    for r in slice_rows:
        pdf = str(r.get("resume_pdf") or "")
        if not pdf or not _under(Path(pdf), out_root):
            continue
        e = listed.get(str(Path(pdf).resolve()))
        name = f"{Path(pdf).parent.name}/{Path(pdf).name}"
        if e is None:
            out.append(f"slice row {r.get('job_id')} uploads {name}, which this run's builder did not produce")
            continue
        try:
            size = Path(pdf).stat().st_size
        except OSError:
            out.append(f"tailored resume {name} is missing")
            continue
        if size != e.get("size"):
            out.append(f"tailored resume {name} is {size:,} bytes, the manifest says {e.get('size')}")
        want_base = str(r.get("application_profile") or "")
        if e.get("profile") != want_base:
            out.append(f"slice row {r.get('job_id')} ({want_base or 'no profile'}) uploads a "
                       f"resume built from the {e.get('profile')} profile's base")
    if out_root.exists():
        for pdf in out_root.glob("*/*.pdf"):
            m = None
            try:
                m = json.loads((pdf.parent / MANIFEST_NAME).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            if not m or m.get("status") != "tailored" or not m.get("pdf") \
                    or Path(m["pdf"]).resolve() != pdf.resolve() or m.get("sha256") != sha256_file(pdf):
                out.append(f"{pdf.parent.name}/{pdf.name} in out/resumes/tailored is not a recorded build")
    return out


# ---------------------------------------------------------------------------
# Pool provenance check
# ---------------------------------------------------------------------------


def _source_texts(source_dir: Path) -> dict[str, str]:
    """Every resume source in `source_dir`: each .tex with a Skills section,
    comment lines removed. Shared macro files (no Skills section) are not
    resumes and are left out."""
    out = {}
    for p in sorted(Path(source_dir).glob("*.tex")):
        text = p.read_text(encoding="utf-8")
        text = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("%"))
        if skills_section(text):
            out[p.name] = text
    return out


def source_items(source_dir: Path) -> dict[str, set[str]]:
    """Every Skills item and project-header tech item -> the files naming it."""
    items: dict[str, set[str]] = {}
    for name, text in _source_texts(source_dir).items():
        for sl in skill_lists(text):
            for it in sl.items:
                items.setdefault(it, set()).add(f"{name}:Skills")
        for m in re.finditer(r"\\projecttitle(?:plain|one)?\{([^}]*)\}\{([^}]*)\}", text):
            if m.group(1) == "Name":
                continue
            for it in split_items(m.group(2)):
                items.setdefault(it, set()).add(f"{name}:{m.group(1)}")
    return items


def pool_check(source_dir: Path, pool: list[Term] | None = None) -> dict:
    """(a) pool entries not traceable to any source text -- must be empty;
    (b) source items no pool entry covers -- review, maybe add."""
    pool = pool if pool is not None else load_pool(approved_path=Path("/nonexistent/approved.yml"))
    corpus = _plain("\n".join(_source_texts(source_dir).values()))
    untraced = [c.term.name for c in _compile_terms(pool)
                if not ((c.cs_plain and c.cs_plain.search(corpus))
                        or (c.ci_plain and c.ci_plain.search(corpus)))]
    items = source_items(source_dir)
    uncovered = sorted(it for it in items if not item_terms(it, pool))
    return {"pool_size": len(pool), "untraced": untraced, "uncovered": uncovered,
            "source_items": len(items)}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _cli_source_dir(arg: str | None) -> Path | None:
    if arg:
        return Path(arg).expanduser()
    d = settings().tex_dir
    if d is None:
        print("no source directory: pass --source-dir or set resume_tailoring.tex_dir in "
              "profile/search.yml", file=sys.stderr)
    return d


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m jobbot.ats_keywords")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pc = sub.add_parser("pool-check", help="prove every pool skill traces to your resume sources")
    pc.add_argument("--source-dir")
    apv = sub.add_parser("approve", help="approve a skill (profile/skills_approved.yml)")
    apv.add_argument("name")
    apv.add_argument("--alias", action="append", default=[])
    apv.add_argument("--category", default="other")
    apv.add_argument("--note", default="")
    sh = sub.add_parser("show", help="print a job's tailoring manifest")
    sh.add_argument("job_id")
    cp = sub.add_parser("core-propose", help="the deterministic default for skills_core.yml")
    cp.add_argument("--source-dir")
    cp.add_argument("--min-sources", type=int, default=None,
                    help="default: three quarters of the resume sources")
    cp.add_argument("--base", help="the .tex whose Skills groups lead (default: the full-time source)")
    a = ap.parse_args(argv)

    if a.cmd == "core-propose":
        from .tailor import VARIANT_PROFILE

        src = _cli_source_dir(a.source_dir)
        if src is None:
            return 2
        pool = load_pool(approved_path=Path("/nonexistent/approved.yml"))
        base = Path(a.base).expanduser() if a.base else settings().sources.get(VARIANT_PROFILE)
        r = propose_core(src, pool, min_sources=a.min_sources, base_tex=base)
        print(f"in >= {r['min_sources']} of {r['sources']} resumes' Skills: "
              + ", ".join(f"{k} {r['breadth'][k]}/{r['sources']}" for k in r["wide"]))
        if base:
            print(f"first 2 of each {Path(base).name} Skills group: " + ", ".join(r["lead"]))
        print("proposed core: " + ", ".join(r["core"]))
        current = load_core(pool)
        if set(r["core"]) != current:
            print(f"skills_core.yml differs: +{sorted(set(r['core']) - current)} "
                  f"-{sorted(current - set(r['core']))}")
        return 0

    if a.cmd == "pool-check":
        src = _cli_source_dir(a.source_dir)
        if src is None:
            return 2
        r = pool_check(src)
        print(f"pool: {r['pool_size']} skills; source items: {r['source_items']}")
        print(f"untraced pool entries ({len(r['untraced'])}): {', '.join(r['untraced']) or 'none'}")
        print(f"source items no entry covers ({len(r['uncovered'])}): "
              f"{' | '.join(r['uncovered']) or 'none'}")
        return 1 if r["untraced"] else 0
    if a.cmd == "approve":
        ok = approve_skill(a.name, a.alias, a.category, a.note)
        print(f"approved {a.name!r}" if ok else f"{a.name!r} was already approved")
        return 0
    if a.cmd == "show":
        m = job_manifest(a.job_id)
        print(json.dumps(m, indent=2) if m else f"no manifest for {a.job_id}")
        return 0 if m else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
