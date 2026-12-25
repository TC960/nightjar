"""Run one unattended agent session through the Claude Agent SDK.

Every agent the orchestrator starts goes through `run_agent`. Its job is to
make each session safe to leave alone overnight, without resorting to
`bypassPermissions`:

* **Deny by default, enforced in a hook.** A PreToolUse hook checks EVERY
  call against `allowed_tools` and then runs `deny_hooks` on the tool's input
  (e.g. a Bash command that writes `sent.jsonl`). It has to be a hook: allow
  rules in the user's own ~/.claude/settings.json (`Bash(git push *)`,
  `Bash(pip install *)`, `WebSearch`, ...) are loaded with the user settings
  and would auto-approve those calls before `can_use_tool` is ever asked.
  `can_use_tool` stays as a second, deny-by-default line.
* **Tools come from the user's own Claude Code config.**
  `setting_sources=["user"]` loads the user-scope MCP servers in
  ~/.claude.json (browseros-neo at 127.0.0.1:9010) and the claude.ai
  connectors (Gmail).
* **No API key reaches the CLI.** The SDK copies `os.environ` into the
  subprocess. If `ANTHROPIC_API_KEY` from `.env` were in it, the CLI would
  authenticate with the key instead of the user's claude.ai login, and the
  claude.ai Gmail connector would silently vanish. The key is removed from
  `os.environ` while any agent is running and restored afterwards, because
  `ranker.py` still needs it in-process.

## Tool names in `allowed_tools` (verified by `jobbot.orchestrator.smoke`)

* A whole MCP server: `mcp__<server>`, e.g. `mcp__browseros-neo`. This
  allows every tool on that server.
* One tool: `mcp__<server>__<tool>`, e.g. `mcp__browseros-neo__tabs`.
* claude.ai connectors use the `claude_ai_` prefix, e.g.
  `mcp__claude_ai_Gmail__search_threads`.
* Name tools one by one wherever the server has anything that writes
  (Gmail). Use the server-level form only for a server whose every tool is
  acceptable.
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import warnings
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from .contracts import AGENT_MODEL, OUT, ROOT

#: Where each session's summary lands.
LOG_DIR = OUT / "logs" / "agents"

#: Always allowed. MCP tools are deferred: their schemas load through
#: ToolSearch, and with it denied no MCP tool can be called at all (found by
#: the smoke test). ToolSearch only loads schemas; every tool it surfaces still
#: goes through the allow-list.
ALWAYS_ALLOWED = ("ToolSearch",)

#: Auth variables that would override the claude.ai login in the CLI.
_AUTH_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

DenyHook = Callable[[str, dict], "str | None"]


@dataclass
class AgentRun:
    text: str            # all assistant text of the session, in order
    ok: bool
    error: str = ""
    cost_usd: float | None = None
    turns: int = 0
    session_id: str = ""


# --------------------------------------------------------------- auth scrub

_active = 0
_saved: dict[str, str] = {}


def _scrub_auth_env() -> None:
    global _active
    if _active == 0:
        for k in _AUTH_ENV:
            if k in os.environ:
                _saved[k] = os.environ.pop(k)
    _active += 1


def _restore_auth_env() -> None:
    global _active
    _active = max(0, _active - 1)
    if _active == 0:
        for k, v in _saved.items():
            os.environ.setdefault(k, v)
        _saved.clear()


# ------------------------------------------------------------ permissions


def _is_allowed(tool_name: str, allowed: Iterable[str], tool_input: dict | None = None) -> bool:
    """Mirror of how the CLI treats `allowed_tools`: exact name, a
    server-level `mcp__<server>` entry, a trailing `*` wildcard, or
    `Bash(<glob>)` matched against the command."""
    for a in allowed:
        if tool_name == a:
            return True
        if a.startswith(tool_name + "(") and a.endswith(")"):
            pattern = a[len(tool_name) + 1:-1]
            arg = (tool_input or {}).get("command") or (tool_input or {}).get("file_path") or ""
            if fnmatch.fnmatchcase(str(arg).strip(), pattern):
                return True
            continue
        if a.startswith("mcp__") and a.count("__") == 1 and tool_name.startswith(a + "__"):
            return True
        if a.endswith("*") and tool_name.startswith(a[:-1]):
            return True
    return False


def make_can_use_tool(allowed: list[str], deny_hooks: Iterable[DenyHook] = ()):
    """Deny-by-default permission callback."""
    from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

    hooks = list(deny_hooks)

    async def can_use_tool(tool_name: str, tool_input: dict[str, Any], _ctx) -> Any:
        if not _is_allowed(tool_name, allowed, tool_input):
            return PermissionResultDeny(
                message=f"{tool_name} is not permitted for this agent. Do not retry it; "
                        "if the task cannot be done without it, park and say why.")
        for hook in hooks:
            reason = _safe_hook(hook, tool_name, tool_input)
            if reason:
                return PermissionResultDeny(message=reason)
        return PermissionResultAllow()

    return can_use_tool


def _safe_hook(hook: DenyHook, tool_name: str, tool_input: dict) -> str | None:
    try:
        return hook(tool_name, tool_input or {})
    except Exception as exc:  # a broken hook must fail closed
        return f"safety hook error ({exc}); call refused"


def _deny(reason: str) -> dict:
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }


def make_pretool_hook(allowed: list[str], deny_hooks: Iterable[DenyHook] = ()):
    """PreToolUse hook: the allow-list, then input-level vetoes, on every call."""
    hooks = list(deny_hooks)

    async def pretool(input_data: dict, _tool_use_id, _ctx) -> dict:
        name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input", {}) or {}
        if not _is_allowed(name, allowed, tool_input):
            return _deny(f"{name} is not permitted for this agent. Do not retry it; "
                         "if the task cannot be done without it, park and say why.")
        for hook in hooks:
            reason = _safe_hook(hook, name, tool_input)
            if reason:
                return _deny(reason)
        return {}

    return pretool


# --------------------------------------------------------------- json out

_FENCE = re.compile(r"```json\s*(.*?)```", re.S | re.I)


def extract_json(text: str):
    """The last ```json fenced block in `text`, parsed, or None."""
    blocks = _FENCE.findall(text or "")
    for raw in reversed(blocks):
        try:
            return json.loads(raw.strip())
        except Exception:
            continue
    return None


# -------------------------------------------------------------------- run


def _log(role: str, run: AgentRun, prompt: str) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        (LOG_DIR / f"{stamp}-{role}.json").write_text(json.dumps({
            "role": role, "ok": run.ok, "error": run.error, "turns": run.turns,
            "cost_usd": run.cost_usd, "session_id": run.session_id,
            "prompt_head": prompt[:2000], "text": run.text[-20000:],
        }, indent=2), encoding="utf-8")
    except Exception:
        pass


async def run_agent(
    *,
    role: str,
    prompt: str,
    system: str = "",
    allowed_tools: list[str],
    disallowed_tools: Iterable[str] = (),
    max_turns: int = 200,
    deny_hooks: Iterable[DenyHook] = (),
    cwd: Path = ROOT,
    model: str = AGENT_MODEL,
) -> AgentRun:
    """Run one session to completion. Never raises."""
    try:
        from claude_agent_sdk import (
            AssistantMessage, ClaudeAgentOptions, HookMatcher, ResultMessage, TextBlock, query,
        )
    except Exception as exc:
        return AgentRun(text="", ok=False, error=f"claude_agent_sdk unavailable: {exc}")

    deny_hooks = list(deny_hooks)
    allowed_tools = list(dict.fromkeys([*ALWAYS_ALLOWED, *allowed_tools]))
    # The SDK warns that allowed_tools shadows can_use_tool. Expected: the
    # PreToolUse hook is the real gate (see module docstring).
    warnings.filterwarnings("ignore", message=".*can_use_tool will not be invoked.*")
    options = ClaudeAgentOptions(
        model=model,
        effort="high",
        system_prompt=system or None,
        allowed_tools=list(allowed_tools),
        disallowed_tools=list(disallowed_tools),
        permission_mode="default",
        can_use_tool=make_can_use_tool(list(allowed_tools), deny_hooks),
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[
            make_pretool_hook(list(allowed_tools), deny_hooks)])]},
        setting_sources=["user"],
        max_turns=max_turns,
        cwd=str(cwd),
        stderr=lambda line: None,
    )

    async def _prompt_stream():
        # can_use_tool requires streaming input mode.
        yield {"type": "user", "message": {"role": "user", "content": prompt}}

    texts: list[str] = []
    run = AgentRun(text="", ok=False)
    _scrub_auth_env()
    try:
        async for msg in query(prompt=_prompt_stream(), options=options):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        texts.append(block.text)
            elif isinstance(msg, ResultMessage):
                run.turns = getattr(msg, "num_turns", 0) or 0
                run.cost_usd = getattr(msg, "total_cost_usd", None)
                run.session_id = getattr(msg, "session_id", "") or ""
                is_error = bool(getattr(msg, "is_error", False))
                result_text = getattr(msg, "result", None)
                if result_text and (not texts or texts[-1] != result_text):
                    texts.append(result_text)
                run.ok = not is_error
                if is_error:
                    run.error = f"session ended with error: {getattr(msg, 'subtype', '')}"
        run.text = "\n".join(texts)
        if not run.ok and not run.error:
            run.error = "no result message"
    except Exception as exc:
        run.ok = False
        run.error = f"{type(exc).__name__}: {exc}"
        run.text = "\n".join(texts)
    finally:
        _restore_auth_env()
    _log(role, run, prompt)
    return run


def run_agent_sync(**kwargs) -> AgentRun:
    return asyncio.run(run_agent(**kwargs))


if __name__ == "__main__":  # pragma: no cover
    print(run_agent_sync(role="echo", prompt=" ".join(sys.argv[1:]) or "Say hi.",
                         allowed_tools=[], max_turns=2))
