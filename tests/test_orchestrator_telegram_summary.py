"""The brief phase's Telegram summary: one message per run.

The full brief.md can run to ~90 KB, which would reach a phone as ~22
messages. contracts.RUNS points at a temp dir.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest import mock

from jobbot import telegram
from jobbot.orchestrator import contracts as C
from jobbot.orchestrator.phases import brief


def _claim(i: int, outcome: str = "submitted", portal: str = "greenhouse", reason: str = "") -> C.Claim:
    return C.Claim(job_id=f"j{i}", company=f"Company {i}", title=f"Software Engineer {i}",
                   apply_url=f"https://example.com/{i}", portal=portal, outcome=outcome, reason=reason)


class TestTelegramSummary(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._runs = C.RUNS
        C.RUNS = self.tmp / "runs"
        C.claims_dir("20261104-033000").mkdir(parents=True)
        self.ctx = C.RunContext(run_id="20261104-033000", mode="clean")
        q = mock.patch.object(C, "QUEUE", self.tmp / "queue.jsonl")
        q.start()
        self.addCleanup(q.stop)

    def tearDown(self):
        C.RUNS = self._runs

    def _write(self, claims: list[C.Claim], verified: set[str]):
        with (C.claims_dir(self.ctx.run_id) / "greenhouse.jsonl").open("w", encoding="utf-8") as fh:
            for c in claims:
                fh.write(c.to_json() + "\n")
        with (C.run_dir(self.ctx.run_id) / "verified.jsonl").open("w", encoding="utf-8") as fh:
            for c in claims:
                if c.job_id in verified:
                    fh.write(json.dumps(asdict(C.Verification(job_id=c.job_id, company=c.company,
                                                              verdict="verified"))) + "\n")

    def test_one_group_of_applications_and_only_verified_ones(self):
        claims = [_claim(1), _claim(2), _claim(3), _claim(4, outcome="parked")]
        self._write(claims, verified={"j1", "j2"})
        text = brief.telegram_summary(self.ctx, [])
        self.assertIn("Applied: 2 verified (greenhouse 2) · 1 parked", text)
        self.assertIn("- Company 1 — Software Engineer 1", text)
        self.assertNotIn("Company 3 —", text)  # claimed, not verified
        self.assertIn("1 claimed submission(s) had no evidence", text)

    def test_always_fits_one_message(self):
        claims = [_claim(i) for i in range(400)]
        self._write(claims, verified={c.job_id for c in claims})
        text = brief.telegram_summary(self.ctx, ["x" * 3000] * 50)
        self.assertLessEqual(len(text), brief.TELEGRAM_LIMIT)
        self.assertIn("+385 more", text)

    def test_problems_list_failed_phases_and_alerts(self):
        self._write([], verified=set())
        self.ctx.results = [C.PhaseResult("discover", "ok"),
                            C.PhaseResult("apply", "failed", notes=["neo is down"])]
        text = brief.telegram_summary(self.ctx, ["INVARIANT after discover: duplicate rows"])
        self.assertIn("- apply failed: neo is down", text)
        self.assertIn("- INVARIANT after discover: duplicate rows", text)
        self.assertNotIn("discover ok", text)

    def test_big_names_listed_best_first_with_links(self):
        self._write([], verified=set())
        rows = [{"company": "Tesla", "title": "SDE New Grad", "score": 71,
                 "apply_url": "https://www.tesla.com/careers/search/job/1"},
                {"company": "Apple", "title": "Software Engineer, University Grad", "score": 84,
                 "apply_url": "https://jobs.apple.com/en-us/details/2/"},
                {"company": "Acme", "title": "Software Engineer", "score": 90,
                 "apply_url": "https://job-boards.greenhouse.io/acme/jobs/3"}]
        C.QUEUE.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        text = brief.telegram_summary(self.ctx, [])
        self.assertIn("Big names to apply to yourself: 2 in the queue at 2 companies", text)
        self.assertLess(text.index("Apple — Software Engineer"), text.index("Tesla — SDE New Grad"))
        self.assertIn("https://www.tesla.com/careers/search/job/1", text)
        self.assertNotIn("Acme", text)  # a worker applies there

    def test_handoffs_and_accounts_need_the_candidate(self):
        self._write([_claim(1, outcome="parked", portal="lever", reason=C.HANDOFF_PREFIX + " hCaptcha")],
                    verified=set())
        text = brief.telegram_summary(self.ctx, [])
        self.assertIn("Needs you:", text)
        self.assertIn("- Submit 1 filled form(s) yourself: Company 1", text)

    def test_phase_sends_the_summary_not_the_full_brief(self):
        self._write([_claim(1)], verified={"j1"})
        from jobbot import brief as legacy
        with mock.patch.object(legacy, "render", return_value="standing " * 20000), \
                mock.patch.object(brief, "_refresh_trackers", return_value=[]), \
                mock.patch.object(telegram, "configured", return_value=True), \
                mock.patch.object(telegram, "send_run_brief", return_value=True) as send:
            asyncio.run(brief.run(self.ctx))
        sent = send.call_args.args[0]
        self.assertLessEqual(len(sent), brief.TELEGRAM_LIMIT)
        self.assertNotIn("standing", sent)
        self.assertIn("standing", (C.run_dir(self.ctx.run_id) / "brief.md").read_text(encoding="utf-8"))

    def test_unconfigured_telegram_writes_the_brief_and_sends_nothing(self):
        """Telegram is optional: without it the brief on disk is the record."""
        self._write([_claim(1)], verified={"j1"})
        from jobbot import brief as legacy
        with mock.patch.object(legacy, "render", return_value="standing"), \
                mock.patch.object(brief, "_refresh_trackers", return_value=[]), \
                mock.patch.object(telegram, "send_run_brief") as send:
            res = asyncio.run(brief.run(self.ctx))
        send.assert_not_called()
        self.assertEqual(res.status, "ok")
        self.assertTrue(any("Telegram not configured (optional)" in n for n in res.notes), res.notes)
        self.assertTrue((C.run_dir(self.ctx.run_id) / "brief.md").exists())

    def test_fast_lane_sends_no_summary(self):
        self._write([], verified=set())
        from jobbot import brief as legacy
        with mock.patch.object(legacy, "render", return_value="standing"), \
                mock.patch.object(brief, "_refresh_trackers", return_value=[]), \
                mock.patch.object(brief, "SEND_TELEGRAM", False), \
                mock.patch.object(telegram, "configured", return_value=True), \
                mock.patch.object(telegram, "send_run_brief") as send:
            res = asyncio.run(brief.run(self.ctx))
        send.assert_not_called()
        self.assertTrue(any("fast lane" in n for n in res.notes), res.notes)


if __name__ == "__main__":
    unittest.main()
