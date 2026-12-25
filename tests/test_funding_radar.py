"""funding-radar integration: just-funded startups as a discovery source and
an apply-ordering bonus.

Fixtures only. No network (ats_client.fetch_boards is patched), and nothing
reads a real FUNDING_RADAR_DIR export or the real data/, profile/ or out/.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from jobbot import funding_source, personal_config
from jobbot.orchestrator.phases import apply

TODAY = date(2026, 11, 14)


def _filing(cik, name, file_date, *, excluded=False, board=None, conf="medium",
            sold=5_000_000, offering=10_000_000, hiring=None, website="", web_conf="",
            board_name=None, persons=None, form="D", region="SF Bay Area"):
    enr = {}
    if board:
        portal, slug = board
        enr["board"] = {"portal": portal, "slug": slug, "company_name": board_name, "n_jobs": 3}
        enr["board_confidence"] = conf
    if hiring:
        enr["hiring_signal"] = hiring
    if website:
        enr["website"] = website
        enr["website_confidence"] = web_conf
    return {
        "cik": cik, "name": name, "file_date": file_date, "form": form,
        "excluded": excluded, "exclude_reason": "pooled investment fund" if excluded else None,
        "region": "sf_bay", "region_label": region,
        "total_amount_sold": sold, "total_offering_amount": offering,
        "sec_filing_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/x-index.htm",
        "related_persons": persons or [], "enrichment": enr,
    }


ROWS = [
    _filing("1", "ANDROMEDA ROBOTICS, INC.", "2026-11-13", board=("ashby", "andromeda"),
            sold=30_020_303, hiring="eng_roles", website="https://andromeda.example", web_conf="low"),
    _filing("2", "Summer, PBC", "2026-11-02", board=("greenhouse", "summer"), conf="high",
            board_name="Summer", website="https://summer.example", web_conf="high"),
    _filing("3", "Lowconf Labs Inc.", "2026-11-10", board=("lever", "lowconf"), conf="low"),
    _filing("4", "Acme Growth Fund II, LP", "2026-11-12", excluded=True, board=("ashby", "acmefund")),
    _filing("5", "Oldround Inc.", "2026-09-01", board=("ashby", "oldround"), conf="high"),
    _filing("6", "Quietco Inc.", "2026-11-08"),
    _filing("7", "Eco, Inc.", "2026-11-13", board=("greenhouse", "ecoinc")),
]


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name)
        self.radar = self.tmp / "radar"
        (self.radar / "data").mkdir(parents=True)
        (self.radar / "out").mkdir()
        self.path = self.radar / "data" / "filings.jsonl"
        self.path.write_text("".join(json.dumps(r) + "\n" for r in ROWS) + "not json\n")
        (self.radar / "out" / "views.json").write_text(json.dumps({"job_targets": ["2"]}))
        p = patch("jobbot.h1b.lookup_exact", return_value=None)
        p.start()
        self.addCleanup(p.stop)


class TestLoad(_Tmp):
    def test_operating_only_and_recency(self):
        allc = funding_source.load_companies(self.path, today=TODAY)
        self.assertNotIn("4", {c.cik for c in allc})  # the fund
        self.assertIn("5", {c.cik for c in allc})      # no window: kept
        recent = funding_source.load_companies(self.path, days=30, today=TODAY)
        self.assertEqual([c.cik for c in recent], ["1", "7", "3", "6", "2"])  # newest first
        a = recent[0]
        self.assertEqual(a.display, "Andromeda Robotics")
        self.assertEqual(a.board, ("as", "andromeda"))
        self.assertEqual(a.amount, 30_020_303)
        self.assertEqual(funding_source.display_name("Summer, PBC"), "Summer")

    def test_amount_falls_back_to_offering(self):
        row = _filing("9", "X Corp", "2026-11-10", sold=0, offering=2_000_000)
        p = self.tmp / "f.jsonl"
        p.write_text(json.dumps(row) + "\n")
        self.assertEqual(funding_source.load_companies(p)[0].amount, 2_000_000)

    def test_missing_file_is_empty(self):
        self.assertEqual(funding_source.load_companies(self.tmp / "nope.jsonl"), [])
        self.assertEqual(funding_source.fetch_jobs(self.tmp / "nope.jsonl", today=TODAY), [])

    def test_env_dir(self):
        with patch.dict("os.environ", {"FUNDING_RADAR_DIR": str(self.radar)}):
            self.assertEqual(funding_source.filings_path(), self.path)

    def test_tests_never_read_the_real_radar(self):
        with patch.dict("os.environ", {}, clear=False) as env:
            env.pop("FUNDING_RADAR_DIR", None)
            self.assertFalse(funding_source.filings_path().exists())
            self.assertFalse(funding_source.radar_dir().exists())

    def test_company_key(self):
        self.assertEqual(funding_source.company_key("DoorDash USA"), "doordash")
        self.assertEqual(funding_source.company_key("Scale AI"), "scale")
        self.assertEqual(funding_source.company_key("Acme Platform Inc"), "acme")

    def test_board_confidence_floor(self):
        recent = funding_source.load_companies(self.path, days=30, today=TODAY)
        self.assertEqual({c.cik for c in funding_source.eligible(recent, "medium")}, {"1", "2", "7"})
        self.assertEqual({c.cik for c in funding_source.eligible(recent, "high")}, {"2"})
        self.assertEqual({c.cik for c in funding_source.eligible(recent, "low")}, {"1", "2", "3", "7"})


def _board_jobs(tasks):
    (kind, slug), = tasks
    urls = {"as": f"https://jobs.ashbyhq.com/{slug}/abc", "gh": f"https://job-boards.greenhouse.io/{slug}/jobs/1",
            "lv": f"https://jobs.lever.co/{slug}/xyz"}
    company = {"andromeda": "Andromeda", "summer": "Summer", "ecoinc": "Ecoinc"}[slug]
    return ([{"job_id": f"{kind}-{slug}-1", "source": {"as": "ashby", "gh": "greenhouse"}[kind],
              "title": "Software Engineer, New Grad", "company": company, "apply_url": urls[kind],
              "location": "San Francisco, CA", "date_posted": "2026-11-10T00:00:00+00:00",
              "description": "Build robots."}], {})


class TestFetch(_Tmp):
    def test_rows_carry_source_and_funding_fields(self):
        with patch("jobbot.ats_client.fetch_boards", side_effect=_board_jobs) as fb:
            rows = funding_source.fetch_jobs(self.path, days=30, today=TODAY)
        self.assertEqual(fb.call_count, 3)  # one call per eligible board
        fetched = sorted(t for call in fb.call_args_list for t in call.args[0])
        self.assertEqual(fetched, [("as", "andromeda"), ("gh", "ecoinc"), ("gh", "summer")])
        by = {r["job_id"]: r for r in rows}
        r = by["as-andromeda-1"]
        self.assertEqual(r["source"], "funding")
        self.assertEqual(r["funding_amount"], 30_020_303)
        self.assertEqual(r["funding_filed"], "2026-11-13")
        self.assertEqual(r["funding_region"], "SF Bay Area")
        self.assertEqual(r["company"], "Andromeda Robotics")  # prettified slug replaced by the SEC name
        self.assertEqual(by["gh-ecoinc-1"]["company"], "Eco")  # prettified slug replaced
        self.assertEqual(funding_source.last_stats["boards"], 3)

    def test_already_crawled_boards_are_not_fetched_again(self):
        with patch("jobbot.ats_client.fetch_boards", side_effect=_board_jobs) as fb:
            funding_source.fetch_jobs(self.path, days=30, today=TODAY,
                                      crawled={("gh", "summer"), ("as", "ANDROMEDA")})
        self.assertEqual([c.args[0] for c in fb.call_args_list], [[("gh", "ecoinc")]])
        self.assertEqual(funding_source.last_stats["already_crawled"], 2)

    def test_fetch_failure_is_soft(self):
        with patch("jobbot.ats_client.fetch_boards", side_effect=RuntimeError("boom")):
            self.assertEqual(funding_source.fetch_jobs(self.path, days=30, today=TODAY), [])

    def test_annotate_tags_other_sources(self):
        jobs = [
            {"company": "Summer", "apply_url": "https://boards.greenhouse.io/summer/jobs/9"},
            {"company": "Andromeda Robotics Inc", "apply_url": "https://simplify.jobs/x"},
            {"company": "Eco", "apply_url": "https://example.com/eco"},    # short name: board only
            {"company": "Oldround", "apply_url": "https://jobs.ashbyhq.com/oldround/1"},  # outside 30d
        ]
        self.assertEqual(funding_source.annotate(jobs, self.path, days=30, today=TODAY), 2)
        self.assertEqual(jobs[0]["funding_filed"], "2026-11-02")
        self.assertEqual(jobs[1]["funding_cik"], "1")
        self.assertNotIn("funding_filed", jobs[2])
        self.assertNotIn("funding_filed", jobs[3])


class TestRunPersonal(_Tmp):
    def test_discovery_registers_source_and_keeps_fields(self):
        from jobbot import run_personal

        job = {"job_id": "as-1", "source": "funding", "title": "Software Engineer, New Grad",
               "company": "Andromeda", "apply_url": "https://jobs.ashbyhq.com/andromeda/1",
               "location": "San Francisco, CA", "date_posted": "2026-11-10", "description": "x",
               "funding_amount": 30_020_303, "funding_filed": "2026-11-13", "funding_region": "SF Bay Area"}
        off = {k: False for k in dir(personal_config) if k.startswith("PERSONAL_USE_")}
        off["PERSONAL_USE_FUNDING"] = True
        with patch.multiple(personal_config, **off), \
                patch("jobbot.ats_client.fetch_jobs", return_value=[]), \
                patch("jobbot.funding_source.fetch_jobs", return_value=[job]) as fj, \
                patch("jobbot.funding_source.annotate", return_value=0):
            rows = run_personal.discover_rows()
        fj.assert_called_once()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["funding_filed"], "2026-11-13")
        rec = run_personal._to_record(rows[0])
        self.assertEqual(rec["funding_amount"], 30_020_303)
        self.assertEqual(rec["source"], "funding")
        self.assertNotIn("funding_filed", run_personal._to_record({"job_id": "x"}))

    def test_disabled_by_flag(self):
        from jobbot import run_personal

        off = {k: False for k in dir(personal_config) if k.startswith("PERSONAL_USE_")}
        with patch.multiple(personal_config, **off), \
                patch("jobbot.ats_client.fetch_jobs", return_value=[]), \
                patch("jobbot.funding_source.fetch_jobs") as fj:
            run_personal.discover_rows()
        fj.assert_not_called()


class TestPriority(unittest.TestCase):
    def test_funding_bonus_is_small(self):
        base = {"company": "Somestartup", "score": 70, "job_type": "newgrad"}
        funded = dict(base, funding_filed="2026-11-13")
        with patch.object(personal_config, "FUNDING_BONUS", 5.0):
            self.assertEqual(apply._priority(funded) - apply._priority(base), 5.0)
            strong = dict(base, score=80)
            self.assertLess(apply._priority(funded), apply._priority(strong))


if __name__ == "__main__":
    unittest.main()
