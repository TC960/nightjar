"""Hard format gates: a tailored resume must look exactly like its base.

A tailored resume that runs to two pages or shifts its formatting is worse
than no tailoring at all. Only the Skills section's comma lists may change
(ats_keywords), so everything the reader or an ATS parser sees must be where
the base put it:

* exactly one page (pdfinfo; checked by the builder);
* no Overfull \\hbox in the tailored LaTeX log that the base build lacks;
* every Skills list starts and ends on the same rendered lines as in the
  base -- no new wraps (pdftotext -tsv word boxes);
* every line outside the Skills lists -- each section heading, each bullet,
  the header -- at the same page position (y and x within TOL_PT) with the
  same text;
* the same fonts (pdffonts, subset prefixes ignored);
* a bottom margin no smaller than the base's.

Measurement uses `pdftotext -tsv` (word boxes): `pdftotext -bbox` aborts on
these PDFs (poppler 26.04, FontAwesome glyphs). A tool that fails, or a
Skills section that cannot be located, fails the gate: when in doubt the base
resume is sent. Never raises.
"""
from __future__ import annotations

import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

#: Position tolerance, PDF points (1/72 in). Identical layouts agree to 0.01.
TOL_PT = 0.5
#: Words whose tops differ by less than this are on one rendered line.
_SAME_LINE_PT = 2.5
#: Characters left unused at the end of a line when turning slack into a budget.
_BUDGET_MARGIN_CHARS = 2


@dataclass
class Word:
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


@dataclass
class Line:
    y: float
    x0: float
    x1: float
    bottom: float
    text: str


@dataclass
class Measure:
    lines: list[Line] = field(default_factory=list)
    pages: int = 0
    region: tuple[int, int] | None = None       # Skills list lines: [start, end) in `lines`
    groups: list[tuple[int, int]] | None = None  # per list: first/last line, relative to region
    owns_line_end: list[bool] = field(default_factory=list)
    bottom: float = 0.0
    right_edge: float = 0.0
    char_w: float = 0.0
    fonts: list[str] | None = None
    error: str = ""

    def to_json(self) -> dict:
        return {"pages": self.pages, "region": list(self.region) if self.region else None,
                "groups": [list(g) for g in self.groups] if self.groups is not None else None,
                "bottom": round(self.bottom, 2), "fonts": self.fonts, "error": self.error}


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def pdf_words(pdf: Path) -> tuple[list[Word], int] | None:
    """Page-1 words from `pdftotext -tsv`, plus the page count it saw."""
    try:
        p = subprocess.run(["pdftotext", "-tsv", "-enc", "UTF-8", str(pdf), "-"],
                           capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if p.returncode != 0:
        return None
    return parse_tsv(p.stdout)


def parse_tsv(tsv: str) -> tuple[list[Word], int]:
    words, pages = [], 0
    for row in tsv.splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12:
            continue
        try:
            level, page = int(c[0]), int(c[1])
            left, top, width, height = map(float, c[6:10])
        except ValueError:
            continue
        pages = max(pages, page)
        text = "\t".join(c[11:]).strip()
        if level != 5 or page != 1 or not text or text.startswith("###"):
            continue
        words.append(Word(left, top, left + width, top + height, text))
    return words, pages


def lines_of(words: list[Word]) -> list[Line]:
    out: list[list[Word]] = []
    for w in sorted(words, key=lambda w: (w.y0, w.x0)):
        if out and abs(w.y0 - out[-1][0].y0) <= _SAME_LINE_PT:
            out[-1].append(w)
        else:
            out.append([w])
    lines = []
    for ws in out:
        ws.sort(key=lambda w: w.x0)
        lines.append(Line(y=min(w.y0 for w in ws), x0=ws[0].x0, x1=max(w.x1 for w in ws),
                          bottom=max(w.y1 for w in ws), text=" ".join(w.text for w in ws)))
    return lines


def pdf_fonts(pdf: Path) -> list[str] | None:
    try:
        p = subprocess.run(["pdffonts", str(pdf)], capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if p.returncode != 0:
        return None
    return parse_pdffonts(p.stdout)


def parse_pdffonts(out: str) -> list[str] | None:
    """Sorted unique "name|type|encoding|emb", subset prefix (ABCDEF+) dropped.

    Parsed from the right: the last five columns (emb sub uni, object id,
    generation) and the encoding are single tokens, the type may be two
    ("Type 1", "CID Type 0C"), and a font name has no spaces."""
    rows = out.splitlines()
    if len(rows) < 2 or not rows[1].startswith("-"):
        return None
    fonts = set()
    for r in rows[2:]:
        tok = r.split()
        if len(tok) < 8:
            continue
        name = re.sub(r"^[A-Z]{6}\+", "", tok[0])
        fonts.add(f"{name}|{' '.join(tok[1:-6])}|{tok[-6]}|{tok[-5]}")
    return sorted(fonts)


_OVERFULL = re.compile(r"^Overfull \\hbox \(([\d.]+)pt too wide\) (.*?)(?: at lines? (\d+(?:--\d+)?))?$", re.M)


def overfull_hboxes(log_text: str | None) -> list[str]:
    """Overfull \\hbox warnings, keyed by where they are ("in paragraph at
    lines 55--57"), not by how wide: a Skills-only change keeps line numbers."""
    return [f"{m.group(2)} {m.group(3) or ''}".strip() for m in _OVERFULL.finditer(log_text or "")]


def read_log(pdf: Path) -> str | None:
    try:
        return Path(pdf).with_suffix(".log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


# ---------------------------------------------------------------------------
# Measuring one PDF
# ---------------------------------------------------------------------------


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace(r"\&", "&")).strip()


def _is_heading(line: Line, title: str) -> bool:
    t = _norm(title)
    return bool(t) and re.fullmatch(rf"(?:\d+(?:\.\d+)*\s+)?{re.escape(t)}", _norm(line.text)) is not None


def measure(pdf: Path, skills_title: str, next_title: str, labels: list[str],
            words: tuple[list[Word], int] | None = None, fonts: list[str] | None = None) -> Measure:
    """Lines, the Skills region, each list's line span, margins and fonts."""
    got = words if words is not None else pdf_words(pdf)
    m = Measure()
    if got is None:
        m.error = "pdftotext -tsv failed"
        return m
    ws, m.pages = got
    m.lines = lines_of(ws)
    m.fonts = fonts if fonts is not None else pdf_fonts(pdf)
    if not m.lines:
        m.error = "no text on page 1"
        return m
    m.bottom = max(l.bottom for l in m.lines)
    m.right_edge = max(l.x1 for l in m.lines)
    i = next((k for k, l in enumerate(m.lines) if _is_heading(l, skills_title)), None)
    if i is None:
        m.error = f"heading {skills_title!r} not found"
        return m
    j = next((k for k in range(i + 1, len(m.lines)) if _is_heading(m.lines[k], next_title)), None) \
        if next_title else len(m.lines)
    if j is None:
        m.error = f"heading {next_title!r} not found after Skills"
        return m
    m.region = (i + 1, j)
    region = m.lines[i + 1:j]
    if not region:
        m.error = "empty Skills region"
        return m
    m.char_w = sum((l.x1 - l.x0) for l in region) / max(1, sum(len(l.text) for l in region))

    if not any(labels):  # one flat list
        m.groups, m.owns_line_end = [(0, len(region) - 1)], [True]
        return m
    starts, at_line_start = [], []
    k = 0
    for lab in labels:
        needle = _norm(lab) + ":"
        rx = re.compile(rf"(?:^|\s|•)\s*{re.escape(needle)}")
        while k < len(region) and not rx.search(region[k].text):
            k += 1
        if k >= len(region):
            m.error = f"Skills label {needle!r} not found in the PDF"
            m.groups = None
            return m
        starts.append(k)
        at_line_start.append(_norm(region[k].text).startswith(needle))
    groups, owns = [], []
    for g, s in enumerate(starts):
        if g + 1 < len(starts):
            # The next list starting its own line means this one ends the line
            # before; starting mid-line (\skillsep) means they share it.
            nxt = starts[g + 1]
            end = nxt - 1 if at_line_start[g + 1] else nxt
            owns.append(at_line_start[g + 1])
        else:
            end = len(region) - 1
            owns.append(True)
        groups.append((s, max(s, end)))
    m.groups, m.owns_line_end = groups, owns
    return m


def budgets(base: Measure, list_lengths: list[int]) -> dict[int, int] | None:
    """Characters each Skills list may use and still end on the same line:
    its base length plus the unused width at the end of its last line, when
    that line ends with this list. None when the base could not be measured."""
    if base.error or base.groups is None or base.region is None or len(base.groups) != len(list_lengths) \
            or base.char_w <= 0:
        return None
    region = base.lines[base.region[0]:base.region[1]]
    out = {}
    for gi, ((_, last), n) in enumerate(zip(base.groups, list_lengths)):
        extra = 0
        if base.owns_line_end[gi]:
            slack = base.right_edge - region[last].x1
            extra = max(0, int(slack / base.char_w) - _BUDGET_MARGIN_CHARS)
        out[gi] = n + extra
    return out


# ---------------------------------------------------------------------------
# The gates
# ---------------------------------------------------------------------------


def _outside(m: Measure) -> list[Line]:
    a, b = m.region
    return m.lines[:a] + m.lines[b:]


def compare(base: Measure, new: Measure, base_overfull: list[str] | None,
            new_overfull: list[str] | None) -> dict[str, dict]:
    """{gate: {"pass": bool, ...details}} for every format gate."""
    g: dict[str, dict] = {}

    if new_overfull is None or base_overfull is None:
        g["overfull_hbox"] = {"pass": False, "why": "LaTeX log unavailable"}
    else:
        extra = Counter(new_overfull) - Counter(base_overfull)
        g["overfull_hbox"] = {"pass": not extra, "new": sorted(extra.elements()),
                              "base_count": len(base_overfull)}

    measured = not base.error and not new.error and base.region and new.region
    if not measured:
        why = base.error or new.error or "Skills region not found"
        for k in ("skills_lines", "layout", "bottom_margin"):
            g[k] = {"pass": False, "why": why}
    else:
        if base.groups is None or new.groups is None or len(base.groups) != len(new.groups):
            g["skills_lines"] = {"pass": False, "why": "Skills lists could not be mapped to lines"}
        else:
            wrapped = [i for i, (a, b) in enumerate(zip(base.groups, new.groups)) if a != b]
            same_total = (base.region[1] - base.region[0]) == (new.region[1] - new.region[0])
            g["skills_lines"] = {"pass": not wrapped and same_total, "wrapped": wrapped,
                                 "base": [list(x) for x in base.groups],
                                 "tailored": [list(x) for x in new.groups]}
        bo, no = _outside(base), _outside(new)
        bad = None
        if len(bo) != len(no):
            bad = f"{len(no)} lines outside Skills, base has {len(bo)}"
        else:
            for a, b in zip(bo, no):
                if a.text != b.text or abs(a.y - b.y) > TOL_PT or abs(a.x0 - b.x0) > TOL_PT:
                    bad = (f"{b.text[:50]!r} at y={b.y:.2f} x={b.x0:.2f}; base {a.text[:50]!r} "
                           f"at y={a.y:.2f} x={a.x0:.2f}")
                    break
        g["layout"] = {"pass": bad is None, "lines_checked": len(bo), **({"first_diff": bad} if bad else {})}
        g["bottom_margin"] = {"pass": new.bottom <= base.bottom + TOL_PT,
                              "base_bottom": round(base.bottom, 2), "tailored_bottom": round(new.bottom, 2)}

    if base.fonts is None or new.fonts is None:
        g["fonts"] = {"pass": False, "why": "pdffonts failed"}
    else:
        g["fonts"] = {"pass": base.fonts == new.fonts,
                      **({} if base.fonts == new.fonts else
                         {"added": sorted(set(new.fonts) - set(base.fonts)),
                          "missing": sorted(set(base.fonts) - set(new.fonts))})}
    return g
