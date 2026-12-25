import unittest
from datetime import datetime
from unittest import mock

from jobbot import personal_config
from jobbot.orchestrator.contracts import RunContext
from jobbot.orchestrator.phases import notify as phase


def _rows(n):
    return [{"job_id": f"j{i}", "company": f"Co{i}", "title": "Software Engineer",
             # Today: the per-row path only announces rows submitted today, so a
             # fixed date made the threshold-0 test fail from the next day on.
             "submitted_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")} for i in range(n)]


def _run(pending, threshold):
    import asyncio
    with mock.patch.object(phase.notify, "pending_confirmations", return_value=pending), \
         mock.patch.object(phase.telegram, "configured", return_value=True), \
         mock.patch.object(personal_config, "TELEGRAM_DIGEST_AT", threshold), \
         mock.patch.object(phase.telegram, "send_text", return_value=True) as send_text, \
         mock.patch.object(phase.telegram, "announce_application", return_value=True) as per_row, \
         mock.patch.object(phase.notify, "mark_notified", side_effect=lambda ids: len(ids)):
        res = asyncio.run(phase.run(RunContext("r1", mode="clean")))
    return res, send_text, per_row


class TestDigestHolds(unittest.TestCase):
    def test_below_threshold_sends_nothing(self):
        res, send_text, per_row = _run(_rows(10), 60)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.counts["sent"], 0)
        send_text.assert_not_called()
        per_row.assert_not_called()

    def test_holding_marks_nothing_so_rows_survive(self):
        res, _, _ = _run(_rows(10), 60)
        self.assertEqual(res.counts["marked"], 0)
        self.assertEqual(res.counts["pending"], 10)

    def test_holding_says_what_it_is_waiting_for(self):
        res, _, _ = _run(_rows(10), 60)
        self.assertIn("60", " ".join(res.notes))


class TestDigestFires(unittest.TestCase):
    def test_at_threshold_sends_exactly_one_message(self):
        res, send_text, per_row = _run(_rows(60), 60)
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.counts["messages"], 1)
        self.assertEqual(send_text.call_count, 1)
        per_row.assert_not_called()

    def test_over_threshold_also_fires(self):
        res, send_text, _ = _run(_rows(73), 60)
        self.assertEqual(send_text.call_count, 1)

    def test_marks_every_covered_row(self):
        res, _, _ = _run(_rows(60), 60)
        self.assertEqual(res.counts["marked"], 60)

    def test_digest_names_the_companies(self):
        _, send_text, _ = _run(_rows(60), 60)
        text = send_text.call_args[0][0]
        self.assertIn("60 applications", text)
        self.assertIn("Co0", text)

    def test_failed_digest_marks_nothing(self):
        import asyncio
        with mock.patch.object(phase.notify, "pending_confirmations", return_value=_rows(60)), \
             mock.patch.object(phase.telegram, "configured", return_value=True), \
             mock.patch.object(personal_config, "TELEGRAM_DIGEST_AT", 60), \
             mock.patch.object(phase.telegram, "send_text", return_value=False), \
             mock.patch.object(phase.notify, "mark_notified") as mark:
            res = asyncio.run(phase.run(RunContext("r1", mode="clean")))
        self.assertEqual(res.status, "degraded")
        self.assertEqual(res.counts["marked"], 0)
        mark.assert_not_called()


class TestDigestOffKeepsOldBehaviour(unittest.TestCase):
    def test_threshold_zero_sends_per_row(self):
        res, send_text, per_row = _run(_rows(3), 0)
        self.assertEqual(per_row.call_count, 3)
        self.assertEqual(res.counts["messages"], 3)


if __name__ == "__main__":
    unittest.main()
