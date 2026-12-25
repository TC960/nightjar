"""Portfolio discovery: extraction, slug candidates, validation. No network."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from jobbot import board_discovery
from jobbot import portfolio_discovery as pd
from jobbot.portfolio_discovery import Company


class TestExtraction(unittest.TestCase):
    def test_yc_json_keeps_active_hiring(self):
        body = json.dumps([
            {"name": "Acme", "website": "https://acme.dev", "status": "Active", "isHiring": True},
            {"name": "DeadCo", "website": "https://dead.co", "status": "Inactive", "isHiring": True},
            {"name": "Quiet", "website": "https://quiet.io", "status": "Active", "isHiring": False},
        ])
        names = [c.name for c in pd._extract("yc_json", body, pd._YC)]
        self.assertEqual(names, ["Acme"])

    def test_domains_drop_noise_and_own_domain(self):
        html = ('<a href="https://www.anthropic.com">x</a><a href="https://linkedin.com/in/x">'
                '<img src="https://cdn.sanity.io/a.png"><a href="https://a16z.com/about">'
                '<a href="https:\\/\\/julius.ai\\/">')
        got = {c.website for c in pd._extract("domains", html, "https://a16z.com/portfolio/")}
        self.assertEqual(got, {"https://anthropic.com", "https://julius.ai"})

    def test_paths_strip_numeric_suffix_and_skip_generic(self):
        html = '<a href="/portfolio/apiiro-2/">a</a><a href="/portfolio/all/">b</a><a href="/portfolio/abnormal-ai/">c</a>'
        got = [c.name for c in pd._extract("paths", html, "https://greylock.com/portfolio/")]
        self.assertEqual(got, ["apiiro", "abnormal ai"])

    def test_headings(self):
        html = "<h3>Sync Labs</h3><h3>Sync Labs</h3><h2>A very long heading that is not a name</h2>"
        self.assertEqual([c.name for c in pd._extract("headings", html, "https://f.inc/")], ["Sync Labs"])

    def test_ef_images(self):
        html = 'aria-label="Team_Tractable_Halftone.png" aria-label="Headshots_PolyAI_Halftone2.png"'
        self.assertEqual([c.name for c in pd._extract("ef_images", html, "https://www.joinef.com/")],
                         ["Tractable", "PolyAI"])


class TestCandidates(unittest.TestCase):
    def test_domain_label_first_then_name_forms(self):
        c = pd.candidates(Company("Sync Labs", "https://synclabs.so"))
        self.assertEqual(c[0], "synclabs")
        self.assertIn("sync-labs", c + pd.candidates(Company("Sync Labs")))

    def test_try_prefix_and_ai_tld(self):
        c = pd.candidates(Company("Profound", "https://tryprofound.com"))
        self.assertIn("profound", c)
        self.assertIn("juliusai", pd.candidates(Company("Julius", "https://julius.ai")))

    def test_cap(self):
        self.assertLessEqual(len(pd.candidates(Company("Big Name Labs Inc", "https://bignamelabs.ai"))),
                             pd.MAX_CANDIDATES)


class TestNameMatch(unittest.TestCase):
    def test_exact_and_prefix(self):
        self.assertTrue(pd.name_matches(Company("Anthropic"), "Anthropic PBC"))
        self.assertTrue(pd.name_matches(Company("cognition ai"), "Cognition AI"))

    def test_short_generic_name_needs_equality(self):
        self.assertFalse(pd.name_matches(Company("Loop"), "Loop Returns"))
        self.assertTrue(pd.name_matches(Company("Loop"), "Loop"))

    def test_different_company(self):
        self.assertFalse(pd.name_matches(Company("Reach"), "Reachdesk"))


class TestProbeValidation(unittest.TestCase):
    def _resp(self, status=200, payload=None):
        r = MagicMock(status_code=status)
        r.json.return_value = payload
        return r

    def test_ashby_rejects_board_of_another_company(self):
        company = Company("Loop", "https://loop.com")
        jobs = self._resp(payload={"jobs": [{"title": "SWE", "location": "SF"}]})
        org = MagicMock()
        org.json.return_value = {"data": {"organization": {"name": "Loop Returns",
                                                           "publicWebsite": "https://loopreturns.com"}}}
        with patch.object(pd, "_get", return_value=jobs), patch.object(pd.requests, "post", return_value=org):
            self.assertIsNone(pd.probe_ashby("loop", company))

    def test_ashby_accepts_matching_website(self):
        company = Company("deepgram", "https://deepgram.com")
        jobs = self._resp(payload={"jobs": [{"title": "Backend Engineer", "location": "USA | Remote"}]})
        org = MagicMock()
        org.json.return_value = {"data": {"organization": {"name": "Deepgram",
                                                           "publicWebsite": "https://www.deepgram.com"}}}
        with patch.object(pd, "_get", return_value=jobs), patch.object(pd.requests, "post", return_value=org):
            self.assertEqual(len(pd.probe_ashby("deepgram", company)), 1)

    def test_greenhouse_requires_board_name_match(self):
        board = self._resp(payload={"name": "Somebody Else"})
        with patch.object(pd, "_get", return_value=board):
            self.assertIsNone(pd.probe_greenhouse("reach", Company("Reach")))

    def test_lever_requires_exact_slug_and_name_in_text(self):
        self.assertIsNone(pd.probe_lever("acmecorp", Company("Acme")))
        posts = self._resp(payload=[{"text": "SWE", "descriptionPlain": "Join Paraform!", "categories": {}}])
        with patch.object(pd, "_get", return_value=posts):
            self.assertEqual(len(pd.probe_lever("paraform", Company("Paraform"))), 1)

    def test_network_failure_is_no_hit(self):
        with patch.object(pd, "_get", return_value=None):
            self.assertIsNone(pd.probe_ashby("x", Company("xcorp")))
            self.assertIsNone(pd.probe_greenhouse("x", Company("xcorp")))


class TestKnownAndOutput(unittest.TestCase):
    def test_known_slug_is_not_reprobed(self):
        with patch.object(pd, "probe_ashby") as a:
            hit = pd.probe_company(Company("Deepgram", "https://deepgram.com"),
                                   {"as": {"deepgram"}, "gh": set(), "lv": set()}, {})
        self.assertIsNone(hit)
        a.assert_not_called()

    def test_missing_slug_file_is_empty(self):
        with tempfile.TemporaryDirectory() as d, patch.object(pd, "SLUGS_PATH", Path(d) / "none.json"):
            self.assertEqual(pd.load_portfolio_slugs(), {"as": [], "gh": [], "lv": []})

    def test_board_discovery_merges_portfolio_slugs(self):
        with patch.object(board_discovery, "_discover", return_value=["known"]), \
             patch.object(board_discovery, "dead_boards", return_value=set()), \
             patch.object(board_discovery, "moves", return_value={}), \
             patch.object(board_discovery, "_universe", return_value=[]), \
             patch("jobbot.portfolio_discovery.load_portfolio_slugs",
                   return_value={"as": ["cognition", "known"], "gh": [], "lv": []}), \
             patch.object(board_discovery.config, "ASHBY_DISCOVER_BOARDS", True), \
             patch.object(board_discovery.config, "ATS_ASHBY_BOARDS", []):
            self.assertEqual(board_discovery.ashby_boards(), ["known", "cognition"])

    def test_us_engineering_count(self):
        jobs = [{"title": "Software Engineer", "location": "San Francisco, CA"},
                {"title": "Account Executive", "location": "Chicago, IL"},
                {"title": "ML Engineer", "location": "London, UK"}]
        self.assertEqual(pd.us_engineering_count(jobs), 1)


if __name__ == "__main__":
    unittest.main()
