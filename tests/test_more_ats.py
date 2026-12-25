"""SmartRecruiters and Workable discovery (ats_client). Mocked HTTP only."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from jobbot import ats_client as A
from jobbot import board_discovery as B
from jobbot import company_universe as cu
from jobbot import portals


def resp(status=200, body=None, url="https://x"):
    r = requests.Response()
    r.status_code = status
    r._content = json.dumps(body if body is not None else {}).encode()
    r.url = url
    return r


class Router:
    """url-prefix -> response (or callable(url, params)); records calls."""

    def __init__(self, routes):
        self.routes = routes
        self.calls: list[tuple[str, dict | None]] = []

    def __call__(self, url, params=None):
        self.calls.append((url, params))
        for prefix, r in sorted(self.routes.items(), key=lambda kv: -len(kv[0])):
            if url.startswith(prefix):
                return r(url, params) if callable(r) else r
        return resp(404, {})


def sr_posting(pid, name, country="us", remote=False):
    return {"id": pid, "name": name, "company": {"identifier": "Acme1", "name": "Acme"},
            "releasedDate": "2026-09-20T10:00:00.000Z",
            "location": {"city": "Austin", "region": "TX", "country": country, "remote": remote,
                         "fullLocation": f"Austin, TX, {country.upper()}"},
            "department": {"label": "Engineering"}, "function": {"label": "IT"},
            "typeOfEmployment": {"label": "Full-time"}}


class _Base(unittest.TestCase):
    def setUp(self):
        A._host_state.clear()
        p = patch.object(A, "_sleep")
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(A._host_state.clear)


class TestSmartRecruiters(_Base):
    def test_lists_pages_filters_and_fetches_details(self):
        page1 = [sr_posting(str(i), "Senior Software Engineer") for i in range(A._SR_PAGE)]
        page2 = [sr_posting("x1", "Data Scientist, New Grad"), sr_posting("x2", "Account Executive"),
                 sr_posting("x3", "Software Engineer", country="de"),
                 sr_posting("x4", "ML Engineer", country="de", remote=True)]

        def listing(url, params):
            off = (params or {}).get("offset", 0)
            content = page1 if off == 0 else page2
            return resp(200, {"offset": off, "limit": A._SR_PAGE, "totalFound": len(page1) + len(page2),
                              "content": content})

        detail = resp(200, {"applyUrl": "https://jobs.smartrecruiters.com/Acme1/x1-apply",
                            "jobAd": {"sections": {"jobDescription": {"text": "<p>Build <b>things</b></p>"},
                                                   "qualifications": {"text": "<ul><li>Python</li></ul>"}}}})
        router = Router({"https://api.smartrecruiters.com/v1/companies/Acme1/postings/": detail,
                         "https://api.smartrecruiters.com/v1/companies/Acme1/postings": listing})
        with patch.object(A, "_get", side_effect=router):
            jobs = A._fetch_smartrecruiters("Acme1")
        ids = {j["job_id"] for j in jobs}
        self.assertIn("sr-x1", ids)
        self.assertIn("sr-x4", ids)                 # remote counts even outside the US
        # the new-grad posting gets its description although it is on page 2
        self.assertNotIn("sr-x2", ids)              # not a tech title
        self.assertNotIn("sr-x3", ids)              # Germany, on-site
        self.assertEqual(len(jobs), A._SR_PAGE + 2)
        x1 = next(j for j in jobs if j["job_id"] == "sr-x1")
        self.assertEqual(x1["company"], "Acme")
        self.assertEqual(x1["source"], "smartrecruiters")
        self.assertIn("Build things", x1["description"])
        self.assertIn("Python", x1["description"])
        details = [u for u, _p in router.calls if "/postings/" in u]
        self.assertEqual(len(details), A._SR_MAX_DETAILS)   # capped
        # rows past the detail cap keep the public posting URL
        no_detail = [j for j in jobs if not j["description"]]
        self.assertTrue(all(j["apply_url"].startswith("https://jobs.smartrecruiters.com/Acme1/") for j in no_detail))

    def test_404_propagates_for_board_health(self):
        with patch.object(A, "_get", side_effect=Router({})):
            with self.assertRaises(requests.HTTPError):
                A._fetch_smartrecruiters("Gone")


class TestWorkable(_Base):
    def test_normalises_jobs(self):
        body = {"name": "Hugging Face", "jobs": [
            {"title": "ML Engineer Intern", "shortcode": "ABC123", "telecommuting": True,
             "url": "https://apply.workable.com/j/ABC123", "published_on": "2026-09-01",
             "city": "New York", "state": "NY", "country": "United States",
             "description": "<p>Train &amp; ship models</p>", "employment_type": "Internship",
             "department": "Science", "function": "Engineering"}]}
        with patch.object(A, "_get", side_effect=Router({"https://apply.workable.com/api/v1/widget/accounts/huggingface": resp(200, body)})):
            jobs = A._fetch_workable("huggingface")
        self.assertEqual(len(jobs), 1)
        j = jobs[0]
        self.assertEqual((j["job_id"], j["company"], j["source"]), ("wk-huggingface-ABC123", "Hugging Face", "workable"))
        self.assertEqual(j["apply_url"], "https://apply.workable.com/j/ABC123")
        self.assertIn("Train & ship models", j["description"])
        self.assertEqual(j["commitment"], "Internship")

    def test_fetch_boards_counts_new_kinds(self):
        with patch.object(A, "_get", side_effect=Router({})):
            jobs, counts = A.fetch_boards([("wk", "nope"), ("sr", "nope")])
        self.assertEqual(jobs, [])
        self.assertEqual(counts["wk"]["failed_404"], 1)
        self.assertEqual(counts["sr"]["failed_404"], 1)


class TestDiscoveryFlags(unittest.TestCase):
    def test_off_by_default(self):
        self.assertFalse(A.config.SMARTRECRUITERS_DISCOVER_BOARDS)
        self.assertFalse(A.config.WORKABLE_DISCOVER_BOARDS)
        self.assertEqual(B.smartrecruiters_boards(), [])
        self.assertEqual(B.workable_boards(), [])

    def test_on_merges_feed_and_universe(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "universe_slugs.json"
            p.write_text(json.dumps({"sr": ["BoschGroup"], "wk": ["huggingface"]}))
            with patch.object(cu, "SLUGS_PATH", p), \
                 patch.object(B, "_discover", side_effect=lambda k: {"sr": ["Visa"], "wk": ["acme"]}[k]), \
                 patch.object(B.config, "SMARTRECRUITERS_DISCOVER_BOARDS", True), \
                 patch.object(B.config, "WORKABLE_DISCOVER_BOARDS", True):
                self.assertEqual(B.smartrecruiters_boards(), ["Visa", "BoschGroup"])
                self.assertEqual(B.workable_boards(), ["acme", "huggingface"])

    def test_feed_patterns_skip_path_words(self):
        pat = B._PATTERNS["wk"]
        self.assertEqual(pat.search("https://apply.workable.com/acme/j/ABC/").group(1), "acme")
        self.assertIn("j", B._BLOCKLIST)
        self.assertEqual(B._PATTERNS["sr"].search("https://jobs.smartrecruiters.com/BoschGroup/744").group(1),
                         "BoschGroup")


class TestPortals(unittest.TestCase):
    def test_labelled_but_not_applyable(self):
        self.assertEqual(portals.portal_of("https://jobs.smartrecruiters.com/Visa/123"), "smartrecruiters")
        self.assertEqual(portals.portal_of("https://apply.workable.com/j/ABC"), "workable")
        self.assertFalse(portals.is_applyable("https://jobs.smartrecruiters.com/Visa/123"))
        self.assertFalse(portals.is_applyable("https://apply.workable.com/j/ABC"))


if __name__ == "__main__":
    unittest.main()
