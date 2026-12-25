"""CLI for the orchestrator.

    .venv/bin/python -m jobbot.orchestrator run [--mode clean|prepare]
        [--portals greenhouse,ashby] [--limit N] [--profile P] [--skip-discover]
    .venv/bin/python -m jobbot.orchestrator status
    .venv/bin/python -m jobbot.orchestrator unlock-info
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from datetime import datetime

# Importing `jobbot.config` loads `.env`. It has to happen before anything
# reads os.environ: `jobbot.personal_config` evaluates every override at
# import time and does NOT load the file itself, so without this line `.env`
# would be silently ignored and PERSONAL_USE_*, the Workday budgets and
# TELEGRAM_DIGEST_AT would all fall back to their defaults. Loading it here
# rather than inside personal_config keeps it out of the test suite, where
# tests/test_00_no_telegram.py pops the Telegram vars to seal the network and
# a later load_dotenv would undo that.
from jobbot import config as _config  # noqa: F401  (loads .env for the run)

from . import contracts as C
from . import lock, runner
from .manifest import latest


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="jobbot.orchestrator")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--mode", choices=("clean", "prepare"), default="clean")
    r.add_argument("--portals", default=",".join(C.PORTALS))
    r.add_argument("--limit", type=int, default=None)
    r.add_argument("--profile", default=None,
                   help="only rows of this application profile, a key of search.yml "
                        "application_profiles (smoke runs)")
    r.add_argument("--skip-discover", action="store_true")
    r.add_argument("--queue", default=None,
                   help="apply from this queue file instead of data/personal_applications.jsonl "
                        "(the watcher's fast lane, jobbot/fastlane.py)")
    r.add_argument("--fast", action="store_true",
                   help="fast lane: no Gmail scan, no discover, no Telegram run summary")
    sub.add_parser("status")
    sub.add_parser("unlock-info")
    a = p.parse_args(argv)

    if a.cmd == "unlock-info":
        print(lock.describe())
        return 0
    if a.cmd == "status":
        m = latest()
        if not m:
            print("no runs yet")
            return 0
        print(f"run {m['run_id']} ({m['mode']}) status={m['status']} started={m['started_at']} ended={m['ended_at']}")
        for ph in m.get("phases", []):
            print(f"  {ph['phase']:10} {ph['status']:9} {(ph.get('notes') or [''])[0][:90]}")
        for al in m.get("alerts", []):
            print(f"  ALERT {al}")
        return 0

    portals = tuple(x.strip() for x in a.portals.split(",") if x.strip())
    bad = [x for x in portals if x not in C.PORTALS]
    if bad:
        print(f"unknown portal(s): {bad}; choose from {C.PORTALS}", file=sys.stderr)
        return 2
    if a.profile:
        from jobbot import profile
        try:
            known = list(profile.application_profiles())
        except profile.ProfileError as e:
            print(f"--profile {a.profile}: {e}", file=sys.stderr)
            return 2
        if a.profile not in known:
            print(f"unknown --profile {a.profile!r}; search.yml application_profiles has "
                  f"{', '.join(known)}", file=sys.stderr)
            return 2
    from .phases import discover
    discover.SKIP = a.skip_discover or a.fast
    if a.queue:
        C.QUEUE = Path(a.queue).resolve()
    ctx = C.RunContext(run_id=datetime.now().strftime("%Y%m%d-%H%M%S"), mode=a.mode,
                       portals=portals, limit=a.limit, profile=a.profile)
    skip: set[str] = set()
    if a.fast:
        # The watcher applies to one or two fresh jobs: everything else is the
        # nightly run's job, and its one Telegram summary stays the only one.
        skip |= {"responses"}
        from .phases import brief
        brief.SEND_TELEGRAM = False
    status = asyncio.run(runner.run(ctx, skip=skip))
    print(f"[orchestrator] run {ctx.run_id} finished: {status}  (manifest: {C.run_dir(ctx.run_id)}/manifest.json)")
    return 1 if status in ("failed", "locked") else 0


if __name__ == "__main__":
    sys.exit(main())
