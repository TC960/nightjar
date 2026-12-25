"""Phase 1: discovery, ranking, tailoring -- deploy/nightly.sh, unchanged.

The outcome is read from the queue file and the log, never from the exit
code. A scheduler that once read "non-zero exit" as "degraded queue" applied
to nothing, although the overwrite guard had deliberately kept a good ranked
queue from the night before. Here that case is `degraded`, and apply proceeds.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

from .. import contracts as C
from ..invariants import file_hash

#: Set by the CLI's --skip-discover: use the existing queue (smoke tests).
SKIP = False

NIGHTLY = C.ROOT / "deploy" / "nightly.sh"


def log_path(day: str | None = None) -> Path:
    day = day or datetime.now().strftime("%Y-%m-%d")
    return C.OUT / "logs" / f"nightly-{day}.log"


def load_queue() -> list[dict] | None:
    """Queue rows, or None if the file is missing or unreadable."""
    try:
        text = C.QUEUE.read_text(encoding="utf-8")
    except Exception:
        return None
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            return None
    return rows


def classify(before_hash: str, after_hash: str, rows: list[dict] | None, log_text: str) -> tuple[str, str]:
    """(status, note) from the evidence a discover run leaves behind."""
    if rows is None:
        return "failed", "queue file missing or unreadable"
    if not rows:
        return "failed", "queue is empty"
    if "REFUSING to overwrite" in log_text:
        return "degraded", (f"ranking failed and the guard kept the previous ranked queue "
                            f"({len(rows)} rows) — applying from it")
    if after_hash != before_hash and any(r.get("score") for r in rows):
        return "ok", f"queue rewritten with {len(rows)} ranked rows"
    if "Traceback" in log_text:
        return "degraded", f"discover crashed (Traceback in log) but a {len(rows)}-row queue exists — applying from it"
    return "degraded", f"queue unchanged ({len(rows)} rows) — applying from it"


async def run(ctx: C.RunContext) -> C.PhaseResult:
    started = datetime.now().isoformat(timespec="seconds")
    notes: list[str] = []
    before = file_hash(C.QUEUE)

    if SKIP:
        rows = load_queue()
        status, note = ("failed", "queue missing or empty") if not rows else ("ok", f"--skip-discover: using existing {len(rows)}-row queue")
        notes.append(note)
    else:
        log = log_path()
        offset = log.stat().st_size if log.exists() else 0
        proc = await asyncio.create_subprocess_exec(
            "bash", str(NIGHTLY), cwd=str(C.ROOT),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        rc = await proc.wait()
        # Only this run's part of the day's log.
        try:
            with log.open("r", encoding="utf-8", errors="ignore") as f:
                f.seek(offset)
                log_text = f.read()
        except Exception:
            log_text = ""
        rows = load_queue()
        status, note = classify(before, file_hash(C.QUEUE), rows, log_text)
        notes.append(note)
        notes.append(f"nightly.sh exit {rc} (informational only; see {log.name})")

    ctx.queue_rows = rows or []
    return C.PhaseResult(
        phase="discover", status=status,
        counts={"queue_rows": len(ctx.queue_rows)},
        artifacts={"queue": str(C.QUEUE)},
        notes=notes, started_at=started,
        ended_at=datetime.now().isoformat(timespec="seconds"),
    )
