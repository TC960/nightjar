"""Go/no-go check: can an orchestrator agent session reach every tool it needs?

    .venv/bin/python -m jobbot.orchestrator.smoke

Runs two tiny real sessions (read-only, no clicks, no sends) for BrowserOS and
Gmail and prints PASS/FAIL for each. If one fails, the phase that depends on it
cannot work -- fix this before trusting a run. Telegram is optional: with its
two variables set, one `getMe` call (sends nothing) checks the token;
without them it prints SKIP and fails nothing.
"""
from __future__ import annotations

import asyncio
import sys

from .agents import extract_json, run_agent

CHECKS = [
    (
        "browseros",
        ["mcp__browseros-neo__tabs"],
        'Call the BrowserOS tool mcp__browseros-neo__tabs with action "list" and agentName '
        '"jobbot-smoke". Do not click, navigate, open or close anything. Then reply with only '
        'a ```json block: {"ok": true, "tab_count": <number of pages listed>} -- or '
        '{"ok": false, "error": "<why>"} if the tool is unavailable or failed.',
    ),
    (
        "gmail",
        ["mcp__claude_ai_Gmail__search_threads"],
        'Call mcp__claude_ai_Gmail__search_threads with query "newer_than:1d". Read only. '
        'Do not repeat any email content. Reply with only a ```json block: '
        '{"ok": true, "thread_count": <number of threads returned>} -- or '
        '{"ok": false, "error": "<why>"}.',
    ),
]


async def _check(name: str, tools: list[str], prompt: str) -> tuple[str, bool, str]:
    run = await run_agent(role=f"smoke-{name}", prompt=prompt, allowed_tools=tools, max_turns=6)
    data = extract_json(run.text)
    if not run.ok:
        return name, False, run.error or "session failed"
    if not isinstance(data, dict) or not data.get("ok"):
        detail = (data or {}).get("error") if isinstance(data, dict) else run.text[-300:]
        return name, False, str(detail)
    extra = {k: v for k, v in data.items() if k != "ok"}
    return name, True, str(extra)


def _check_telegram() -> tuple[str, bool | None, str]:
    """getMe proves the token; the chat id is only checked for presence,
    since proving it would mean sending a message. None: not configured,
    which is fine (Telegram is optional)."""
    from jobbot import telegram
    if not telegram.configured():
        return "telegram", None, "not configured (optional: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)"
    ok, detail = telegram._call("getMe", {})
    return "telegram", ok, "token accepted" if ok else detail


async def main() -> int:
    results = list(await asyncio.gather(*(_check(*c) for c in CHECKS)))
    results.append(_check_telegram())
    failed = 0
    for name, ok, detail in results:
        print(f"{'SKIP' if ok is None else 'PASS' if ok else 'FAIL'}  {name:10} {detail}")
        failed += ok is False
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
