"""The run record: out/runs/<run_id>/manifest.json, rewritten after every phase.

The brief reads this, never an agent's own summary.
"""
from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

from . import contracts as C


def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=C.ROOT, capture_output=True,
                              text=True, timeout=10).stdout.strip()
    except Exception:
        return ""


class Manifest:
    def __init__(self, ctx: C.RunContext):
        self.ctx = ctx
        self.alerts: list[str] = []
        self.data = {
            "run_id": ctx.run_id,
            "mode": ctx.mode,
            "portals": list(ctx.portals),
            "limit": ctx.limit,
            "git_head": _git("rev-parse", "HEAD"),
            "git_dirty": bool(_git("status", "--porcelain")),
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "ended_at": "",
            "status": "running",
        }

    @property
    def path(self) -> Path:
        return C.run_dir(self.ctx.run_id) / "manifest.json"

    def alert(self, text: str) -> None:
        self.alerts.append(text)
        self.write()

    def finish(self, status: str) -> None:
        self.data["status"] = status
        self.data["ended_at"] = datetime.now().isoformat(timespec="seconds")
        self.write()

    def write(self) -> None:
        body = dict(self.data)
        body["phases"] = [r.to_dict() for r in self.ctx.results]
        body["alerts"] = list(self.alerts)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(body, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)


def latest() -> dict | None:
    if not C.RUNS.exists():
        return None
    runs = sorted(p for p in C.RUNS.glob("*/manifest.json"))
    if not runs:
        return None
    try:
        return json.loads(runs[-1].read_text(encoding="utf-8"))
    except Exception:
        return None
