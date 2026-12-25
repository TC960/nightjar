"""Jobs found by an agent session and handed to discovery as a file.

Some sources are only reachable over MCP (the claude.ai Indeed connector, for
one), which a plain Python process cannot call. An agent writes what it finds
to `data/extra_jobs.jsonl`, one row per line in `simplify_source.fetch_jobs()`
shape, and this module feeds those rows to `run_personal` like any other
source.

Only rows on a portal the applying agent can drive survive. An indeed.com
apply link is dropped: there is no playbook for applying through Indeed, and
the count of what was dropped is reported so the loss is visible.

Fail-soft: a missing or malformed file yields [] and never raises.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import portals

_PATH = Path(__file__).resolve().parent.parent / "data" / "extra_jobs.jsonl"

#: Rows dropped on the last fetch because their apply link is not applyable.
last_dropped: int = 0

_FIELDS = ("job_id", "source", "title", "company", "apply_url", "location",
           "arrangement", "description", "date_posted", "sponsorship")


def fetch_jobs(path: Path | None = None) -> list[dict]:
    global last_dropped
    last_dropped = 0
    try:
        lines = (path or _PATH).read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    jobs: list[dict] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        if not isinstance(row, dict) or not row.get("title") or not row.get("company"):
            continue
        if not portals.is_admitted(row.get("apply_url", "")):
            last_dropped += 1
            continue
        job = {k: str(row.get(k) or "") for k in _FIELDS}
        job["source"] = job["source"] or "extra"
        job["job_id"] = job["job_id"] or f"extra::{job['apply_url']}"
        jobs.append(job)
    return jobs
