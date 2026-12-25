"""A request already answered is not paid for again.

2026-11-17: the ranker re-scored ~2,080 rows and the reviewer re-read 800,
every night, nearly all of them byte-identical to the night before. Answers
are now remembered by request fingerprint (ranker.RESULT_CACHE_PATH). Fully
offline: the client is a MagicMock.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from jobbot import personal_config, ranker


def _row(company, description="Build data pipelines in Python."):
    return {"job_id": f"job-{company}", "title": "Software Engineer New Grad", "company": company,
            "apply_url": f"https://example.com/{company}", "location": "San Francisco, CA",
            "description": description}


def _ok(custom_id, score):
    block = SimpleNamespace(type="text", text=json.dumps(
        {"score": score, "reason": "fit", "confidence": "high"}))
    msg = SimpleNamespace(content=[block], usage=None)
    return SimpleNamespace(custom_id=custom_id, result=SimpleNamespace(type="succeeded", message=msg))


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(ranker, "INFLIGHT_PATH", Path(self.tmp.name) / "inflight.json"),
            patch.object(ranker, "RESULT_CACHE_PATH", Path(self.tmp.name) / "memo.jsonl"),
            patch.object(ranker.time, "sleep", lambda s: None),
            patch.object(personal_config, "PERSONAL_RANKING_ENABLED", True),
            patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-fake"}),
            patch("jobbot.ranker.load_resume", return_value="fake resume"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def client(self, results):
        c = MagicMock()
        c.messages.batches.create.return_value = SimpleNamespace(id="b", processing_status="in_progress")
        c.messages.batches.retrieve.return_value = SimpleNamespace(id="b", processing_status="ended")
        c.messages.batches.results.return_value = results
        return c

    def score(self, client, rows):
        with patch("anthropic.Anthropic", return_value=client):
            return ranker.score_jobs(rows)

    def submitted(self, client):
        return [r["params"]["messages"][0]["content"]
                for r in client.messages.batches.create.call_args.kwargs["requests"]]

    def memo(self):
        p = ranker.RESULT_CACHE_PATH
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


class TestUnchangedRequestsAreNotResent(_Base):
    def test_second_night_identical_rows_submit_nothing_and_keep_their_scores(self):
        rows = [_row("Acme"), _row("Beta")]
        first = self.score(self.client([_ok("row-0", 81), _ok("row-1", 64)]), rows)
        second_client = self.client([])
        second = self.score(second_client, rows)
        second_client.messages.batches.create.assert_not_called()
        self.assertEqual({r["company"]: r["score"] for r in second},
                         {r["company"]: r["score"] for r in first})
        self.assertEqual({r["company"]: r["score"] for r in second}, {"Acme": 81, "Beta": 64})

    def test_a_changed_posting_is_rescored_and_the_rest_reused(self):
        self.score(self.client([_ok("row-0", 81), _ok("row-1", 64)]), [_row("Acme"), _row("Beta")])
        c = self.client([_ok("row-1", 20)])  # custom_id keeps the row's index
        out = self.score(c, [_row("Acme"), _row("Beta", "Requires 5+ years of experience.")])
        sent = self.submitted(c)
        self.assertEqual(len(sent), 1)
        self.assertIn("Requires 5+ years", sent[0])
        self.assertEqual({r["company"]: r["score"] for r in out}, {"Acme": 81, "Beta": 20})

    def test_a_new_prompt_rescores_everything(self):
        self.score(self.client([_ok("row-0", 81)]), [_row("Acme")])
        c = self.client([_ok("row-0", 70)])
        new_rule = ranker.system_preamble() + "New rule.\n"
        with patch.object(ranker, "system_preamble", return_value=new_rule):
            out = self.score(c, [_row("Acme")])
        self.assertEqual(len(self.submitted(c)), 1)
        self.assertEqual(out[0]["score"], 70)

    def test_failed_rows_are_not_remembered(self):
        c = self.client([_ok("row-0", 81)])  # row-1 never comes back
        self.score(c, [_row("Acme"), _row("Beta")])
        self.assertEqual(len(self.memo()), 1)
        c2 = self.client([_ok("row-1", 55)])
        out = self.score(c2, [_row("Acme"), _row("Beta")])
        self.assertEqual(len(self.submitted(c2)), 1)
        self.assertEqual({r["company"]: r["score"] for r in out}, {"Acme": 81, "Beta": 55})


class TestExpiry(_Base):
    def _age(self, **fields):
        entries = self.memo()
        for e in entries:
            e.update(fields)
        ranker.RESULT_CACHE_PATH.write_text("".join(json.dumps(e) + "\n" for e in entries))

    def test_an_answer_past_max_age_is_asked_again(self):
        self.score(self.client([_ok("row-0", 81)]), [_row("Acme")])
        old = (datetime.now() - timedelta(days=ranker._RESULT_MAX_AGE_DAYS + 1)).isoformat()
        self._age(created_at=old)
        c = self.client([_ok("row-0", 75)])
        out = self.score(c, [_row("Acme")])
        self.assertEqual(len(self.submitted(c)), 1)
        self.assertEqual(out[0]["score"], 75)

    def test_reuse_keeps_created_at_so_max_age_still_applies(self):
        self.score(self.client([_ok("row-0", 81)]), [_row("Acme")])
        created = self.memo()[0]["created_at"]
        self.score(self.client([]), [_row("Acme")])
        self.assertEqual(self.memo()[0]["created_at"], created)

    def test_an_idle_answer_is_forgotten(self):
        self.score(self.client([_ok("row-0", 81)]), [_row("Acme")])
        idle = (datetime.now() - timedelta(days=ranker._RESULT_IDLE_DAYS + 1)).isoformat()
        self._age(used_at=idle)
        self.assertEqual(ranker._result_cache_read(), {})


class TestFingerprint(unittest.TestCase):
    def test_cache_control_does_not_change_the_fingerprint(self):
        a = ranker._request_params(_row("Acme"), [{"type": "text", "text": "S",
                                                   "cache_control": {"type": "ephemeral"}}])
        b = ranker._request_params(_row("Acme"), [{"type": "text", "text": "S",
                                                   "cache_control": {"type": "ephemeral", "ttl": "1h"}}])
        self.assertEqual(ranker._fingerprint(a), ranker._fingerprint(b))

    def test_content_changes_the_fingerprint(self):
        system = ranker._system_block("P")
        self.assertNotEqual(ranker._fingerprint(ranker._request_params(_row("Acme"), system)),
                            ranker._fingerprint(ranker._request_params(_row("Beta"), system)))


class TestScoreNowSharesTheMemo(_Base):
    def test_fastlane_answer_spares_the_nightly_batch(self):
        c = MagicMock()
        block = SimpleNamespace(type="text", text=json.dumps(
            {"score": 77, "reason": "fit", "confidence": "high"}))
        c.messages.create.return_value = SimpleNamespace(content=[block])
        with patch("anthropic.Anthropic", return_value=c):
            now = ranker.score_now([_row("Acme")])
        self.assertEqual(now[0]["score"], 77)
        night = self.client([])
        out = self.score(night, [_row("Acme")])
        night.messages.batches.create.assert_not_called()
        self.assertEqual(out[0]["score"], 77)


class TestTestsNeverTouchTheRealMemo(unittest.TestCase):
    def test_real_path_is_inert_under_a_test_runner(self):
        self.assertEqual(ranker.RESULT_CACHE_PATH, ranker._REAL_RESULT_CACHE_PATH)
        self.assertFalse(ranker._result_cache_enabled())
        with patch.object(Path, "write_text", side_effect=AssertionError("wrote")):
            ranker._remember({}, ["fp"], {0: {"score": 1}}, "ranker")
        self.assertEqual(ranker._result_cache_read(), {})


if __name__ == "__main__":
    unittest.main()
