"""Verify / notify phases, with the agent runtime faked.

No network, no real ledgers: sent.jsonl, attempts.jsonl, the runs dir and
needs-review/ are all redirected into a temp dir for every test.
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from jobbot import attempts, notify
from jobbot.orchestrator import contracts
from jobbot.orchestrator.contracts import Claim, RunContext
from jobbot.orchestrator.phases import notify as notify_phase
from jobbot.orchestrator.phases import verify as verify_phase


class _Res:
    def __init__(self, text="", ok=True, error=""):
        self.text, self.ok, self.error = text, ok, error


def _extract_json(text):
    blocks = re.findall(r"```json\s*(.*?)```", text or "", re.S)
    return json.loads(blocks[-1]) if blocks else None


def _fake_agent(payload, ok=True):
    calls = []

    async def run_agent(**kwargs):
        calls.append(kwargs)
        if isinstance(payload, Exception):
            raise payload
        return _Res(f"done\n```json\n{json.dumps(payload)}\n```", ok=ok, error="" if ok else "boom")

    run_agent.calls = calls
    return run_agent


class _TempState(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.sent = self.tmp / "sent.jsonl"
        self.att = self.tmp / "attempts.jsonl"
        self.patches = [
            patch.object(notify, "_LEDGER", self.sent),
            patch.object(attempts, "_ATTEMPTS", self.att),
            patch.object(contracts, "RUNS", self.tmp / "runs"),
            patch.object(contracts, "NEEDS_REVIEW", self.tmp / "needs-review"),
            patch.object(verify_phase.agents, "extract_json", _extract_json, create=True),
        ]
        for p in self.patches:
            p.start()
        self.ctx = RunContext("run-test", mode="clean")

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def write_claims(self, *claims):
        d = contracts.claims_dir(self.ctx.run_id)
        d.mkdir(parents=True, exist_ok=True)
        with (d / "ashby.jsonl").open("a") as f:
            for c in claims:
                f.write(c.to_json() + "\n")

    def sent_rows(self):
        if not self.sent.exists():
            return []
        return [json.loads(l) for l in self.sent.read_text().splitlines() if l.strip()]

    def attempt_rows(self):
        if not self.att.exists():
            return []
        return [json.loads(l) for l in self.att.read_text().splitlines() if l.strip()]


def _claim(job_id="j1", text="Thank you for applying! Your application has been received.",
           url="https://jobs.ashbyhq.com/acme/123/application", ev_url=None):
    return Claim(job_id=job_id, company="Acme", title="SWE Intern", apply_url=url,
                 portal="ashby", outcome="submitted", evidence_text=text,
                 evidence_url=ev_url if ev_url is not None else url, score=80,
                 sponsorship_confidence="high")


class TestVerify(_TempState):
    def run_verify(self, payload, ok=True):
        fake = _fake_agent(payload, ok)
        with patch.object(verify_phase.agents, "run_agent", fake, create=True):
            return asyncio.run(verify_phase.run(self.ctx)), fake

    def test_no_claims_is_ok_and_runs_no_agent(self):
        res, fake = self.run_verify([])
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.counts["claimed"], 0)
        self.assertEqual(fake.calls, [])

    def test_page_evidence_verified_and_promoted(self):
        self.write_claims(_claim())
        res, _ = self.run_verify([{"job_id": "j1", "verdict": "verified", "evidence_kind": "page"}])
        self.assertEqual(res.status, "ok")
        self.assertEqual([r["job_id"] for r in self.sent_rows()], ["j1"])
        self.assertEqual(self.sent_rows()[0]["sponsorship_confidence"], "high")
        self.assertEqual(self.attempt_rows()[0]["outcome"], "submitted")

    def test_model_verified_without_real_evidence_is_overridden(self):
        # Form-error page: the model says verified, the code says no.
        self.write_claims(_claim(text="Your form needs corrections. Thank you for applying."))
        res, _ = self.run_verify([{"job_id": "j1", "verdict": "verified", "evidence_kind": "page"}])
        self.assertEqual(res.status, "degraded")
        self.assertEqual(self.sent_rows(), [])
        self.assertEqual(self.attempt_rows()[0]["outcome"], "uncertain")

    def test_page_evidence_on_wrong_host_is_rejected(self):
        self.write_claims(_claim(ev_url="https://evil.example.com/thanks"))
        res, _ = self.run_verify([{"job_id": "j1", "verdict": "verified", "evidence_kind": "page"}])
        self.assertEqual(res.counts["verified"], 0)
        self.assertEqual(self.sent_rows(), [])

    def test_email_evidence_needs_a_message_id(self):
        self.write_claims(_claim(job_id="a", text=""), _claim(job_id="b", text=""))
        res, _ = self.run_verify([
            {"job_id": "a", "verdict": "verified", "evidence_kind": "email", "evidence_ref": "msg_123"},
            {"job_id": "b", "verdict": "verified", "evidence_kind": "email", "evidence_ref": ""},
        ])
        self.assertEqual([r["job_id"] for r in self.sent_rows()], ["a"])
        self.assertEqual(res.counts["unverified"], 1)

    def test_unverified_writes_uncertain_note(self):
        self.write_claims(_claim(text=""))
        self.run_verify([{"job_id": "j1", "verdict": "unverified", "notes": "no email"}])
        notes = list((self.tmp / "needs-review").glob("UNCERTAIN-*.md"))
        self.assertEqual(len(notes), 1)
        self.assertIn("j1", notes[0].read_text())

    def test_failed_session_means_everything_unverified(self):
        self.write_claims(_claim())
        res, _ = self.run_verify([], ok=False)
        self.assertEqual(res.status, "degraded")
        self.assertEqual(self.sent_rows(), [])
        self.assertEqual(self.attempt_rows()[0]["outcome"], "uncertain")

    def test_location_is_persisted_for_the_confirmation(self):
        self.ctx.queue_rows = [{"job_id": "j1", "location": "San Francisco, CA", "score": 80}]
        self.write_claims(_claim())
        self.run_verify([{"job_id": "j1", "verdict": "verified", "evidence_kind": "page"}])
        self.assertEqual(self.sent_rows()[0]["location"], "San Francisco, CA")

    def test_promotion_is_idempotent(self):
        self.sent.write_text(json.dumps({"job_id": "j1", "notified": False}) + "\n")
        self.write_claims(_claim())
        res, _ = self.run_verify([{"job_id": "j1", "verdict": "verified", "evidence_kind": "page"}])
        self.assertEqual(len(self.sent_rows()), 1)
        self.assertEqual(res.counts["already_sent"], 1)

    def test_verifier_tools_are_read_only(self):
        self.assertIsNone(verify_phase.deny_unlisted("mcp__claude_ai_Gmail__search_threads", {}))
        self.assertIsNotNone(verify_phase.deny_unlisted("mcp__claude_ai_Gmail__send_message", {}))
        self.assertIsNotNone(verify_phase.deny_unlisted("mcp__browseros-neo__act", {}))


class TestNotify(_TempState):
    """Telegram (optional): sent from code, no agent session, no relay."""

    def setUp(self):
        super().setUp()
        self.sends = []
        self.fail_on = set()   # indexes of sends that fail
        self.configured = True

        def fake_announce(row):
            i = len(self.sends)
            self.sends.append(("announce", row["job_id"]))
            return i not in self.fail_on

        def fake_text(text):
            i = len(self.sends)
            self.sends.append(("text", text))
            return i not in self.fail_on

        self.tg = [
            patch.object(notify_phase.telegram, "announce_application", fake_announce),
            patch.object(notify_phase.telegram, "send_text", fake_text),
            patch.object(notify_phase.telegram, "configured", lambda: self.configured),
        ]
        for p in self.tg:
            p.start()

    def tearDown(self):
        for p in reversed(self.tg):
            p.stop()
        super().tearDown()

    def seed(self, *rows):
        with self.sent.open("a") as f:
            for r in rows:
                f.write(json.dumps(r) + "\n")

    def row(self, job_id, days_ago=0, company="Acme", location="Austin, TX"):
        when = (datetime.now() - timedelta(days=days_ago)).isoformat(timespec="seconds")
        return {"job_id": job_id, "company": company, "title": "SWE", "score": 80,
                "sponsorship_confidence": "high", "location": location,
                "submitted_at": when, "notified": False}

    def run_notify(self, mode="clean", digest_at=0):
        """Pin the digest threshold rather than inherit it from `.env`.

        These cases assert the per-row path (one announce per application,
        canary ordering, partial-failure marking). A non-zero
        `TELEGRAM_DIGEST_AT` in `.env` routes the phase down the single-digest
        path instead, so leaving it ambient makes them fail depending on the
        machine.
        """
        self.ctx.mode = mode
        with patch.object(notify_phase.personal_config, "TELEGRAM_DIGEST_AT", digest_at):
            return asyncio.run(notify_phase.run(self.ctx))

    def notified(self):
        return {r["job_id"]: r["notified"] for r in self.sent_rows()}

    def test_no_agent_session(self):
        self.assertFalse(hasattr(notify_phase, "agents"))

    def test_prepare_mode_skips(self):
        self.seed(self.row("t1"))
        res = self.run_notify(mode="prepare")
        self.assertEqual(res.status, "skipped")
        self.assertEqual(self.sends, [])

    def test_nothing_pending_sends_nothing(self):
        res = self.run_notify()
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.counts["messages"], 0)
        self.assertEqual(self.sends, [])

    def test_unconfigured_is_skipped_and_keeps_everything_pending(self):
        # Optional channel: not set up is not a problem with the run.
        self.configured = False
        self.seed(self.row("t1"))
        res = self.run_notify()
        self.assertEqual(res.status, "skipped")
        self.assertIn("not configured", res.notes[0])
        self.assertEqual(self.sends, [])
        self.assertEqual(self.notified(), {"t1": False})

    def test_first_message_failure_marks_nothing_and_stops(self):
        self.fail_on = {0}
        self.seed(self.row("t1"), self.row("t2"))
        res = self.run_notify()
        self.assertEqual(res.status, "degraded")
        self.assertEqual(len(self.sends), 1)
        self.assertEqual(self.notified(), {"t1": False, "t2": False})

    def test_partial_success_marks_only_delivered(self):
        self.seed(self.row("t1"), self.row("t2"), self.row("o1", days_ago=3), self.row("o2", days_ago=4))
        self.fail_on = {1}  # t2's announce fails
        res = self.run_notify()
        self.assertEqual(res.status, "degraded")
        self.assertEqual(self.notified(), {"t1": True, "t2": False, "o1": True, "o2": True})

    def test_today_gets_one_announce_each_backlog_one_summary(self):
        self.seed(self.row("t1"), self.row("o1", 2, "Old Co"), self.row("o2", 3, "Older Co"))
        res = self.run_notify()
        self.assertEqual(res.status, "ok")
        self.assertEqual(self.sends[0], ("announce", "t1"))
        self.assertEqual(self.sends[1][0], "text")
        self.assertIn("Old Co", self.sends[1][1])
        self.assertIn("2 confirmed", self.sends[1][1])
        self.assertEqual(len(self.sends), 2)


if __name__ == "__main__":
    unittest.main()


class TestReadableLocation(unittest.TestCase):
    def test_ashby_pipe_format(self):
        from jobbot import notify
        self.assertEqual(notify._readable_location("US | Massachusetts | Boston"), "Boston, Massachusetts")
        self.assertEqual(notify._readable_location("San Francisco, CA"), "San Francisco, CA")
