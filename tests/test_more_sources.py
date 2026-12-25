"""speedyapply / zshah / extra discovery sources, and cross-source dedup (2026-09-23)."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from profiles import use_profile

from jobbot import extra_source, portals, run_personal, speedyapply_source, zshah_source

MD = """
# 2027 New Grad

| Company | Position | Location | Salary | Posting | Age |
|---|---|---|---|---|---|
| <a href="https://www.nvidia.com"><strong>NVIDIA</strong></a> | Software QA Engineer- New College Grad 2026 | Santa Clara, CA | $172k/yr | <a href="https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/US-CA-Santa-Clara/Software-QA-Engineer--New-College-Grad-2026_JR2025900"><img alt="Apply"/></a> | 5d |
| <a href="https://www.acme.com"><strong>Acme</strong></a> | Software Engineer, Early Career | San Francisco, CA | $150k/yr | <a href="https://boards.greenhouse.io/acme/jobs/6200626004?gh_jid=6200626004"><img alt="Apply"/></a> | 2d |
| **Stripe** | Software Engineer - Early Career | San Francisco, CA | $207k/yr | [Apply](https://stripe.com/jobs/search?gh_jid=4000000002) | 4d |
| <a href="https://x.com"><strong>Acme</strong></a> | Senior Software Engineer | Austin, TX | | <a href="https://jobs.ashbyhq.com/acme/11111111-2222-3333-4444-555555555555"><img/></a> | 1d |
| <a href="https://y.com"><strong>Beta</strong></a> | Software Engineer | Toronto, Canada | | <a href="https://jobs.lever.co/beta/11111111-2222-3333-4444-666666666666"><img/></a> | 1d |
| <a href="https://z.com"><strong>Gamma</strong></a> | Account Executive | Boston, MA | | <a href="https://jobs.lever.co/gamma/11111111-2222-3333-4444-777777777777"><img/></a> | 1d |
"""


class TestSpeedyApplyParse(unittest.TestCase):
    def test_table_parse(self):
        now = datetime(2026, 9, 23, tzinfo=timezone.utc)
        rows = speedyapply_source.parse_table(MD, now)
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows[0]["company"], "NVIDIA")
        self.assertTrue(rows[0]["apply_url"].startswith("https://nvidia.wd5"))
        self.assertTrue(rows[0]["date_posted"].startswith("2026-09-18"))
        self.assertEqual(rows[2]["company"], "Stripe")
        self.assertIn("stripe.com", rows[2]["apply_url"])

    def test_filters_applyable_us_non_senior_engineering(self):
        with patch.object(speedyapply_source, "_fetch_text", return_value=MD):
            jobs = speedyapply_source.fetch_jobs(files=(("x.md", "new_grad"),))
        companies = sorted(j["company"] for j in jobs)
        # Acme: senior. Beta: Canada. Gamma: not engineering. Stripe's own-domain
        # link carries ?gh_jid=, so it is kept for gh_custom (2026-11-04).
        self.assertEqual(companies, ["Acme", "NVIDIA", "Stripe"])
        self.assertTrue(all(j["job_id"].startswith("speedyapply::") for j in jobs))
        self.assertTrue(all(j["source"] == "speedyapply" for j in jobs))

    def test_fail_soft(self):
        with patch.object(speedyapply_source, "_fetch_text", side_effect=RuntimeError("boom")):
            self.assertEqual(speedyapply_source.fetch_jobs(files=(("x.md", "i"),)), [])
        self.assertEqual(speedyapply_source.parse_table("not a table"), [])


ZSHAH = {"jobs": [
    {"id": "a", "company": "KLA", "title": "Software Engineering Intern", "season": "Not stated",
     "location": "Milpitas, CA", "url": "https://kla.wd1.myworkdayjobs.com/Search/job/Milpitas-CA/SWE-Intern_2641325-1",
     "posted_at": "2026-09-22T00:00:00Z", "sponsorship": "unknown"},
    {"id": "b", "company": "Anduril", "title": "SWE Intern", "season": "Summer 2027", "location": "Costa Mesa, CA",
     "url": "https://boards.greenhouse.io/andurilindustries/jobs/1", "sponsorship": "citizens-only"},
    {"id": "c", "company": "Foo", "title": "SWE Intern", "season": "Fall 2026", "location": "Boston, MA",
     "url": "https://jobs.ashbyhq.com/foo/11111111-2222-3333-4444-555555555555", "sponsorship": "unknown"},
    {"id": "d", "company": "Bar", "title": "SWE Intern", "season": "Summer 2027", "location": "Boston, MA",
     "url": "https://jobs.ashbyhq.com/bar/11111111-2222-3333-4444-666666666666", "sponsorship": "no-sponsorship"},
    {"id": "e", "company": "Baz", "title": "SWE Intern", "season": "Summer 2027", "location": "Seattle, WA",
     "url": "https://careers.baz.com/1", "sponsorship": "offers"},
    {"id": "f", "company": "Qux", "title": "ML Intern", "season": "Summer 2027", "location": "Austin, TX",
     "url": "https://jobs.lever.co/qux/11111111-2222-3333-4444-777777777777", "sponsorship": "offers"},
]}


@use_profile("intl_student")
class TestZshah(unittest.TestCase):
    def test_filters(self):
        # The intl_student fixture needs US sponsorship and is not a US citizen.
        jobs = zshah_source.parse(ZSHAH)
        self.assertEqual(sorted(j["company"] for j in jobs), ["KLA", "Qux"])

    def test_sponsorship_drops_follow_the_profile(self):
        with patch("jobbot.profile.needs_sponsorship", return_value=False):
            jobs = zshah_source.parse(ZSHAH)
        self.assertEqual(sorted(j["company"] for j in jobs), ["Bar", "KLA", "Qux"])
        citizen = {"citizen": True, "require_sponsorship": False}
        with patch("jobbot.profile.needs_sponsorship", return_value=False), \
                patch("jobbot.profile.work_auth", return_value=citizen):
            jobs = zshah_source.parse(ZSHAH)
        self.assertEqual(sorted(j["company"] for j in jobs), ["Anduril", "Bar", "KLA", "Qux"])

    def test_a_citizen_who_needs_no_sponsorship_keeps_both_labels(self):
        with use_profile("example"):
            jobs = zshah_source.parse(ZSHAH)
        self.assertEqual(sorted(j["company"] for j in jobs), ["Anduril", "Bar", "KLA", "Qux"])

    def test_fail_soft(self):
        self.assertEqual(zshah_source.parse(None), [])
        self.assertEqual(zshah_source.parse({"jobs": [None, 1, "x"]}), [])
        with patch.object(zshah_source, "_load", side_effect=RuntimeError("boom")):
            self.assertEqual(zshah_source.fetch_jobs(), [])


class TestExtraSource(unittest.TestCase):
    def test_reads_applyable_and_counts_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "extra_jobs.jsonl"
            p.write_text("\n".join([
                json.dumps({"title": "SWE New Grad", "company": "A", "apply_url": "https://jobs.lever.co/a/x-y",
                            "location": "Austin, TX", "source": "indeed"}),
                json.dumps({"title": "SWE New Grad", "company": "B", "apply_url": "https://www.indeed.com/viewjob?jk=1"}),
                "not json",
                "",
            ]))
            jobs = extra_source.fetch_jobs(p)
        self.assertEqual([j["company"] for j in jobs], ["A"])
        self.assertEqual(extra_source.last_dropped, 1)
        self.assertEqual(jobs[0]["source"], "indeed")

    def test_missing_file(self):
        self.assertEqual(extra_source.fetch_jobs(Path("/nonexistent/extra.jsonl")), [])


class TestCrossSourceDedup(unittest.TestCase):
    """The same opening from Simplify and speedyapply must survive once."""

    def test_job_key_variants(self):
        wd_a = "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/US-CA/QA--New-College-Grad-2026_JR2025900"
        wd_b = "https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/US-CA/QA--New-College-Grad-2026_JR2025900/apply"
        self.assertEqual(portals.job_key(wd_a), portals.job_key(wd_b))
        self.assertEqual(portals.job_key("https://boards.greenhouse.io/acme/jobs/62?gh_jid=62"),
                         portals.job_key("https://job-boards.greenhouse.io/acme/jobs/62"))
        u = "11111111-2222-3333-4444-555555555555"
        self.assertEqual(portals.job_key(f"https://jobs.ashbyhq.com/a/{u}/application"),
                         portals.job_key(f"https://jobs.ashbyhq.com/a/{u}"))
        self.assertEqual(portals.job_key("https://stripe.com/jobs/1"), "")

    def test_dedup_drops_mirror_with_different_title_casing_and_url(self):
        rows = [
            {"company": "NVIDIA", "title": "Software QA Engineer", "location": "Santa Clara, CA",
             "apply_url": "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/US-CA/QA_JR2025900"},
            {"company": "Nvidia Corp", "title": "Software QA Engineer - New College Grad", "location": "Santa Clara",
             "apply_url": "https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/US-CA/QA_JR2025900"},
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 1)


if __name__ == "__main__":
    unittest.main()
