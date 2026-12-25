"""Tests for jobbot.ranker (LLM resume-fit scoring via Message Batches).

Fully offline: the anthropic client is mocked entirely (no network, no real
API key needed). Covers: missing-API-key graceful degradation, batch results
mapped correctly by custom_id (including out-of-order results), malformed /
missing results not crashing the pipeline, and score-descending sort order.
"""

from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from jobbot import personal_config, ranker


def _row(company: str, title: str = "Software Engineer New Grad", **extra) -> dict:
    row = {
        "job_id": f"job-{company}",
        "source": "greenhouse",
        "title": title,
        "company": company,
        "apply_url": f"https://example.com/{company}",
        "location": "San Francisco, CA",
        "arrangement": "onsite",
        "role_domain": "SWE",
        "job_type": "newgrad",
        "company_size": "mid",
        "company_domain": "tech",
        "date_posted": "2026-01-01T00:00:00+00:00",
    }
    row.update(extra)
    return row


def _succeeded_result(custom_id: str, score: int, reason: str, cache_read: int = 100):
    text_block = SimpleNamespace(type="text", text=json.dumps({"score": score, "reason": reason}))
    usage = SimpleNamespace(cache_read_input_tokens=cache_read, cache_creation_input_tokens=0)
    message = SimpleNamespace(content=[text_block], usage=usage)
    result = SimpleNamespace(type="succeeded", message=message)
    return SimpleNamespace(custom_id=custom_id, result=result)


def _errored_result(custom_id: str):
    return SimpleNamespace(custom_id=custom_id, result=SimpleNamespace(type="errored"))


def _malformed_result(custom_id: str):
    """Succeeded, but the content has no text block at all."""
    message = SimpleNamespace(content=[], usage=None)
    result = SimpleNamespace(type="succeeded", message=message)
    return SimpleNamespace(custom_id=custom_id, result=result)


def _bad_json_result(custom_id: str):
    text_block = SimpleNamespace(type="text", text="not valid json{{{")
    message = SimpleNamespace(content=[text_block], usage=None)
    result = SimpleNamespace(type="succeeded", message=message)
    return SimpleNamespace(custom_id=custom_id, result=result)


def _mock_client(results_list):
    """Build a MagicMock standing in for anthropic.Anthropic()."""
    client = MagicMock()
    client.messages.batches.create.return_value = SimpleNamespace(
        id="batch_123", processing_status="in_progress"
    )
    client.messages.batches.retrieve.return_value = SimpleNamespace(
        id="batch_123", processing_status="ended"
    )
    client.messages.batches.results.return_value = results_list
    return client


class TestScoreJobsDegradation(unittest.TestCase):
    def setUp(self):
        self._orig_enabled = personal_config.PERSONAL_RANKING_ENABLED
        self._orig_key = os.environ.pop("ANTHROPIC_API_KEY", None)

    def tearDown(self):
        personal_config.PERSONAL_RANKING_ENABLED = self._orig_enabled
        if self._orig_key is not None:
            os.environ["ANTHROPIC_API_KEY"] = self._orig_key
        else:
            os.environ.pop("ANTHROPIC_API_KEY", None)

    def test_empty_rows_returns_empty(self):
        self.assertEqual(ranker.score_jobs([]), [])

    def test_missing_api_key_degrades_gracefully(self):
        rows = [_row("Acme"), _row("Beta")]
        result = ranker.score_jobs(rows)
        self.assertEqual(result, rows)
        for r in result:
            self.assertNotIn("score", r)

    def test_ranking_disabled_flag_skips_scoring(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_RANKING_ENABLED = False
        rows = [_row("Acme")]
        result = ranker.score_jobs(rows)
        self.assertEqual(result, rows)
        self.assertNotIn("score", result[0])

    @patch("jobbot.ranker.load_resume", return_value="")
    def test_empty_resume_degrades_gracefully(self, _mock_resume):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_RANKING_ENABLED = True
        rows = [_row("Acme")]
        result = ranker.score_jobs(rows)
        self.assertEqual(result, rows)
        self.assertNotIn("score", result[0])

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_client_construction_failure_degrades_gracefully(self, _mock_resume):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_RANKING_ENABLED = True
        rows = [_row("Acme")]
        with patch("anthropic.Anthropic", side_effect=RuntimeError("no client")):
            result = ranker.score_jobs(rows)
        self.assertEqual(result, rows)
        self.assertNotIn("score", result[0])


class TestBatchResultMapping(unittest.TestCase):
    def setUp(self):
        self._orig_enabled = personal_config.PERSONAL_RANKING_ENABLED
        personal_config.PERSONAL_RANKING_ENABLED = True
        self._orig_key = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"

    def tearDown(self):
        personal_config.PERSONAL_RANKING_ENABLED = self._orig_enabled
        if self._orig_key is not None:
            os.environ["ANTHROPIC_API_KEY"] = self._orig_key
        else:
            os.environ.pop("ANTHROPIC_API_KEY", None)

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_results_mapped_by_custom_id_out_of_order(self, _mock_resume):
        rows = [_row("Alpha"), _row("Beta"), _row("Gamma")]
        # Results returned in a scrambled order relative to row index.
        results_list = [
            _succeeded_result("row-2", score=10, reason="gamma reason"),
            _succeeded_result("row-0", score=90, reason="alpha reason"),
            _succeeded_result("row-1", score=50, reason="beta reason"),
        ]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            scored = ranker.score_jobs(rows)

        by_company = {r["company"]: r for r in scored}
        self.assertEqual(by_company["Alpha"]["score"], 90)
        self.assertEqual(by_company["Alpha"]["score_reason"], "alpha reason")
        self.assertEqual(by_company["Beta"]["score"], 50)
        self.assertEqual(by_company["Gamma"]["score"], 10)

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_sorted_by_score_descending(self, _mock_resume):
        rows = [_row("Low"), _row("High"), _row("Mid")]
        results_list = [
            _succeeded_result("row-0", score=20, reason="low"),
            _succeeded_result("row-1", score=95, reason="high"),
            _succeeded_result("row-2", score=60, reason="mid"),
        ]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            scored = ranker.score_jobs(rows)

        self.assertEqual([r["company"] for r in scored], ["High", "Mid", "Low"])
        self.assertEqual([r["score"] for r in scored], [95, 60, 20])

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_does_not_mutate_input_rows(self, _mock_resume):
        rows = [_row("Acme")]
        results_list = [_succeeded_result("row-0", score=77, reason="ok")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            ranker.score_jobs(rows)
        self.assertNotIn("score", rows[0])


class TestMalformedResults(unittest.TestCase):
    def setUp(self):
        self._orig_enabled = personal_config.PERSONAL_RANKING_ENABLED
        personal_config.PERSONAL_RANKING_ENABLED = True
        self._orig_key = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"

    def tearDown(self):
        personal_config.PERSONAL_RANKING_ENABLED = self._orig_enabled
        if self._orig_key is not None:
            os.environ["ANTHROPIC_API_KEY"] = self._orig_key
        else:
            os.environ.pop("ANTHROPIC_API_KEY", None)

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_missing_result_for_a_row_does_not_crash(self, _mock_resume):
        rows = [_row("Present"), _row("Missing")]
        # Only one of the two rows gets a result back.
        results_list = [_succeeded_result("row-0", score=88, reason="present")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            scored = ranker.score_jobs(rows)

        self.assertEqual(len(scored), 2)
        by_company = {r["company"]: r for r in scored}
        self.assertEqual(by_company["Present"]["score"], 88)
        self.assertEqual(by_company["Missing"]["score"], 0)
        self.assertIn("unavailable", by_company["Missing"]["score_reason"])

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_errored_result_falls_back_to_zero_score(self, _mock_resume):
        rows = [_row("Errored")]
        results_list = [_errored_result("row-0")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            scored = ranker.score_jobs(rows)

        self.assertEqual(len(scored), 1)
        self.assertEqual(scored[0]["score"], 0)

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_result_with_no_text_block_does_not_crash(self, _mock_resume):
        rows = [_row("NoText")]
        results_list = [_malformed_result("row-0")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            scored = ranker.score_jobs(rows)

        self.assertEqual(len(scored), 1)
        self.assertEqual(scored[0]["score"], 0)

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_bad_json_in_text_block_does_not_crash(self, _mock_resume):
        rows = [_row("BadJson")]
        results_list = [_bad_json_result("row-0")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            scored = ranker.score_jobs(rows)

        self.assertEqual(len(scored), 1)
        self.assertEqual(scored[0]["score"], 0)

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_unrecognized_custom_id_is_ignored_not_crashing(self, _mock_resume):
        rows = [_row("Solo")]
        results_list = [
            _succeeded_result("row-0", score=42, reason="solo"),
            _succeeded_result("row-99", score=100, reason="orphaned, no matching row"),
        ]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            scored = ranker.score_jobs(rows)

        self.assertEqual(len(scored), 1)
        self.assertEqual(scored[0]["score"], 42)

    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_batch_poll_timeout_degrades_gracefully(self, _mock_resume):
        rows = [_row("Stuck")]
        fake_client = _mock_client([])
        fake_client.messages.batches.retrieve.return_value = SimpleNamespace(
            id="batch_123", processing_status="in_progress"
        )
        with patch("anthropic.Anthropic", return_value=fake_client), patch(
            "jobbot.ranker._MAX_POLL_SEC", 0
        ), patch("jobbot.ranker._CANCEL_WAIT_SEC", 0), patch("jobbot.ranker._POLL_INTERVAL_SEC", 0):
            result = ranker.score_jobs(rows)

        # A batch that will not end even after cancel: never raises to the
        # caller; falls back to unranked passthrough.
        fake_client.messages.batches.cancel.assert_called_once()
        self.assertEqual(result, rows)
        self.assertNotIn("score", result[0])


class TestLoadResume(unittest.TestCase):
    def test_load_resume_missing_file_returns_empty_string(self):
        with patch.dict(os.environ, {"PERSONAL_RESUME_PATH": "/nonexistent/path/resume.md"}):
            self.assertEqual(ranker.load_resume(), "")

    def test_load_resume_reads_configured_path(self):
        import tempfile

        with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
            f.write("# Test Resume\nSome content.")
            path = f.name
        try:
            with patch.dict(os.environ, {"PERSONAL_RESUME_PATH": path}):
                content = ranker.load_resume()
            self.assertIn("Test Resume", content)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()


class TestBatchOverrun(unittest.TestCase):
    """2026-09-22: an overrunning batch must not leave the whole run unranked."""

    def setUp(self):
        self._orig_enabled = personal_config.PERSONAL_RANKING_ENABLED
        personal_config.PERSONAL_RANKING_ENABLED = True
        self._orig_key = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"

    def tearDown(self):
        personal_config.PERSONAL_RANKING_ENABLED = self._orig_enabled
        if self._orig_key is not None:
            os.environ["ANTHROPIC_API_KEY"] = self._orig_key
        else:
            os.environ.pop("ANTHROPIC_API_KEY", None)

    @patch("jobbot.ranker.time.sleep")
    @patch("jobbot.ranker.load_resume", return_value="fake resume text")
    def test_overrun_cancels_and_scores_the_rest_directly(self, _resume, _sleep):
        client = _mock_client([_succeeded_result("row-0", 70, "batch")])
        statuses = iter(["in_progress", "canceling", "ended"])
        client.messages.batches.retrieve.side_effect = (
            lambda _id: MagicMock(id="b1", processing_status=next(statuses)))
        direct = MagicMock()
        direct.content = [MagicMock(type="text", text='{"score": 55, "reason": "direct"}')]
        client.messages.create.return_value = direct

        # Deadline already past on the first poll. (Patching time.monotonic
        # instead would freeze the thread pool's own waits.)
        with patch("anthropic.Anthropic", return_value=client), \
             patch.object(ranker, "_MAX_POLL_SEC", -1):
            result = ranker.score_jobs([_row("A"), _row("B")])

        client.messages.batches.cancel.assert_called_once()
        by_company = {r["company"]: (r["score"], r["score_reason"]) for r in result}
        self.assertEqual(by_company["A"], (70, "batch"))
        self.assertEqual(by_company["B"], (55, "direct"))
