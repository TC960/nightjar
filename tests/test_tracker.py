"""jobbot.tracker: the local applications.xlsx view of sent.jsonl.

Status and Notes are the user's columns: a rebuild must keep what was typed
into them. Every path is redirected into a temp dir.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook

from jobbot import responses, tracker


class TrackerBuild(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name)
        self.ledger = d / "sent.jsonl"
        self.xlsx = d / "applications.xlsx"
        for p in (patch.object(tracker, "_LEDGER", self.ledger),
                  patch.object(tracker, "_XLSX", self.xlsx),
                  patch.object(responses, "PATH", d / "responses.jsonl"),
                  patch.object(responses, "SENT", self.ledger)):
            p.start()
            self.addCleanup(p.stop)
        rows = [
            {"job_id": "gh-1", "company": "Acme", "title": "Software Engineer, New Grad",
             "apply_url": "https://job-boards.greenhouse.io/acme/jobs/1", "score": 88,
             "submitted_at": "2026-10-01T09:30:00"},
            {"job_id": "as-2", "company": "Initech", "title": "ML Engineer",
             "apply_url": "https://jobs.ashbyhq.com/initech/2", "score": 75,
             "submitted_at": "2026-10-02T10:00:00"},
        ]
        self.ledger.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def sheet_rows(self):
        ws = load_workbook(self.xlsx)["Applications"]
        header = [c.value for c in ws[1]]
        return [dict(zip(header, r)) for r in ws.iter_rows(min_row=2, values_only=True)]

    def test_one_row_per_ledger_entry(self):
        self.assertEqual(tracker.build(), self.xlsx)
        rows = self.sheet_rows()
        self.assertEqual([r["Company"] for r in rows], ["Acme", "Initech"])
        self.assertEqual([r["Portal"] for r in rows], ["Greenhouse", "Ashby"])
        self.assertEqual(rows[0]["Applied"], "2026-10-01 09:30")
        self.assertTrue(all(r["Status"] == "Applied" for r in rows))

    def test_status_and_notes_survive_a_rebuild(self):
        tracker.build()
        wb = load_workbook(self.xlsx)
        ws = wb["Applications"]
        header = [c.value for c in ws[1]]
        ws.cell(row=2, column=header.index("Status") + 1, value="Interview")
        ws.cell(row=2, column=header.index("Notes") + 1, value="call Tuesday")
        wb.save(self.xlsx)
        tracker.build()
        acme = self.sheet_rows()[0]
        self.assertEqual((acme["Status"], acme["Notes"]), ("Interview", "call Tuesday"))
        self.assertEqual(self.sheet_rows()[1]["Status"], "Applied")

    def test_employer_replies_fill_the_response_column(self):
        responses.record([{"message_id": "m1", "company": "Initech", "status": "rejected",
                           "date": "2026-10-09"}], "test")
        tracker.build()
        initech = self.sheet_rows()[1]
        self.assertEqual((initech["Response"], initech["Heard on"]), ("Rejected", "2026-10-09"))
        self.assertIsNone(self.sheet_rows()[0]["Response"])

    def test_no_google_sheet_left(self):
        src = Path(tracker.__file__).read_text(encoding="utf-8")
        self.assertNotIn("applications_sheet", src)


if __name__ == "__main__":
    unittest.main()
