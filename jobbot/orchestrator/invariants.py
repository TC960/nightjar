"""Checks the orchestrator runs between phases. Agents never see them.

Each one encodes something that has already gone wrong once: a fabricated
resume file, a ledger overwritten, a queue rewritten mid-run, a secret
leaking into a note.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import contracts as C


def file_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except Exception:
        return ""


def _rows(path: Path) -> list[dict]:
    try:
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except Exception:
        return []


def _sent_keys(rows: list[dict]) -> set[tuple[str, str]]:
    return {(str(r.get("job_id", "")), str(r.get("submitted_at", ""))) for r in rows}


@dataclass(frozen=True)
class FileSnap:
    size: int
    sha256: str
    mtime: float


def _profile_resumes() -> list[tuple[str, Path | None]]:
    """(application profile, its resume_pdf) for every profile the run applies
    with (search.yml `apply_profiles`). Read at call time, so a test or a
    re-onboarded profile is picked up; empty when the profile cannot load
    (preflight reports that itself)."""
    from jobbot import profile

    try:
        profs = profile.application_profiles()
        names = profile.apply_profiles()
    except profile.ProfileError:
        return []
    out = []
    for name in names:
        resume = (profs.get(name) or {}).get("resume_pdf")
        out.append((name, Path(resume) if resume else None))
    return out


def _base_files() -> tuple[Path, ...]:
    """The base resumes agents upload, one per application profile, deduped.
    They are the candidate's own files: no code creates or edits one."""
    seen: list[Path] = []
    for _, path in _profile_resumes():
        if path is not None and path not in seen:
            seen.append(path)
    return tuple(seen)


def snapshot_bases() -> dict[Path, FileSnap | None]:
    """Size, sha256 and mtime of each base file as it stands now; None if missing."""
    snap: dict[Path, FileSnap | None] = {}
    for path in _base_files():
        try:
            st = path.stat()
            snap[path] = FileSnap(st.st_size, hashlib.sha256(path.read_bytes()).hexdigest(), st.st_mtime)
        except OSError:
            snap[path] = None
    return snap


@dataclass
class Baseline:
    sent_keys: set[tuple[str, str]] = field(default_factory=set)
    queue_hash: str = ""  # set at the end of discover
    #: The base files as they stood once preflight had checked them. Empty
    #: means no snapshot, so no between-phase base check.
    bases: dict[Path, FileSnap | None] = field(default_factory=dict)
    #: sent.jsonl keys already reported as written from outside this run.
    outside_seen: set[tuple[str, str]] = field(default_factory=set)


def baseline() -> Baseline:
    """The ledger at run start, plus a first base snapshot. The runner takes
    the base snapshot again right after preflight passes."""
    return Baseline(sent_keys=_sent_keys(_rows(C.SENT)), bases=snapshot_bases())


def _label(path) -> str:
    """The path relative to the repo when it is inside it, else as given."""
    path = Path(path)
    try:
        return str(path.relative_to(C.ROOT))
    except ValueError:
        return str(path)


def base_resume_violations() -> list[str]:
    """Each base resume exists and is a PDF. Shared with preflight, so a
    missing or swapped base fails the run before any worker starts.

    A forged resume once reached a form: an agent wrote a file of its own
    where the real one should have been. Nothing in the pipeline creates a
    base resume, so a missing one is never "regenerated"; preflight stops and
    says which. Between phases `_base_changes` then holds every base to the
    bytes preflight passed.
    """
    out = []
    for name, path in _profile_resumes():
        if path is None:
            out.append(f"search.yml application_profiles.{name} has no resume_pdf "
                       "(agents would have no resume to upload)")
            continue
        try:
            with path.open("rb") as fh:
                head = fh.read(5)
        except FileNotFoundError:
            out.append(f"{_label(path)} is missing (resume_pdf of application profile {name}); "
                       "put your resume there (ONBOARDING.md) -- code never creates one")
            continue
        except OSError as exc:
            out.append(f"{_label(path)} cannot be read: {exc}")
            continue
        if head != b"%PDF-":
            out.append(f"{_label(path)} is not a PDF (resume_pdf of application profile {name})")
    return out


#: Kept under its old name: preflight and tests import or patch it.
_size_violations = base_resume_violations


def _base_changes(base: Baseline) -> list[str]:
    """Between phases, each base file against the run's own snapshot.

    Not against anything fixed at import time: a check that compared real
    files with constants loaded when the process started once failed a night
    over a genuine file that had been legitimately rebuilt. Here a file is held
    to what preflight passed, and a file rewritten mid-run is named as exactly
    that. Same bytes with a new mtime (an identical rebuild) is not a change.
    """
    out = []
    for path, was in base.bases.items():
        label = _label(path)
        try:
            st = path.stat()
        except OSError:
            # Missing then and now is no change: whether a run may go on
            # without that file (prepare mode on the example) was preflight's call.
            if was is not None:
                out.append(f"{label} is missing ({was.size:,} bytes at run start)")
            continue
        if was is None:
            out.append(f"{label} appeared during the run ({st.st_size:,} bytes) — "
                       "something wrote a base resume mid-run")
            continue
        if file_hash(path) == was.sha256:
            continue
        when = datetime.fromtimestamp(st.st_mtime).strftime("%H:%M:%S")
        sizes = (f"same size, {st.st_size:,} bytes, different sha256" if st.st_size == was.size
                 else f"{was.size:,} → {st.st_size:,} bytes")
        out.append(f"{label} changed during the run ({sizes}, rewritten {when}) — "
                   "something rewrote a base resume mid-run")
    return out


def _tailored_violations(run_id: str) -> list[str]:
    """Keyword-tailored resumes (docs/ats-keywords.md) have no fixed size, so
    they are accepted only if this run's builder listed them in
    out/runs/<run_id>/ats_keywords.json with a matching sha256 and size, and
    every PDF under out/resumes/tailored/ is a recorded build."""
    from jobbot import ats_keywords

    rows: list[dict] = []
    d = C.slices_dir(run_id)
    if d.exists():
        for p in sorted(d.glob("*.jsonl")):
            rows += _rows(p)
    try:
        return ats_keywords.tailored_violations(C.run_dir(run_id), rows, C.RESUMES_TAILORED)
    except Exception as exc:
        return [f"could not check tailored resumes: {type(exc).__name__}: {exc}"]


def _sent_violations(base: Baseline) -> list[str]:
    now = _sent_keys(_rows(C.SENT))
    lost = base.sent_keys - now
    if lost:
        ids = ", ".join(sorted(j for j, _ in lost)[:10])
        return [f"sent.jsonl lost {len(lost)} row(s) present at run start: {ids}"]
    return []


def _verified_here(run_id: str) -> set[str]:
    """job_ids this run's verify phase verified: the only rows it may add to
    sent.jsonl (verify writes verified.jsonl before it calls record_sent)."""
    return {str(r.get("job_id", "")) for r in _rows(C.run_dir(run_id) / "verified.jsonl")
            if r.get("verdict") == "verified"}


def outside_writes(base: Baseline, run_id: str) -> list[str]:
    """Warnings, never violations: sent.jsonl rows added since run start that
    this run's verify phase did not write. Each row is reported once.

    The ledger once gained a row while a run's apply phase was skipped --
    another session applying without the lock. The row may be perfectly real,
    so the run carries on; the operator should still hear about it, because
    two drivers at once is how dedup and the per-portal budgets stop meaning
    anything.
    """
    ours = _verified_here(run_id)
    new = []
    for r in _rows(C.SENT):
        key = (str(r.get("job_id", "")), str(r.get("submitted_at", "")))
        if key in base.sent_keys or key in base.outside_seen or key[0] in ours:
            continue
        base.outside_seen.add(key)
        new.append(r)
    if not new:
        return []
    what = "; ".join(f"{r.get('company') or '?'} ({r.get('job_id', '')}, submitted "
                     f"{str(r.get('submitted_at', '')).replace('T', ' ') or '?'})" for r in new[:10])
    more = f"; and {len(new) - 10} more" if len(new) > 10 else ""
    return [f"sent.jsonl gained {len(new)} row(s) from outside this run: {what}{more} — "
            "another session may be applying without the lock"]


def _attempt_violations() -> list[str]:
    """A job submitted twice: two `submitted` attempts AND two ledger rows.

    Two attempt rows alone are one application logged twice (the worker's row,
    then the verifier's "verified by email" row for the same submission). An
    older attempts-only check failed every run for 13 days over exactly that,
    with one sent.jsonl row, so nothing was applied to. sent.jsonl is the
    source of truth for what was submitted.
    """
    seen: dict[str, int] = {}
    for r in _rows(C.ATTEMPTS):
        if r.get("outcome") == "submitted":
            jid = str(r.get("job_id", ""))
            seen[jid] = seen.get(jid, 0) + 1
    ledger: dict[str, int] = {}
    for r in _rows(C.SENT):
        jid = str(r.get("job_id", ""))
        ledger[jid] = ledger.get(jid, 0) + 1
    dups = sorted(j for j, n in seen.items() if n > 1 and ledger.get(j, 0) > 1)
    return [f"job submitted twice (attempts.jsonl and sent.jsonl both hold two rows): "
            f"{', '.join(dups[:10])}"] if dups else []


def _keychain_passwords() -> list[str]:
    ledger = C.OUT / "documents" / "accounts.jsonl"
    pws = []
    for row in _rows(ledger):
        service = row.get("keychain_service")
        if not service:
            continue
        try:
            r = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                               capture_output=True, text=True, timeout=10)
        except Exception:
            continue
        pw = r.stdout.rstrip("\n")
        if r.returncode == 0 and len(pw) >= 8:
            pws.append(pw)
    return pws


def _secret_violations(run_id: str) -> list[str]:
    pws = _keychain_passwords()
    if not pws:
        return []
    hits = []
    for root in (C.run_dir(run_id), C.NEEDS_REVIEW):
        if not root.exists():
            continue
        for f in root.rglob("*"):
            if not f.is_file() or f.stat().st_size > 20_000_000:
                continue
            try:
                text = f.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            if any(pw in text for pw in pws):
                hits.append(str(f.relative_to(C.ROOT)) if f.is_relative_to(C.ROOT) else str(f))
    # Name the file, never the secret.
    return [f"a Keychain password appears in {h}" for h in hits]


def check(base: Baseline, run_id: str, *, after: str) -> list[str]:
    """All violations at this point in the run. `after` is the phase just finished.

    Base files are held to the post-preflight snapshot (`_base_changes`); see
    there for why. Outside ledger writes are `outside_writes`, which the
    runner reports without failing the run.
    """
    v = (_base_changes(base) + _tailored_violations(run_id) + _sent_violations(base)
         + _attempt_violations() + _secret_violations(run_id))
    if after == "discover":
        base.queue_hash = file_hash(C.QUEUE)
    elif after == "apply" and base.queue_hash and file_hash(C.QUEUE) != base.queue_hash:
        v.append("the queue file changed during apply — something rewrote it mid-run")
    return v
