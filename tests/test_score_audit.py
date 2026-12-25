"""data/ranked_all.jsonl: every ranked row, kept or dropped (2026-09-27)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jobbot import run_personal


class TestScoreAudit(unittest.TestCase):
    def test_writes_kept_and_dropped_with_reason(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "ranked_all.jsonl"
            with patch.object(run_personal, "SCORE_AUDIT", out):
                run_personal._write_score_audit([
                    {"job_id": "a", "company": "A", "title": "SWE", "score": 49,
                     "score_reason": "near miss", "description": "x"},
                    {"job_id": "b", "company": "B", "title": "SWE", "score": 80,
                     "score_reason": "fit", "description": ""},
                    {"job_id": "c", "company": "C", "title": "SWE"},  # ranking unavailable
                ])
            rows = {r["job_id"]: r for r in map(json.loads, out.read_text().splitlines())}
        self.assertFalse(rows["a"]["kept"])
        self.assertEqual(rows["a"]["reason"], "near miss")
        self.assertTrue(rows["a"]["had_description"])
        self.assertTrue(rows["b"]["kept"])
        self.assertFalse(rows["b"]["had_description"])
        self.assertTrue(rows["c"]["kept"])

    def test_never_raises(self):
        with patch.object(run_personal, "SCORE_AUDIT", Path("/nonexistent-dir/x/ranked_all.jsonl")):
            run_personal._write_score_audit([{"job_id": "a"}])
