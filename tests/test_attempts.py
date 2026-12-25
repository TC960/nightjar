import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from jobbot import attempts


class AttemptsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig = attempts._ATTEMPTS
        self._orig_sent = attempts._SENT
        attempts._ATTEMPTS = Path(self._tmp.name) / "attempts.jsonl"
        attempts._SENT = Path(self._tmp.name) / "sent.jsonl"

    def tearDown(self):
        attempts._ATTEMPTS = self._orig
        attempts._SENT = self._orig_sent
        self._tmp.cleanup()

    def test_missing_file_reads_empty(self):
        self.assertEqual(attempts.attempts(), [])
        self.assertEqual(attempts.blocked_keys(), set())

    def test_rejects_unknown_outcome(self):
        self.assertFalse(attempts.record_attempt("j1", "Acme", "SWE", "maybe"))
        self.assertEqual(attempts.attempts(), [])

    def test_records_and_reads_back(self):
        self.assertTrue(
            attempts.record_attempt("j1", "Acme", "SWE Intern", "parked", "captcha")
        )
        rows = attempts.attempts()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["outcome"], "parked")
        self.assertEqual(rows[0]["reason"], "captcha")

    def test_uncertain_blocks_forever(self):
        long_ago = datetime.now() - timedelta(days=3650)
        attempts.record_attempt("j1", "Acme", "SWE", "uncertain", when=long_ago)
        self.assertTrue(attempts.is_blocked({"job_id": "j1"}))

    def test_parked_blocks_then_expires(self):
        recent = datetime.now() - timedelta(days=1)
        attempts.record_attempt("j1", "Acme", "SWE", "parked", when=recent)
        self.assertTrue(attempts.is_blocked({"job_id": "j1"}))

        old = datetime.now() - timedelta(days=attempts.PARK_COOLDOWN_DAYS + 1)
        attempts.record_attempt("j2", "Globex", "SWE", "parked", when=old)
        self.assertFalse(attempts.is_blocked({"job_id": "j2"}))

    def test_ineligible_blocks_forever(self):
        # A citizenship or clearance requirement never expires.
        long_ago = datetime.now() - timedelta(days=3650)
        attempts.record_attempt(
            "j1", "Initech", "ML Intern", "ineligible", "US citizenship required",
            when=long_ago,
        )
        self.assertTrue(attempts.is_blocked({"job_id": "j1"}))

    def test_ineligible_is_not_listed_as_needing_human(self):
        attempts.record_attempt("j1", "Initech", "ML Intern", "ineligible")
        self.assertEqual(attempts.needs_human(), [])

    def test_submitted_blocks(self):
        # The on-disk queue is written BEFORE the night's submissions, so a
        # submitted job stays in it. Without this, an apply pass that ran
        # without a fresh discovery would re-apply to it.
        attempts.record_attempt("j1", "Acme", "SWE", "submitted")
        self.assertTrue(attempts.is_blocked({"job_id": "j1"}))

    def test_blocks_on_company_and_title_when_job_id_differs(self):
        # The same posting arrives with different ids across boards.
        attempts.record_attempt("board-a-1", "Acme", "SWE Intern", "uncertain")
        self.assertTrue(
            attempts.is_blocked(
                {"job_id": "board-b-9", "company": "acme", "title": "swe intern"}
            )
        )

    def test_unparseable_timestamp_blocks_rather_than_retries(self):
        attempts._ATTEMPTS.parent.mkdir(parents=True, exist_ok=True)
        attempts._ATTEMPTS.write_text(
            json.dumps({"job_id": "j1", "outcome": "parked", "attempted_at": "junk"})
            + "\n",
            encoding="utf-8",
        )
        self.assertTrue(attempts.is_blocked({"job_id": "j1"}))

    def test_corrupt_lines_are_skipped(self):
        attempts._ATTEMPTS.parent.mkdir(parents=True, exist_ok=True)
        attempts._ATTEMPTS.write_text(
            "not json\n"
            + json.dumps({"job_id": "j1", "outcome": "uncertain"})
            + "\n\n",
            encoding="utf-8",
        )
        self.assertTrue(attempts.is_blocked({"job_id": "j1"}))

    def test_needs_human_lists_only_uncertain(self):
        attempts.record_attempt("j1", "Acme", "SWE", "uncertain")
        attempts.record_attempt("j2", "Globex", "SWE", "parked")
        attempts.record_attempt("j3", "Hooli", "SWE", "submitted")
        rows = attempts.needs_human()
        self.assertEqual([r["job_id"] for r in rows], ["j1"])

    # The brief once listed about a hundred uncertain rows; most of those jobs had since
    # been verified into sent.jsonl, so only 7 needed a person.
    def test_needs_human_drops_a_later_verified_submission(self):
        attempts.record_attempt("j1", "Umbrella", "SWE", "uncertain")
        attempts.record_attempt("j1", "Umbrella", "SWE", "submitted", "verified by email")
        self.assertEqual(attempts.needs_human(), [])

    def test_needs_human_drops_a_job_already_in_sent(self):
        attempts.record_attempt("j1", "Vandelay", "Fullstack Engineer", "uncertain")
        attempts._SENT.write_text(json.dumps({"job_id": "j1", "company": "Vandelay"}) + "\n", encoding="utf-8")
        self.assertEqual(attempts.needs_human(), [])

    def test_needs_human_matches_sent_on_portal_id(self):
        url = "https://jobs.ashbyhq.com/acme/00000000-0000-4000-8000-000000000002"
        attempts.record_attempt("speedyapply::abc", "Acme", "SWE", "uncertain", apply_url=url)
        attempts._SENT.write_text(
            json.dumps({"job_id": "as-00000000-0000-4000-8000-000000000002", "apply_url": url}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(attempts.needs_human(), [])

    def test_needs_human_ignores_same_title_on_another_posting(self):
        # Two Stark "Software Engineer" postings: verifying one says nothing
        # about the other, so a company+title match must not resolve it.
        attempts.record_attempt("as-aaa", "Stark", "Software Engineer", "uncertain")
        attempts.record_attempt("as-bbb", "Stark", "Software Engineer", "submitted")
        self.assertEqual([r["job_id"] for r in attempts.needs_human()], ["as-aaa"])

    def test_needs_human_lists_a_job_once(self):
        attempts.record_attempt("j1", "Wayne Co", "Frontend Engineer", "uncertain")
        attempts.record_attempt("j1", "Wayne Co", "Frontend Engineer", "uncertain")
        self.assertEqual(len(attempts.needs_human()), 1)

    def test_uncertain_still_blocks_after_it_is_resolved_in_the_brief(self):
        attempts.record_attempt("j1", "Vandelay", "SWE", "uncertain")
        attempts.record_attempt("j1", "Vandelay", "SWE", "submitted")
        self.assertTrue(attempts.is_blocked({"job_id": "j1"}))


if __name__ == "__main__":
    unittest.main()


class TestBlockedAcrossSources(unittest.TestCase):
    """A posting parked as as-<uuid> "Engineer, Fleet Platform" came back from
    another source as "Engineer - Fleet Platform" and was submitted."""

    def test_same_ashby_posting_new_id_and_punctuation(self):
        from jobbot import attempts
        parked = {"job_id": "as-00000000-0000-4000-8000-000000000001", "company": "Cyberdyne Robotics",
                  "title": "Internship 2027 Software Engineer, Fleet Platform"}
        again = {"job_id": "speedyapply::0123456789abcdef", "company": "Cyberdyne Robotics",
                 "title": "Internship 2027 Software Engineer - Fleet Platform",
                 "apply_url": "https://jobs.ashbyhq.com/cyberdyne-robotics/00000000-0000-4000-8000-000000000001/application"}
        self.assertTrue(attempts.keys_for(parked) & attempts.keys_for(again))

    def test_greenhouse_id_from_job_id(self):
        from jobbot import attempts
        a = {"job_id": "gh-4000000001", "company": "Massive Dynamic", "title": "SWE"}
        b = {"job_id": "simplify::x", "company": "Massive Dynamic Inc", "title": "Software Engineer",
             "apply_url": "https://massivedynamic.example/jobs?gh_jid=4000000001"}
        self.assertIn("pk::gh:4000000001", attempts.keys_for(a))

    def test_unrelated_jobs_do_not_collide(self):
        from jobbot import attempts
        a = {"job_id": "as-11111111-1111-1111-1111-111111111111", "company": "A", "title": "Intern"}
        b = {"job_id": "as-22222222-2222-2222-2222-222222222222", "company": "B", "title": "Intern"}
        self.assertFalse(attempts.keys_for(a) & attempts.keys_for(b))


class TestUnpark(unittest.TestCase):
    """An answer the candidate supplies later should let a parked job be retried."""

    def setUp(self):
        import tempfile
        from unittest.mock import patch
        self._tmp = tempfile.TemporaryDirectory()
        self._p = patch.object(attempts, "_ATTEMPTS", Path(self._tmp.name) / "attempts.jsonl")
        self._p.start()

    def tearDown(self):
        self._p.stop()
        self._tmp.cleanup()

    def _row(self, jid):
        return {"job_id": jid, "company": "Acme", "title": "SWE",
                "apply_url": f"https://job-boards.greenhouse.io/acme/jobs/{jid[3:]}"}

    def test_unpark_lifts_a_park(self):
        r = self._row("gh-111")
        attempts.record_attempt(r["job_id"], "Acme", "SWE", "parked", "salary", apply_url=r["apply_url"])
        self.assertTrue(attempts.is_blocked(r))
        attempts.unpark(r["job_id"], "Acme", "SWE", "salary answered", apply_url=r["apply_url"])
        self.assertFalse(attempts.is_blocked(r))

    def test_unpark_never_unblocks_submitted_or_ineligible(self):
        for outcome in ("submitted", "ineligible", "uncertain"):
            r = self._row(f"gh-2{len(outcome)}")
            attempts.record_attempt(r["job_id"], "Acme", "SWE", outcome, "x", apply_url=r["apply_url"])
            attempts.unpark(r["job_id"], "Acme", "SWE", "try", apply_url=r["apply_url"])
            self.assertTrue(attempts.is_blocked(r), outcome)

    def test_a_later_park_blocks_again(self):
        r = self._row("gh-333")
        attempts.record_attempt(r["job_id"], "Acme", "SWE", "parked", "a", apply_url=r["apply_url"])
        attempts.unpark(r["job_id"], "Acme", "SWE", "answered", apply_url=r["apply_url"])
        attempts.record_attempt(r["job_id"], "Acme", "SWE", "parked", "new blocker", apply_url=r["apply_url"])
        self.assertTrue(attempts.is_blocked(r))
