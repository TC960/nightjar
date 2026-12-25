"""jobbot.orchestrator.agents: permission gating and JSON extraction. No network."""
import asyncio
import os
import unittest
from unittest.mock import patch

from jobbot.orchestrator import agents


def _run(coro):
    return asyncio.run(coro)


class TestExtractJson(unittest.TestCase):
    def test_last_block_wins(self):
        text = 'a ```json\n{"n": 1}\n``` b ```json\n{"n": 2}\n```'
        self.assertEqual(agents.extract_json(text), {"n": 2})

    def test_skips_unparseable_trailing_block(self):
        text = '```json\n[1, 2]\n``` then ```json\n{broken\n```'
        self.assertEqual(agents.extract_json(text), [1, 2])

    def test_none_when_absent(self):
        self.assertIsNone(agents.extract_json("no json here"))
        self.assertIsNone(agents.extract_json(""))


class TestAllowList(unittest.TestCase):
    def test_exact_server_and_wildcard(self):
        allowed = ["Read", "mcp__browseros-neo", "mcp__claude_ai_Gmail__search_*"]
        self.assertTrue(agents._is_allowed("Read", allowed))
        self.assertTrue(agents._is_allowed("mcp__browseros-neo__tabs", allowed))
        self.assertTrue(agents._is_allowed("mcp__claude_ai_Gmail__search_threads", allowed))
        self.assertFalse(agents._is_allowed("mcp__claude_ai_Gmail__send_message", allowed))
        self.assertFalse(agents._is_allowed("mcp__browseros-neo-evil__tabs", allowed))
        self.assertFalse(agents._is_allowed("WebSearch", allowed))

    def test_bash_pattern_matches_command(self):
        allowed = ["Bash(/srv/jobbot/.venv/bin/python *)"]
        self.assertTrue(agents._is_allowed(
            "Bash", allowed, {"command": "/srv/jobbot/.venv/bin/python -c 'x'"}))
        self.assertFalse(agents._is_allowed("Bash", allowed, {"command": "git push origin main"}))
        self.assertFalse(agents._is_allowed("Bash", allowed, {}))


class TestPreToolHook(unittest.TestCase):
    """The hook is the real gate: user-settings allow rules would otherwise
    auto-approve WebSearch, git push, pip install."""

    def test_denies_tool_outside_allow_list(self):
        hook = agents.make_pretool_hook(["Read"])
        out = _run(hook({"tool_name": "WebSearch", "tool_input": {}}, None, None))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_allows_listed_tool(self):
        hook = agents.make_pretool_hook(["Read"])
        self.assertEqual(_run(hook({"tool_name": "Read", "tool_input": {}}, None, None)), {})

    def test_deny_hook_vetoes_allowed_tool_on_input(self):
        def no_ledger(name, tool_input):
            if "sent.jsonl" in tool_input.get("command", ""):
                return "workers may not write the ledger"
        hook = agents.make_pretool_hook(["Bash"], [no_ledger])
        out = _run(hook({"tool_name": "Bash", "tool_input": {"command": "echo x >> sent.jsonl"}},
                        None, None))
        self.assertIn("ledger", out["hookSpecificOutput"]["permissionDecisionReason"])
        self.assertEqual(_run(hook({"tool_name": "Bash", "tool_input": {"command": "ls"}},
                                   None, None)), {})

    def test_broken_deny_hook_fails_closed(self):
        def broken(name, tool_input):
            raise RuntimeError("boom")
        hook = agents.make_pretool_hook(["Bash"], [broken])
        out = _run(hook({"tool_name": "Bash", "tool_input": {"command": "ls"}}, None, None))
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")


class TestAlwaysAllowed(unittest.TestCase):
    def test_toolsearch_always_allowed(self):
        # MCP tools are deferred; without ToolSearch none can be called.
        self.assertIn("ToolSearch", agents.ALWAYS_ALLOWED)


class TestCanUseTool(unittest.TestCase):
    def test_deny_by_default(self):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny
        cb = agents.make_can_use_tool(["Read"])
        self.assertIsInstance(_run(cb("WebSearch", {}, None)), PermissionResultDeny)
        self.assertIsInstance(_run(cb("Read", {}, None)), PermissionResultAllow)


class TestAuthScrub(unittest.TestCase):
    def test_key_removed_during_run_and_restored(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-test"}):
            agents._scrub_auth_env()
            agents._scrub_auth_env()  # nested / concurrent agents
            self.assertNotIn("ANTHROPIC_API_KEY", os.environ)
            agents._restore_auth_env()
            self.assertNotIn("ANTHROPIC_API_KEY", os.environ)  # one still running
            agents._restore_auth_env()
            self.assertEqual(os.environ.get("ANTHROPIC_API_KEY"), "sk-test")


class TestRunAgentNeverRaises(unittest.TestCase):
    def test_query_exception_becomes_failed_run(self):
        async def boom(**_):
            raise RuntimeError("cli missing")
            yield  # pragma: no cover

        with patch("claude_agent_sdk.query", boom), patch.object(agents, "_log"):
            run = _run(agents.run_agent(role="t", prompt="x", allowed_tools=[]))
        self.assertFalse(run.ok)
        self.assertIn("cli missing", run.error)


if __name__ == "__main__":
    unittest.main()
