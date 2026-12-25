"""Phase 0: every precondition that has already broken once. Any miss is `failed`."""
from __future__ import annotations

import importlib
import json
import os
import urllib.request
from datetime import datetime

from jobbot import profile

from .. import contracts as C
from .. import lock

BROWSEROS_URL = "http://127.0.0.1:9010/mcp"


def browseros_reachable(timeout: float = 10.0) -> str | None:
    """None if BrowserOS neo answers an MCP initialize, else why not."""
    payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                          "clientInfo": {"name": "jobbot-preflight", "version": "1"}}}
    req = urllib.request.Request(
        BROWSEROS_URL, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status != 200:
                return f"BrowserOS returned HTTP {r.status}"
    except Exception as e:
        return f"BrowserOS neo not reachable at {BROWSEROS_URL}: {e}"
    return None


def _mcp_session() -> tuple[str, str] | tuple[None, str]:
    """(session_id, "") or (None, why). Opens an MCP session on neo."""
    payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                          "clientInfo": {"name": "jobbot-preflight", "version": "1"}}}
    req = urllib.request.Request(
        BROWSEROS_URL, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"})
    try:
        with urllib.request.urlopen(req, timeout=10.0) as r:
            sid = r.headers.get("mcp-session-id") or ""
    except Exception as e:
        return None, f"BrowserOS neo not reachable at {BROWSEROS_URL}: {e}"
    return (sid, "") if sid else (None, "BrowserOS neo gave no mcp-session-id")


def _mcp_call(sid: str, tool: str, args: dict, timeout: float = 15.0) -> str:
    """The text of a tool result, or "" if the call did not come back.

    The transport is SSE, so the JSON-RPC reply arrives on a `data:` line.
    """
    req = urllib.request.Request(
        BROWSEROS_URL,
        data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                         "params": {"name": tool, "arguments": args}}).encode(),
        method="POST",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream",
                 "mcp-session-id": sid})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
    except Exception:
        return ""
    for line in body.splitlines():
        if not line.startswith("data: "):
            continue
        try:
            msg = json.loads(line[6:])
        except Exception:
            continue
        content = ((msg.get("result") or {}).get("content")) or []
        texts = [c.get("text", "") for c in content if isinstance(c, dict)]
        if texts:
            return "\n".join(texts)
    return ""


#: What neo answers when it is running but has no window or profile to drive.
_NO_WINDOW = ("no windows found", "no browser window available", "no profile available")


def browseros_usable(timeout: float = 15.0) -> str | None:
    """None if neo can actually be driven, else why not.

    `browseros_reachable` only proves the MCP server answers. Once that passed
    while neo had no browser window at all: `tabs action="new"` returned "No
    browser window available" and `windows action="create"` returned "No
    profile available", so all five apply workers did nothing and five agent
    sessions were spent for no applications. A reachable server is not a
    usable browser, so preflight asks for a window too.
    """
    sid, why = _mcp_session()
    if sid is None:
        return why
    text = _mcp_call(sid, "windows", {"action": "list", "agentName": "jobbot-preflight"},
                     timeout=timeout)
    if not text:
        return "BrowserOS neo did not answer a windows/list call"
    low = text.lower()
    if any(marker in low for marker in _NO_WINDOW):
        return ("BrowserOS neo is running but has no browser window "
                f"({text.splitlines()[0].strip()}) — open a neo window, or restart it "
                "so it loads a profile; every apply worker would otherwise do nothing")
    return None


def _create_window() -> str:
    """Ask neo for a new window. Its answer, or "" if the call did not come back."""
    sid, _why = _mcp_session()
    if sid is None:
        return ""
    return _mcp_call(sid, "windows", {"action": "create", "agentName": "jobbot-preflight"})


def _browser_probe() -> str | None:
    """Reachable AND drivable: see browseros_usable's docstring for why both."""
    return browseros_reachable() or browseros_usable()


def profile_checks(ctx: C.RunContext, log: list[str]) -> list[str]:
    """The candidate's profile: present, complete, and not the fictional example.

    A missing profile/answers.yml or search.yml is reported with
    `profile.ProfileError`'s own message, which points at ONBOARDING.md. No
    run starts on the example profile (profile.example/, a person who does not
    exist): even `prepare` fills real employers' forms, and a Workday portal
    creates an account on the spot.
    """
    profile.reload()  # a long-lived process must see a profile edited since
    try:
        profile.answers()
        profile.search()
    except profile.ProfileError as e:
        return [str(e)]
    problems: list[str] = []
    example = profile.is_example()
    if example:
        # Even `prepare` fills real employers' forms, and a Workday portal makes
        # an account on the spot: never in the name of a person who does not exist.
        problems.append(
            f"refusing a {ctx.mode} run on the FICTIONAL example profile ({profile.profile_dir()}): "
            "apply workers would fill real employers' forms (and create portal accounts) for a "
            "person who does not exist. Create your own profile/ first (ONBOARDING.md). "
            "Discovery and ranking alone run fine on the example: python -m jobbot.run_personal")
    # Resume files are base_resume_violations' to report (missing or not a PDF).
    problems += [f"profile: {p}" for p in profile.problems() if ".resume_pdf " not in p]
    from ..invariants import base_resume_violations

    return problems + base_resume_violations()


def checks(ctx: C.RunContext, log: list[str] | None = None) -> list[str]:
    """Every failed precondition, as a list. `log` collects what recovery did.

    A neo failure gets ONE bounded recovery attempt
    (jobbot/orchestrator/neo_recovery.py) before it counts: seven runs in one
    twelve-day stretch died here on neo, and restarting it by hand fixed every
    one. Recovery runs only while this run holds the lock, which also means no
    apply worker can be using neo. Nothing after preflight restarts neo.
    """
    log = [] if log is None else log
    problems: list[str] = []
    holds_lock = lock.held_by(ctx.run_id)
    for mod, why in (("anthropic", "ranking fails soft without it"),
                     ("claude_agent_sdk", "no agent sessions without it")):
        try:
            importlib.import_module(mod)
        except Exception:
            problems.append(f"cannot import {mod} — {why} (use .venv/bin/python)")
    from . import discover

    if not discover.SKIP and not os.environ.get("ANTHROPIC_API_KEY"):
        problems.append("ANTHROPIC_API_KEY is not set: ranking would fail. Put it in .env "
                        "(copy .env.example)")
    problems += profile_checks(ctx, log)
    b = _browser_probe()
    if b and holds_lock:
        from .. import neo_recovery

        try:
            if neo_recovery.recover(b, _browser_probe, _create_window, log):
                b = None
        except Exception as e:  # recovery must never be worse than no recovery
            log.append(f"neo recovery crashed: {type(e).__name__}: {e}")
    elif b:
        log.append("neo recovery not attempted: this run does not hold the lock")
    if b:
        problems.append(b)
    if not holds_lock:
        problems.append(f"this run does not hold the lock ({lock.describe()})")
    return problems


async def run(ctx: C.RunContext) -> C.PhaseResult:
    started = datetime.now().isoformat(timespec="seconds")
    log: list[str] = []
    problems = checks(ctx, log)
    # Problems first: the brief and the failure alert quote notes[0].
    return C.PhaseResult(
        phase="preflight",
        status="failed" if problems else "ok",
        counts={"problems": len(problems), "neo_recovery_steps": len(log)},
        notes=(problems or ["all preconditions hold"]) + log,
        started_at=started,
        ended_at=datetime.now().isoformat(timespec="seconds"),
    )
