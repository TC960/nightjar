"""The responses phase: Gmail read-only, code decides what is recorded."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobbot import responses
from jobbot.orchestrator import runner
from jobbot.orchestrator.contracts import RunContext
from jobbot.orchestrator.phases import responses as phase


def _extract_json(text):
    import re
    m = re.findall(r"```json\s*(\{.*?\})\s*```", text or "", re.S)
    return json.loads(m[-1]) if m else None


class TestResponsesPhase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        sent = d / "sent.jsonl"
        sent.write_text(json.dumps({"job_id": "j1", "company": "Acme", "title": "SWE"}) + "\n")
        for p in (patch.object(responses, "PATH", d / "responses.jsonl"),
                  patch.object(responses, "SENT", sent)):
            p.start()
            self.addCleanup(p.stop)

    def run_with(self, text, ok=True):
        seen = {}

        async def run_agent(**kw):
            seen.update(kw)
            return SimpleNamespace(ok=ok, text=text, error="" if ok else "boom")
        fake = SimpleNamespace(run_agent=run_agent, extract_json=_extract_json)
        with patch.object(phase, "agents", fake):
            res = asyncio.run(phase.run(RunContext("r1")))
        return res, seen

    def test_records_valid_items_and_refuses_the_rest(self):
        body = {"responses": [
            {"message_id": "m1", "company": "Acme", "status": "rejected", "date": "2026-10-06"},
            {"company": "Acme", "status": "rejected"},
        ]}
        res, seen = self.run_with("done\n```json\n" + json.dumps(body) + "\n```")
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.counts["new"], 1)
        self.assertEqual(res.counts["refused"], 1)
        self.assertEqual(responses.rejected_companies(), ["Acme"])
        self.assertEqual(responses.load()[0]["job_id"], "j1")
        self.assertIn("Acme", seen["prompt"])
        self.assertEqual(set(seen["allowed_tools"]), set(phase.ALLOWED_TOOLS))

    def test_session_failure_is_degraded_not_failed(self):
        res, _ = self.run_with("", ok=False)
        self.assertEqual(res.status, "degraded")
        res, _ = self.run_with("no json here")
        self.assertEqual(res.status, "degraded")

    def test_deny_hook_allows_only_gmail_reads(self):
        self.assertIsNone(phase.deny_unlisted("mcp__claude_ai_Gmail__get_message", {}))
        for tool in ("mcp__claude_ai_Gmail__send_message", "Bash", "Write",
                     "mcp__browseros-neo__act"):
            self.assertIsNotNone(phase.deny_unlisted(tool, {}))

    def test_prepare_mode_skips(self):
        res = asyncio.run(phase.run(RunContext("r1", mode="prepare")))
        self.assertEqual(res.status, "skipped")

    def test_runs_after_preflight_and_before_apply(self):
        p = list(runner.PHASES)
        self.assertLess(p.index("responses"), p.index("apply"))
        self.assertLess(p.index("preflight"), p.index("responses"))

    def test_prompt_names_no_person(self):
        text = phase.build_prompt("2026/01/01", ["Acme"])
        self.assertIn("the job candidate's Gmail", text)
        self.assertIn("after:2026/01/01", text)

    def test_first_scan_starts_the_day_before_the_first_application(self):
        responses.SENT.write_text(
            json.dumps({"job_id": "j1", "company": "Acme", "submitted_at": "2026-03-10T09:00:00"}) + "\n"
            + json.dumps({"job_id": "j2", "company": "Initech", "submitted_at": "2026-02-01T09:00:00"}) + "\n")
        self.assertEqual(phase._since(), "2026/01/31")

    def test_later_scans_overlap_the_newest_response(self):
        responses.record([{"message_id": "m1", "company": "Acme", "status": "rejected"}], "t")
        newest = responses.load()[0]["recorded_at"][:10]
        from datetime import datetime, timedelta
        want = (datetime.fromisoformat(newest) - timedelta(days=phase.OVERLAP_DAYS)).strftime("%Y/%m/%d")
        self.assertEqual(phase._since(), want)


if __name__ == "__main__":
    unittest.main()
