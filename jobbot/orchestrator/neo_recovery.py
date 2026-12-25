"""Bring BrowserOS neo back once, before preflight gives up on the night.

## Why this exists

In one twelve-day stretch seven runs died at preflight, every one on neo, and
each time the night was lost until someone noticed and restarted neo by hand.
Three distinct failures showed up in the manifests:

  refused    nothing listening on 127.0.0.1:9010 -- neo not running
  no window  neo up but driving nothing: "No windows found", and once
             `windows action=create` answered "CDP error: No profile
             available"; quit + relaunch fixed it
  foreign    HTTP 426 because another app (Logitech G HUB's lghub_agent)
             held port 9010 before neo started, so neo's MCP server never bound

Why neo goes away is still unknown. This module does what a person would do
by hand, bounded and logged:

  refused, no neo process     open -a, wait <= 90 s for 9010, re-check
  refused, neo process alive  wait <= 90 s for 9010; still dead -> restart
  no window                   one `windows action=create`; still unusable
                              -> quit, wait for exit, relaunch, re-check
  9010 owned by another app   never touch it: fail, naming the owner

Exactly one attempt per preflight. It never kills a process (quit is an
AppleScript "quit", which the app may refuse; if it does not exit in time the
night fails as before). Preflight calls this only while THIS run holds the
lock, and preflight runs before apply, so no apply worker can be mid-form in
neo when it restarts. Nothing later in a run may call it.

Under a test runner every shell command is refused, so a test that forgets a
mock cannot launch or quit a real app.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

APP_NAME = os.environ.get("NEO_APP_NAME", "BrowserOS neo")
#: Substrings of the process name `lsof +c 0` shows for neo's MCP server on
#: 9010. Not verified from the Mac when this was written: if a healthy neo's
#: listener is named otherwise, recovery refuses (safely) with that name in
#: the note -- add it here or in NEO_PROCESS_NAMES (comma-separated).
NEO_PROCESS_NAMES = tuple(n.strip().lower() for n in
                          os.environ.get("NEO_PROCESS_NAMES", "browseros").split(",") if n.strip())
PORT = 9010
LAUNCH_WAIT_SEC = 90.0
QUIT_WAIT_SEC = 30.0
POLL_SEC = 3.0

#: Markers in a probe failure that mean "neo is up but has no usable window".
NO_WINDOW_MARKERS = ("no browser window", "no windows found", "no profile available",
                     "did not answer a windows/list")


def _under_test_runner() -> bool:
    return "unittest" in sys.modules or "_pytest" in sys.modules


def _run(cmd: list[str], timeout: float = 20.0) -> tuple[int, str]:
    """(returncode, stdout+stderr). Refused under a test runner."""
    if _under_test_runner():
        return 127, f"refused under a test runner: {' '.join(cmd)}"
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return 127, f"{type(e).__name__}: {e}"
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def _sleep(sec: float) -> None:
    time.sleep(sec)


def _now() -> float:
    return time.monotonic()


def port_owner(port: int = PORT) -> tuple[int, str] | None:
    """(pid, full command name) of whatever LISTENs on the port, or None."""
    rc, out = _run(["lsof", "+c", "0", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"])
    if rc != 0 or not out.strip():
        return None
    pid, cmd = None, ""
    for line in out.splitlines():
        if line.startswith("p") and pid is None:
            try:
                pid = int(line[1:])
            except ValueError:
                pid = None
        elif line.startswith("c") and pid is not None and not cmd:
            cmd = line[1:]
    return (pid, cmd) if pid is not None else None


def is_neo(command: str) -> bool:
    """Whether a process name is BrowserOS (the app or its MCP server)."""
    low = (command or "").lower()
    return any(n in low for n in NEO_PROCESS_NAMES)


def neo_running() -> bool:
    """Asks AppleScript about the same app `open -a` and `quit` act on.

    Not `pgrep -f browseros`: that also matches any process whose arguments
    mention it, e.g. a claude session allowed `mcp__browseros-neo__*` tools.
    `is running` never launches the app.
    """
    rc, out = _run(["osascript", "-e", f'application "{APP_NAME}" is running'])
    return rc == 0 and out.strip().lower() == "true"


def _launch() -> str:
    rc, out = _run(["open", "-a", APP_NAME])
    return "" if rc == 0 else f"`open -a \"{APP_NAME}\"` failed: {out.strip()[:160]}"


def _quit() -> str:
    rc, out = _run(["osascript", "-e", f'quit app "{APP_NAME}"'])
    return "" if rc == 0 else f"quit failed: {out.strip()[:160]}"


def _wait_for(pred, seconds: float) -> bool:
    deadline = _now() + seconds
    while True:
        if pred():
            return True
        if _now() >= deadline:
            return False
        _sleep(POLL_SEC)


def _listening_neo() -> bool:
    owner = port_owner()
    return owner is not None and is_neo(owner[1])


def classify(problem: str) -> str:
    """refused | no_window | foreign | other, from a probe's failure text."""
    low = (problem or "").lower()
    if "426" in low or "upgrade required" in low:
        return "foreign"
    if any(m in low for m in NO_WINDOW_MARKERS):
        return "no_window"
    if "not reachable" in low or "refused" in low:
        return "refused"
    return "other"


def recover(problem: str, probe, create_window, log: list[str]) -> bool:
    """One bounded attempt to make neo usable. True if `probe()` now passes.

    `probe()` returns None when neo is reachable AND usable, else why not.
    `create_window()` asks neo's MCP server for a window; returns its answer.
    Every step is appended to `log`, which preflight puts in the phase notes.
    """
    if sys.platform != "darwin":
        log.append(f"neo recovery skipped: not macOS ({sys.platform})")
        return False

    owner = port_owner()
    if owner is not None and not is_neo(owner[1]):
        log.append(f"neo recovery refused: port {PORT} is held by {owner[1] or '?'} "
                   f"(pid {owner[0]}), not BrowserOS. Not touching it -- quit that app "
                   f"(Logitech G HUB is known to do this), then start neo")
        return False

    kind = classify(problem)
    log.append(f"neo recovery: probe failed ({kind}): {problem[:160]}")

    if kind == "foreign":
        # 426 but lsof no longer shows a foreign owner: let a restart rebind.
        return _restart(probe, log)

    if kind == "refused":
        if not neo_running():
            log.append(f"neo recovery: no BrowserOS process; launching {APP_NAME}")
            err = _launch()
            if err:
                log.append(f"neo recovery: {err}")
                return False
            return _await_usable(probe, log)
        log.append(f"neo recovery: BrowserOS is running but {PORT} is not answering; "
                   f"waiting up to {LAUNCH_WAIT_SEC:.0f}s")
        if _wait_for(_listening_neo, LAUNCH_WAIT_SEC) and probe() is None:
            log.append("neo recovery: neo came up on its own")
            return True
        return _restart(probe, log)

    if kind == "no_window":
        answer = (create_window() or "").strip()
        log.append(f"neo recovery: windows action=create -> {answer[:120] or '(no answer)'}")
        if "no profile available" not in answer.lower() and probe() is None:
            log.append("neo recovery: a new window made neo usable")
            return True
        return _restart(probe, log)

    return _restart(probe, log)


def _restart(probe, log: list[str]) -> bool:
    log.append(f"neo recovery: quitting {APP_NAME}")
    err = _quit()
    if err:
        log.append(f"neo recovery: {err}")
        return False
    if not _wait_for(lambda: not neo_running(), QUIT_WAIT_SEC):
        log.append(f"neo recovery: {APP_NAME} did not exit within {QUIT_WAIT_SEC:.0f}s; "
                   "not forcing it")
        return False
    log.append(f"neo recovery: relaunching {APP_NAME}")
    err = _launch()
    if err:
        log.append(f"neo recovery: {err}")
        return False
    return _await_usable(probe, log)


def _await_usable(probe, log: list[str]) -> bool:
    if not _wait_for(_listening_neo, LAUNCH_WAIT_SEC):
        owner = port_owner()
        who = f"held by {owner[1]} (pid {owner[0]})" if owner else "nothing listening"
        log.append(f"neo recovery: port {PORT} not ready after {LAUNCH_WAIT_SEC:.0f}s ({who})")
        return False
    why = probe()
    if why is None:
        log.append("neo recovery: neo is reachable and has a window")
        return True
    log.append(f"neo recovery: still unusable after relaunch: {why[:160]}")
    return False


# ---------------------------------------------------------------------------
# Evening check: `python -m jobbot.orchestrator.neo_recovery check [--telegram]`
# ---------------------------------------------------------------------------

def check(telegram_alert: bool = False) -> int:
    """Probe neo without changing anything; optionally send a Telegram alert
    if it is broken.

    Read-only on purpose: an evening check that restarted neo could pull it
    out from under a run someone launched by hand. It only reports.
    """
    from .phases import preflight

    why = preflight.browseros_reachable() or preflight.browseros_usable()
    if why is None:
        print("neo OK: reachable and has a window")
        return 0
    owner = port_owner() if sys.platform == "darwin" else None
    extra = f" Port {PORT} is held by {owner[1]} (pid {owner[0]})." if owner and not is_neo(owner[1]) else ""
    msg = (f"BrowserOS neo is not usable, so the next scheduled run would die at preflight "
           f"unless it recovers: {why[:300]}.{extra} Open neo (and a window) before then.")
    print(msg)
    if telegram_alert:
        from jobbot import telegram

        if not telegram.notify(msg):
            print("telegram alert not sent (Telegram is optional: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")
    return 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["check"]:
        return check(telegram_alert="--telegram" in argv)
    print("usage: python -m jobbot.orchestrator.neo_recovery check [--telegram]")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
