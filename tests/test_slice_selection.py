"""build_slices: dates first, stale postings skipped, a cap per company (2026-11-17)."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from jobbot.orchestrator import contracts
from jobbot.orchestrator.contracts import RunContext
from jobbot.orchestrator.phases import apply

GH = "https://job-boards.greenhouse.io/{}/jobs/{}"


def _ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


def _row(jid, company, days=None, score=80, board=None):
    r = {"job_id": jid, "company": company, "title": f"Software Engineer {jid}",
         "apply_url": GH.format(board or company.lower().replace(" ", ""), jid),
         "score": score, "job_type": "newgrad"}
    if days is not None:
        r["date_posted"] = _ago(days)
    return r


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.sent = d / "sent.jsonl"
        for p in [
            patch.object(contracts, "RUNS", d / "runs"),
            patch.object(contracts, "SENT", self.sent),
            patch("jobbot.attempts.blocked_keys", return_value=set()),
            patch("jobbot.run_personal._drop_already_applied", side_effect=lambda rows: rows),
            patch("jobbot.do_not_apply.PATH", d / "do_not_apply.jsonl"),
            patch("jobbot.responses.PATH", d / "responses.jsonl"),
            patch("jobbot.responses.SENT", d / "sent.jsonl"),
            patch("jobbot.personal_config.APPLY_PROFILES", ("full_time",)),
            patch("jobbot.personal_config.MAX_POSTING_AGE_DAYS", 14),
            patch("jobbot.personal_config.MAX_APPS_PER_COMPANY", 2),
            patch("jobbot.personal_config.COMPANY_CAP_DAYS", 30),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def write_sent(self, *rows):
        self.sent.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def ids(self, rows, run="r1"):
        slices = apply.build_slices(RunContext(run, queue_rows=rows))
        return [r["job_id"] for r in slices.get("greenhouse", [])]


class TestFreshness(_Base):
    def test_stale_rows_dropped_and_listed(self):
        rows = [_row("new", "A", days=2), _row("edge", "B", days=13.5), _row("old", "C", days=20)]
        self.assertEqual(self.ids(rows), ["new", "edge"])
        listed = [json.loads(l) for l in
                  apply.stale_dropped_path("r1").read_text().splitlines()]
        self.assertEqual([r["job_id"] for r in listed], ["old"])
        self.assertIn("posted more than 14 days ago", apply._stale_notes("r1")[0])

    def test_no_stale_rows_no_file_no_note(self):
        self.ids([_row("new", "A", days=1)])
        self.assertFalse(apply.stale_dropped_path("r1").exists())
        self.assertEqual(apply._stale_notes("r1"), [])

    def test_unknown_date_kept_but_after_every_dated_row(self):
        rows = [_row("nodate", "A", days=None, score=99), _row("week", "B", days=10, score=50)]
        self.assertEqual(self.ids(rows), ["week", "nodate"])

    def test_bucket_first_then_priority(self):
        rows = [
            _row("b2_high", "A", days=10, score=95),
            _row("b0_low", "B", days=1, score=55),
            _row("b1_mid", "C", days=5, score=70),
            _row("b0_high", "D", days=2, score=90),
        ]
        self.assertEqual(self.ids(rows), ["b0_high", "b0_low", "b1_mid", "b2_high"])


class TestCompanyCap(_Base):
    def test_cap_counts_rows_within_one_run(self):
        rows = [_row(f"n{i}", "Initech", days=1, score=90 - i) for i in range(4)]
        self.assertEqual(self.ids(rows), ["n0", "n1"])
        capped = [json.loads(l) for l in
                  apply.company_capped_path("r1").read_text().splitlines()]
        self.assertEqual([r["job_id"] for r in capped], ["n2", "n3"])
        self.assertIn("held back 2 job(s) at 1 company", apply._company_cap_notes("r1")[0])

    def test_cap_counts_recent_sent_and_ignores_older(self):
        now = datetime.now()
        self.write_sent(
            {"job_id": "s1", "company": "Globex", "apply_url": GH.format("globex", 1),
             "submitted_at": (now - timedelta(days=5)).isoformat(timespec="seconds")},
            {"job_id": "s2", "company": "Globex", "apply_url": GH.format("globex", 2),
             "submitted_at": (now - timedelta(days=40)).isoformat(timespec="seconds")},
        )
        rows = [_row(f"q{i}", "Globex", days=1, score=90 - i) for i in range(3)]
        # One in the window (5 days ago) leaves one slot; the 40-day-old one is ignored.
        self.assertEqual(self.ids(rows), ["q0"])

    def test_cap_full_from_ledger_places_nothing(self):
        now = datetime.now().isoformat(timespec="seconds")
        self.write_sent(*[{"job_id": f"s{i}", "company": "Umbrella", "submitted_at": now}
                          for i in range(2)])
        self.assertEqual(self.ids([_row("f1", "Umbrella", days=1)]), [])

    def test_name_variants_are_one_company(self):
        now = datetime.now().isoformat(timespec="seconds")
        self.write_sent({"job_id": "s1", "company": "Hooli USA", "submitted_at": now},
                        {"job_id": "s2", "company": "Pied Piper Platform Inc", "submitted_at": now})
        rows = [_row("d1", "Hooli", days=1, score=90), _row("d2", "Hooli", days=1, score=80),
                _row("h1", "Pied Piper", days=1, score=85), _row("h2", "Pied Piper", days=1, score=75)]
        self.assertEqual(self.ids(rows), ["d1", "h1"])

    def test_different_companies_sharing_a_word_stay_apart(self):
        rows = [_row("m1", "Initech Materials", days=1, score=90),
                _row("m2", "Initech Materials", days=1, score=89),
                _row("i1", "Initech Intuition", days=1, score=88),
                _row("i2", "Initech Intuition", days=1, score=87)]
        self.assertEqual(self.ids(rows), ["m1", "m2", "i1", "i2"])

    def test_same_board_slug_is_one_company(self):
        rows = [_row("a", "Vandelayholdings", days=1, score=90, board="vandelayholdings"),
                _row("b", "Vandelay", days=1, score=89, board="vandelayholdings"),
                _row("c", "Vandelay Industries", days=1, score=88, board="vandelayholdings")]
        self.assertEqual(self.ids(rows), ["a", "b"])

    def test_stale_rows_do_not_use_up_the_cap(self):
        rows = [_row("old1", "Soylent", days=30, score=99), _row("old2", "Soylent", days=31, score=98),
                _row("new1", "Soylent", days=1, score=60)]
        self.assertEqual(self.ids(rows), ["new1"])

    def test_unreadable_ledger_caps_only_within_the_run(self):
        self.sent.write_text("not json\n", encoding="utf-8")
        rows = [_row(f"x{i}", "Wonka", days=1, score=90 - i) for i in range(3)]
        self.assertEqual(self.ids(rows), ["x0", "x1"])

    def test_ordering_decides_who_gets_the_slot(self):
        # The fresher posting takes the slot even at a lower score.
        rows = [_row("old_good", "Stark", days=12, score=95),
                _row("new_ok", "Stark", days=1, score=60),
                _row("newer_ok", "Stark", days=2, score=61)]
        self.assertEqual(self.ids(rows), ["newer_ok", "new_ok"])


if __name__ == "__main__":
    unittest.main()
