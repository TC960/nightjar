"""The do-not-apply list: companies and title phrases the candidate never wants applied to.

## Why this exists

"Never apply to Palantir" or "stop applying to quant roles" become entries
here (`add()` / `remove()`), and the apply phase
(`orchestrator.phases.apply.build_slices`) drops every queued row an active
entry matches before any worker sees it.

Blocking can only ever *reduce* applications. A wrong entry costs a missed
job for a night, never a false statement in the candidate's name, which is
why a block may be applied without asking. The queue file
(`data/personal_applications.jsonl`) is never rewritten: rows are filtered in
memory and the dropped ones are written to the run directory, so the
invariant "queue unchanged during apply" still holds.

## Storage

`profile/do_not_apply.jsonl` (gitignored with the rest of `profile/`) is an
append-only event log, replayed into the active set:

    {"op": "add", "id": "B3", "company": "Palantir", "title_phrases": [],
     "reason": "...", "added_at": "2026-09-26T03:31:02", "source": "cli"}
    {"op": "remove", "id": "B3", "at": "2026-09-27T03:30:40", "source": "cli"}

A missing file is an empty list; an unreadable line is skipped. Nothing here
edits or deletes a line once written.

## Matching

- company: `h1b._norm(row company) == h1b._norm(entry company)`, or the row's
  normalised name starts with the entry's plus a space. "Palantir" blocks
  "Palantir Technologies Inc."; "DoorDash" blocks "DoorDash USA"; "Door"
  does not block "DoorDash".
- title phrases: whole-word phrase match on the lowercased, punctuation-blind
  title. "quant" blocks "Quant Developer" and "Sr. Quant - Trading", not
  "Quantum Engineer" or "Quantitative Analyst" (list "quantitative"
  separately). Phrases are OR'ed.
- an entry with both a company and phrases matches only when both do. An
  entry with neither matches nothing.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

from jobbot import h1b

_ROOT = Path(__file__).resolve().parents[1]
PATH = _ROOT / "profile" / "do_not_apply.jsonl"

#: Shortest title phrase accepted, after normalisation. Two letters ("ml",
#: "qa") would match far more than anyone means.
MIN_PHRASE_LEN = 3


@dataclass
class Entry:
    id: str                         # "B<n>"
    company: str = ""
    title_phrases: list[str] = field(default_factory=list)
    reason: str = ""
    added_at: str = ""
    source: str = ""                # e.g. "cli"


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------


def _norm_text(text: str) -> str:
    """Lowercase and punctuation-blind; the same rule as attempts._norm_title."""
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _norm_company(company: str) -> str:
    return h1b._norm((company or "").strip())


def _norm_phrases(phrases: Iterable[str]) -> list[str]:
    """Normalised, non-empty, de-duplicated, order kept."""
    if isinstance(phrases, str):
        phrases = [phrases]
    out: list[str] = []
    for p in phrases or ():
        n = _norm_text(str(p))
        if n and n not in out:
            out.append(n)
    return out


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _path(path: Path | None) -> Path:
    # Read the module global at call time so tests can repoint PATH.
    return Path(path) if path is not None else PATH


def _events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    events: list[dict] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict) and isinstance(ev.get("id"), str) and ev.get("op") in ("add", "remove"):
            events.append(ev)
    return events


def _append(path: Path, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
    with open(path, "ab+") as fh:
        # A torn last line (crash mid-write) must not swallow this event.
        end = fh.seek(0, os.SEEK_END)
        if end > 0:
            fh.seek(end - 1)
            if fh.read(1) != b"\n":
                data = b"\n" + data
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def _id_num(entry_id: str) -> int:
    m = re.fullmatch(r"B(\d+)", entry_id or "")
    return int(m.group(1)) if m else 0


def _entry_from(ev: dict) -> Entry | None:
    company = ev.get("company") if isinstance(ev.get("company"), str) else ""
    raw = ev.get("title_phrases")
    phrases = _norm_phrases(raw if isinstance(raw, list) else [])
    company = company.strip()
    if not _norm_company(company) and not phrases:
        return None
    return Entry(
        id=ev["id"],
        company=company,
        title_phrases=phrases,
        reason=str(ev.get("reason") or ""),
        added_at=str(ev.get("added_at") or ""),
        source=str(ev.get("source") or ""),
    )


def entries(path: Path | None = None) -> list[Entry]:
    """Active entries, in the order they were added, after replaying removes."""
    active: dict[str, Entry] = {}
    for ev in _events(_path(path)):
        if ev["op"] == "add":
            e = _entry_from(ev)
            if e is not None:
                active[e.id] = e
        else:
            active.pop(ev["id"], None)
    return list(active.values())


def find(company: str = "", title_phrases: Iterable[str] = (),
         path: Path | None = None) -> Entry | None:
    """The active entry with the same normalised company and phrase set, if any."""
    want_c = _norm_company(company)
    want_p = set(_norm_phrases(title_phrases))
    for e in entries(path):
        if _norm_company(e.company) == want_c and set(e.title_phrases) == want_p:
            return e
    return None


def add(company: str = "", title_phrases: Iterable[str] = (), reason: str = "",
        source: str = "", path: Path | None = None) -> Entry:
    """Add an entry and return it; an identical active entry is returned as is.

    ValueError when there is neither a company nor a phrase, or when a phrase
    is shorter than MIN_PHRASE_LEN characters after normalisation.
    """
    p = _path(path)
    company = (company or "").strip()
    phrases = _norm_phrases(title_phrases)
    if not _norm_company(company):
        company = ""
    if not company and not phrases:
        raise ValueError("a do-not-apply entry needs a company or a title phrase")
    short = [ph for ph in phrases if len(ph) < MIN_PHRASE_LEN]
    if short:
        raise ValueError(f"title phrase too short (min {MIN_PHRASE_LEN} chars): {short}")

    existing = find(company, phrases, path=p)
    if existing is not None:
        return existing

    next_n = max((_id_num(ev["id"]) for ev in _events(p)), default=0) + 1
    entry = Entry(
        id=f"B{next_n}",
        company=company,
        title_phrases=phrases,
        reason=(reason or "").strip(),
        added_at=datetime.now().isoformat(timespec="seconds"),
        source=(source or "").strip(),
    )
    _append(p, {"op": "add", "id": entry.id, "company": entry.company,
                "title_phrases": entry.title_phrases, "reason": entry.reason,
                "added_at": entry.added_at, "source": entry.source})
    return entry


def remove(entry_id: str, source: str = "", path: Path | None = None) -> bool:
    """Deactivate an entry. False (and nothing written) if it is not active."""
    p = _path(path)
    entry_id = (entry_id or "").strip()
    if not any(e.id == entry_id for e in entries(p)):
        return False
    _append(p, {"op": "remove", "id": entry_id,
                "at": datetime.now().isoformat(timespec="seconds"),
                "source": (source or "").strip()})
    return True


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def _company_matches(row_company: str, entry_company: str) -> bool:
    want = _norm_company(entry_company)
    have = _norm_company(row_company)
    if not want or not have:
        return False
    return have == want or have.startswith(want + " ")


def _title_matches(title: str, phrases: list[str]) -> bool:
    padded = f" {_norm_text(title)} "
    return any(f" {ph} " in padded for ph in _norm_phrases(phrases))


def matches(row: dict, entry: Entry) -> bool:
    has_company = bool(_norm_company(entry.company))
    has_phrases = bool(_norm_phrases(entry.title_phrases))
    if not has_company and not has_phrases:
        return False
    if has_company and not _company_matches(str(row.get("company") or ""), entry.company):
        return False
    if has_phrases and not _title_matches(str(row.get("title") or ""), entry.title_phrases):
        return False
    return True


def blocked_by(row: dict, active: list[Entry]) -> Entry | None:
    for e in active:
        if matches(row, e):
            return e
    return None


def filter_rows(rows: list[dict], active: list[Entry] | None = None
                ) -> tuple[list[dict], list[tuple[dict, Entry]]]:
    """(kept rows, [(dropped row, the entry that blocked it)]). Order kept.

    With `active` None the list is read from PATH; that read may raise
    OSError, and callers that must not fail decide what to do about it.
    """
    if active is None:
        active = entries()
    if not active:
        return list(rows), []
    kept: list[dict] = []
    dropped: list[tuple[dict, Entry]] = []
    for row in rows:
        e = blocked_by(row, active)
        if e is None:
            kept.append(row)
        else:
            dropped.append((row, e))
    return kept, dropped


def describe(entry: Entry) -> str:
    """'company "Palantir"', 'titles "quant", "quantitative"', or both joined by ' + '."""
    parts = []
    if entry.company:
        parts.append(f'company "{entry.company}"')
    if entry.title_phrases:
        parts.append("titles " + ", ".join(f'"{p}"' for p in entry.title_phrases))
    return " + ".join(parts)
