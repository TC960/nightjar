"""A transient API error must not throw away a submitted batch.

2026-10-11: one "Request timed out or interrupted" on one of ~180 polls of a
2,725-request batch propagated out of run_batch, every row came back
unranked, and the overwrite guard (correctly) kept the night's discoveries out
of the queue. Fully offline: the client is a MagicMock and the errors are the
real anthropic exception classes.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import anthropic

from jobbot import personal_config, ranker


def _make(cls, text, status_code=None):
    """A real anthropic exception instance, without the SDK's HTTP plumbing
    (its request type changes between SDK versions; only the class and
    `status_code` matter to `_is_transient`)."""
    exc = cls.__new__(cls)
    Exception.__init__(exc, text)
    if status_code is not None:
        exc.status_code = status_code
    return exc


def _conn():
    return _make(anthropic.APIConnectionError, "Connection error.")


def _timeout():
    return _make(anthropic.APITimeoutError, "Request timed out or interrupted.")


def _status(code):
    return _make(anthropic.APIStatusError, f"HTTP {code}", status_code=code)


def _row(company):
    return {"job_id": f"job-{company}", "title": "Software Engineer New Grad", "company": company,
            "apply_url": f"https://example.com/{company}", "location": "San Francisco, CA"}


def _ok(custom_id, score):
    block = SimpleNamespace(type="text", text=json.dumps({"score": score, "reason": "fit"}))
    msg = SimpleNamespace(content=[block], usage=None)
    return SimpleNamespace(custom_id=custom_id, result=SimpleNamespace(type="succeeded", message=msg))


def _ended(bid="batch_new"):
    return SimpleNamespace(id=bid, processing_status="ended")


def _running(bid="batch_new"):
    return SimpleNamespace(id=bid, processing_status="in_progress")


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            patch.object(ranker, "INFLIGHT_PATH", Path(self.tmp.name) / "inflight.json"),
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

    def client(self):
        c = MagicMock()
        c.messages.batches.create.return_value = _running()
        c.messages.batches.retrieve.return_value = _ended()
        return c

    def score(self, client, rows):
        with patch("anthropic.Anthropic", return_value=client):
            return ranker.score_jobs(rows)

    def inflight(self):
        p = ranker.INFLIGHT_PATH
        return json.loads(p.read_text()) if p.exists() else {}


class TestTransientIsRetried(_Base):
    def test_timeout_on_a_poll_then_success_scores_the_rows(self):
        c = self.client()
        c.messages.batches.retrieve.side_effect = [_running(), _timeout(), _conn(), _ended()]
        c.messages.batches.results.return_value = [_ok("row-0", 81), _ok("row-1", 64)]
        out = self.score(c, [_row("Acme"), _row("Beta")])
        self.assertEqual({r["company"]: r["score"] for r in out}, {"Acme": 81, "Beta": 64})
        self.assertEqual(c.messages.batches.create.call_count, 1)

    def test_overloaded_529_and_500_are_transient(self):
        self.assertTrue(ranker._is_transient(_status(529)))
        self.assertTrue(ranker._is_transient(_status(500)))
        self.assertTrue(ranker._is_transient(_status(429)))
        self.assertFalse(ranker._is_transient(_status(400)))
        self.assertFalse(ranker._is_transient(_status(404)))
        self.assertFalse(ranker._is_transient(ValueError("x")))

    def test_results_stream_dying_midway_is_refetched_and_each_row_scored_once(self):
        c = self.client()
        calls = {"n": 0}

        def results(_bid):
            calls["n"] += 1
            if calls["n"] == 1:
                def broken():
                    yield _ok("row-0", 70)
                    raise _conn()
                return broken()
            return iter([_ok("row-0", 70), _ok("row-1", 55), _ok("row-2", 90)])

        c.messages.batches.results.side_effect = results
        out = self.score(c, [_row("A"), _row("B"), _row("C")])
        self.assertEqual(calls["n"], 2)
        self.assertEqual(sorted(r["company"] for r in out), ["A", "B", "C"])
        self.assertEqual({r["company"]: r["score"] for r in out}, {"A": 70, "B": 55, "C": 90})

    def test_success_clears_the_inflight_record(self):
        c = self.client()
        c.messages.batches.results.return_value = [_ok("row-0", 80)]
        self.score(c, [_row("Acme")])
        self.assertEqual(self.inflight(), {})


class TestRealFailuresStillFailSoft(_Base):
    def test_persistent_transient_errors_fail_soft_and_keep_the_batch(self):
        c = self.client()
        c.messages.batches.retrieve.side_effect = _conn()
        rows = [_row("Acme"), _row("Beta")]
        out = self.score(c, rows)
        self.assertEqual(out, rows)
        self.assertNotIn("score", out[0])
        self.assertEqual(c.messages.batches.retrieve.call_count, ranker._TRANSIENT_RETRIES + 1)
        recs = self.inflight()["ranker"]
        self.assertEqual([r["id"] for r in recs], ["batch_new"])
        self.assertEqual(recs[0]["requests"], 2)

    def test_non_transient_error_is_not_retried(self):
        c = self.client()
        c.messages.batches.retrieve.side_effect = _status(400)
        rows = [_row("Acme")]
        out = self.score(c, rows)
        self.assertEqual(out, rows)
        self.assertEqual(c.messages.batches.retrieve.call_count, 1)


class TestCollectedOnALaterRun(_Base):
    def _leave_batch_behind(self, rows):
        c = self.client()
        c.messages.batches.create.return_value = _running("batch_old")
        c.messages.batches.retrieve.side_effect = _conn()
        self.score(c, rows)
        self.assertEqual([r["id"] for r in self.inflight()["ranker"]], ["batch_old"])

    def test_next_run_reuses_finished_results_and_submits_only_the_rest(self):
        self._leave_batch_behind([_row("A"), _row("B")])

        c = self.client()
        c.messages.batches.retrieve.side_effect = lambda bid: _ended(bid)

        def results(bid):
            if bid == "batch_old":     # old indices: 0 = A, 1 = B
                return iter([_ok("row-0", 77), _ok("row-1", 66)])
            return iter([_ok("row-1", 50)])  # new batch: only index 1 (C) submitted

        c.messages.batches.results.side_effect = results
        out = self.score(c, [_row("B"), _row("C"), _row("A")])  # different order, one new
        self.assertEqual({r["company"]: r["score"] for r in out}, {"A": 77, "B": 66, "C": 50})
        sent = c.messages.batches.create.call_args.kwargs["requests"]
        self.assertEqual([r["custom_id"] for r in sent], ["row-1"])
        self.assertEqual(self.inflight(), {})

    def test_everything_reused_means_no_new_batch(self):
        self._leave_batch_behind([_row("A")])
        c = self.client()
        c.messages.batches.retrieve.side_effect = lambda bid: _ended(bid)
        c.messages.batches.results.side_effect = lambda bid: iter([_ok("row-0", 88)])
        out = self.score(c, [_row("A")])
        self.assertEqual(out[0]["score"], 88)
        c.messages.batches.create.assert_not_called()

    def test_a_different_request_never_gets_an_old_result(self):
        """Index 0 last night was another job: position alone must not match."""
        self._leave_batch_behind([_row("Old")])
        c = self.client()
        c.messages.batches.retrieve.side_effect = lambda bid: _ended(bid)
        c.messages.batches.results.side_effect = (
            lambda bid: iter([_ok("row-0", 99)]) if bid == "batch_old" else iter([_ok("row-0", 40)]))
        out = self.score(c, [_row("New")])
        self.assertEqual(out[0]["score"], 40)

    def test_earlier_batch_still_processing_is_kept_for_later(self):
        self._leave_batch_behind([_row("A")])
        c = self.client()
        c.messages.batches.retrieve.side_effect = (
            lambda bid: _running(bid) if bid == "batch_old" else _ended(bid))
        c.messages.batches.results.return_value = [_ok("row-0", 61)]
        out = self.score(c, [_row("A")])
        self.assertEqual(out[0]["score"], 61)
        self.assertEqual([r["id"] for r in self.inflight()["ranker"]], ["batch_old"])

    def test_records_are_per_tag(self):
        self._leave_batch_behind([_row("A")])
        c = self.client()
        c.messages.batches.results.return_value = []
        with patch("anthropic.Anthropic", return_value=c):
            ranker.run_batch([{"model": "m", "max_tokens": 1,
                               "messages": [{"role": "user", "content": "x"}]}],
                             lambda t: t, tag="drop_review")
        c.messages.batches.results.assert_called_once_with("batch_new")


class TestTestsNeverTouchTheRealFile(unittest.TestCase):
    def test_real_path_is_inert_under_a_test_runner(self):
        self.assertEqual(ranker.INFLIGHT_PATH, ranker._REAL_INFLIGHT_PATH)
        with patch.object(Path, "write_text", side_effect=AssertionError("wrote")):
            ranker._inflight_add("ranker", {"id": "b", "tag": "ranker"})
        self.assertEqual(ranker._inflight_read(), {})


class TestTailorBatchRetries(unittest.TestCase):
    def test_variant_batch_survives_a_transient_poll_error(self):
        from jobbot import tailor

        c = MagicMock()
        c.messages.batches.create.return_value = _running("vb")
        c.messages.batches.retrieve.side_effect = [_timeout(), _ended("vb")]
        block = SimpleNamespace(type="text", text=json.dumps({"variant": "swe", "reason": "r"}))
        msg = SimpleNamespace(content=[block], usage=None)
        c.messages.batches.results.return_value = [
            SimpleNamespace(custom_id="row-0", result=SimpleNamespace(type="succeeded", message=msg))]
        with patch("anthropic.Anthropic", return_value=c), \
             patch.object(ranker.time, "sleep", lambda s: None), \
             patch.object(tailor.time, "sleep", lambda s: None), \
             patch.object(tailor, "_build_variant_requests", return_value=[]):
            out = tailor._run_variant_batch([_row("Acme")], {"swe": "..."})
        self.assertEqual(out, {0: ("swe", "r")})


if __name__ == "__main__":
    unittest.main()
