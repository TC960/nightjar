"""One run at a time.

`mkdir` is atomic, so the lock is a directory: `contracts.LOCK`, the one path
every driver (a scheduled task, a shell script, a hand-started run) must take.
A holder file inside it records who took it, so a dead holder is reported as
stale -- but never auto-deleted. Clearing a lock is the operator's call: a
stale-looking lock can still be a live run on another path.
"""
from __future__ import annotations

import json
import os
import shutil
from contextlib import contextmanager
from datetime import datetime

from . import contracts as C

_HOLDER = "holder.json"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False
    return True


def holder() -> dict | None:
    """What is inside the lock, or None if there is no lock."""
    if not C.LOCK.exists():
        return None
    try:
        return json.loads((C.LOCK / _HOLDER).read_text(encoding="utf-8"))
    except Exception:
        return {}


def describe() -> str:
    h = holder()
    if h is None:
        return "no lock"
    if not h:
        return f"lock {C.LOCK} held, no holder file (a shell driver may take it with a bare mkdir)"
    pid = h.get("pid")
    alive = isinstance(pid, int) and _pid_alive(pid)
    state = "alive" if alive else "dead"
    return f"lock held by pid {pid} ({state}), run {h.get('run_id', '?')}, started {h.get('started_at', '?')}"


def acquire(run_id: str) -> str | None:
    """Take the lock. Returns None on success, else why not."""
    C.LOCK.parent.mkdir(parents=True, exist_ok=True)
    try:
        C.LOCK.mkdir()
    except FileExistsError:
        h = holder() or {}
        pid = h.get("pid")
        if isinstance(pid, int) and not _pid_alive(pid):
            return (f"stale lock (pid {pid} dead, started {h.get('started_at', '?')}) "
                    f"— rmdir to clear: rm -r {C.LOCK}")
        return f"another run holds the lock: {describe()}"
    (C.LOCK / _HOLDER).write_text(json.dumps({
        "pid": os.getpid(),
        "run_id": run_id,
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }), encoding="utf-8")
    return None


def held_by(run_id: str) -> bool:
    h = holder()
    return bool(h) and h.get("run_id") == run_id and h.get("pid") == os.getpid()


def release(run_id: str) -> None:
    """Release only a lock this process took."""
    if held_by(run_id):
        shutil.rmtree(C.LOCK, ignore_errors=True)


@contextmanager
def locked(run_id: str):
    err = acquire(run_id)
    if err:
        raise RuntimeError(err)
    try:
        yield
    finally:
        release(run_id)
