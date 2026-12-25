"""Sequences a run: lock → baseline → phases → brief → release.

Phases: preflight → responses → discover → apply → verify → notify, then
the brief.

A `failed` phase blocks everything after it except the brief. Invariants are
checked after discover, apply, verify and notify; a violation fails the run.
The ledger baseline is taken at run start; the base-file snapshot those
checks compare against is retaken right after preflight passes. Rows another
session adds to sent.jsonl are a non-blocking WARNING alert.
"""
from __future__ import annotations

import importlib
import os
import re
import shutil
import subprocess
import sys
import traceback
from datetime import datetime

from . import contracts as C
from . import invariants, lock
from .manifest import Manifest

#: `responses` (employer replies from Gmail, jobbot/responses.py) runs after
#: preflight, so it only acts on a healthy locked run, and before apply, so a
#: company that rejected the candidate drops out of the same night's slices.
#: It never returns `failed`.
PHASES = ("preflight", "responses", "discover", "apply", "verify", "notify")
CHECK_AFTER = {"discover", "apply", "verify", "notify"}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _load(name: str):
    try:
        return importlib.import_module(f"jobbot.orchestrator.phases.{name}")
    except ModuleNotFoundError as e:
        if e.name and e.name.endswith(f"phases.{name}"):
            return None
        raise


async def _run_phase(name: str, ctx: C.RunContext) -> C.PhaseResult:
    mod = _load(name)
    if mod is None or not hasattr(mod, "run"):
        return C.PhaseResult(phase=name, status="skipped", notes=[f"phase module {name} not installed"],
                             started_at=_now(), ended_at=_now())
    try:
        result = await mod.run(ctx)
    except Exception as e:
        return C.PhaseResult(phase=name, status="failed",
                             notes=[f"{type(e).__name__}: {e}", traceback.format_exc()[-1500:]],
                             started_at=_now(), ended_at=_now())
    if not isinstance(result, C.PhaseResult):
        return C.PhaseResult(phase=name, status="failed", notes=["phase returned no PhaseResult"],
                             started_at=_now(), ended_at=_now())
    return result


def _keep_awake() -> subprocess.Popen | None:
    """Hold off macOS sleep for this run: `caffeinate -ims -w <our pid>`.

    A Mac that sleeps mid-run kills the workers ("Your computer went to sleep
    mid-response") and drops ranking's connection: one such night took 16
    hours to submit nothing. `-w` makes caffeinate exit with us
    even if we crash. It cannot stop a closed lid on battery. Skipped under a
    test runner and where caffeinate does not exist.
    """
    if "unittest" in sys.modules or "_pytest" in sys.modules:
        return None
    exe = shutil.which("caffeinate")
    if not exe:
        return None
    try:
        return subprocess.Popen([exe, "-ims", "-w", str(os.getpid())],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None


def _failure_note(notes: list[str]) -> str:
    """The note that says why a phase failed, for the alert. Phases list
    informational notes first, so notes[0] can be beside the point: once every
    apply worker lost DNS and the alert read "do-not-apply list removed 1
    queued job(s)". Prefer a note that names an error."""
    for n in notes:
        if _FAILURE_WORDS.search(n):
            return n
    return notes[0] if notes else ""


_FAILURE_WORDS = re.compile(r"error|fail|crash|could not|cannot|refus|timed out|traceback", re.I)


async def run(ctx: C.RunContext, *, skip: set[str] | None = None) -> str:
    """Execute one run. Returns the final status: ok | degraded | failed | locked."""
    skip = set(skip or ())
    if ctx.mode == "prepare":
        skip.add("notify")  # nothing was submitted, so nothing to confirm

    err = lock.acquire(ctx.run_id)
    if err:
        print(f"[orchestrator] not starting: {err}")
        return "locked"

    awake = _keep_awake()
    manifest = Manifest(ctx)
    status = "ok"
    try:
        base = invariants.baseline()
        manifest.write()
        blocked = False
        for name in PHASES:
            if blocked or name in skip:
                why = "blocked by an earlier failed phase" if blocked else "skipped by option"
                ctx.results.append(C.PhaseResult(phase=name, status="skipped", notes=[why],
                                                 started_at=_now(), ended_at=_now()))
                manifest.write()
                continue
            print(f"[orchestrator] phase {name} …", flush=True)
            result = await _run_phase(name, ctx)
            ctx.results.append(result)
            print(f"[orchestrator] phase {name}: {result.status}", flush=True)
            if result.status == "failed":
                blocked = True
                status = "failed"
                manifest.alerts.append(f"{name} failed: {_failure_note(result.notes)}")
            elif result.status == "degraded" and status == "ok":
                status = "degraded"
            if name == "preflight" and result.status != "failed":
                # Preflight has just checked the base resumes; from here on
                # they are held to this snapshot (see invariants._base_changes).
                base.bases = invariants.snapshot_bases()
            if name in CHECK_AFTER:
                for v in invariants.check(base, ctx.run_id, after=name):
                    manifest.alerts.append(f"INVARIANT after {name}: {v}")
                    blocked = True
                    status = "failed"
                # An alert, not a status change: it reaches manifest.json, the
                # brief's Alerts and `status`, and fails nothing.
                for w in invariants.outside_writes(base, ctx.run_id):
                    manifest.alerts.append(f"WARNING after {name} (not blocking): {w}")
            manifest.write()
    except Exception as e:
        status = "failed"
        manifest.alerts.append(f"orchestrator crashed: {type(e).__name__}: {e}")
    finally:
        try:
            from .phases import brief
            brief.ALERTS = list(manifest.alerts)
            ctx.results.append(await brief.run(ctx))
        except Exception as e:
            manifest.alerts.append(f"brief failed: {e}")
        manifest.finish(status)
        lock.release(ctx.run_id)
        if awake is not None:
            awake.terminate()
    return status
