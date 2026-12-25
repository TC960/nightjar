"""Tests for the optional paid Apify sources + cross-source dedup helper.

No network calls: we exercise the pure normalizers, the off-by-default gating,
and the cross-source dedup keys (jobbot.rows).
"""

from __future__ import annotations

import unittest

from jobbot import apify_source
from jobbot.apify_source import (
    _company_from_workday_url,
    _norm_fantastic,
    _norm_workday,
)
from jobbot.rows import composite_key as _composite_key, url_key as _url_key


class TestGatingOffByDefault(unittest.TestCase):
    def test_linkedin_disabled_returns_empty(self):
        # LINKEDIN_ENABLED defaults False in a clean env -> no network, no cost.
        self.assertEqual(apify_source.fetch_linkedin(), [])

    def test_workday_disabled_returns_empty(self):
        self.assertEqual(apify_source.fetch_workday(), [])


class TestLinkedInNormalizer(unittest.TestCase):
    def test_maps_core_fields(self):
        item = {
            "id": "123",
            "title": "Software Engineer Intern",
            "organization": "Stripe",
            "url": "https://linkedin.com/jobs/view/123",
            "external_apply_url": "https://stripe.com/apply/123",
            "locations_derived": ["San Francisco, California, United States"],
            "ai_work_arrangement": "Remote OK",
            "ai_salary_currency": "USD",
            "ai_salary_minvalue": 40,
            "ai_salary_maxvalue": 55,
            "ai_salary_unittext": "HOUR",
            "ai_visa_sponsorship": True,
            "date_posted": "2026-06-01T00:00:00",
            "description_text": "Build things.",
        }
        j = _norm_fantastic(item, "linkedin", "li")
        self.assertEqual(j["job_id"], "li-123")
        self.assertEqual(j["source"], "linkedin")
        self.assertEqual(j["company"], "Stripe")
        self.assertEqual(j["apply_url"], "https://stripe.com/apply/123")  # external preferred
        self.assertEqual(j["location"], "San Francisco, California, United States")
        self.assertEqual(j["arrangement"], "Remote")
        self.assertEqual(j["salary"], "$40–$55/hour")
        self.assertEqual(j["sponsorship"], "H1B")
        self.assertEqual(j["description"], "Build things.")

    def test_unknown_sponsorship_when_not_true(self):
        j = _norm_fantastic({"id": "1", "title": "T", "organization": "C", "url": "u"}, "linkedin", "li")
        self.assertEqual(j["sponsorship"], "unknown")
        self.assertEqual(j["arrangement"], "On-site")


class TestWorkdayNormalizer(unittest.TestCase):
    def test_company_from_myworkdayjobs(self):
        self.assertEqual(
            _company_from_workday_url("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/x"),
            "nvidia",
        )

    def test_company_from_myworkdaysite(self):
        self.assertEqual(
            _company_from_workday_url("https://wd3.myworkdaysite.com/recruiting/pwc/Global_Careers/job/y"),
            "pwc",
        )

    def test_maps_and_hashes_id(self):
        item = {
            "title": "Data Analyst Intern",
            "description": "<p>Do <b>data</b>.</p>",
            "locations": ["Austin, TX"],
            "url": "https://adobe.wd5.myworkdayjobs.com/x/job/austin/data-analyst_JR1",
            "date_posted": "2026-05-07",
        }
        j = _norm_workday(item)
        self.assertTrue(j["job_id"].startswith("wd-"))
        self.assertEqual(j["source"], "workday")
        self.assertEqual(j["company"], "Adobe")
        self.assertEqual(j["location"], "Austin, TX")
        self.assertEqual(j["description"], "Do data .")
        self.assertEqual(j["date_posted"], "2026-05-07")

    def test_job_id_stable_for_same_url(self):
        a = _norm_workday({"url": "https://x.wd1.myworkdayjobs.com/b/job/1", "title": "T"})
        b = _norm_workday({"url": "https://x.wd1.myworkdayjobs.com/b/job/1", "title": "T"})
        self.assertEqual(a["job_id"], b["job_id"])


class TestCompositeKey(unittest.TestCase):
    def test_normalizes_case_and_city(self):
        k = _composite_key("Stripe", "Software Engineer Intern", "San Francisco, California, United States")
        self.assertEqual(k, "stripe|software engineer intern|san francisco")

    def test_same_role_different_source_matches(self):
        ats = _composite_key("Stripe", "Software Engineer Intern", "San Francisco, CA")
        li = _composite_key("stripe", "software engineer intern", "San Francisco, California, United States")
        self.assertEqual(ats, li)

    def test_empty_when_missing_company_or_title(self):
        self.assertEqual(_composite_key("", "Title", "NYC"), "")
        self.assertEqual(_composite_key("Co", "", "NYC"), "")


class TestUrlKey(unittest.TestCase):
    def test_gh_jid_matches_across_hosts(self):
        # Simplify links to a Greenhouse posting; the shared gh_jid dedups them.
        a = _url_key("https://www.esri.com/careers/4961122007?gh_jid=4961122007")
        b = _url_key("https://boards.greenhouse.io/esri/jobs/4961122007?gh_jid=4961122007")
        self.assertEqual(a, b)
        self.assertEqual(a, "gh_jid:4961122007")

    def test_host_path_fallback_ignores_query_and_www(self):
        a = _url_key("https://jobs.lever.co/acme/abc-123?utm_source=x")
        b = _url_key("https://www.jobs.lever.co/acme/abc-123/")
        self.assertEqual(a, b)

    def test_empty_url(self):
        self.assertEqual(_url_key(""), "")
        self.assertEqual(_url_key(None), "")


if __name__ == "__main__":
    unittest.main()
