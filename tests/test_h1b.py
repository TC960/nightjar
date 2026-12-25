"""Tests for the H-1B sponsorship module (USCIS Employer Data Hub)."""

from __future__ import annotations

import json
import unittest
from unittest.mock import MagicMock, patch

from jobbot import h1b


_SAMPLE_CSV_2023 = (
    '"Fiscal Year",Employer,"Initial Approval","Initial Denial",'
    '"Continuing Approval","Continuing Denial",NAICS,"Tax ID",State,City,ZIP\n'
    '2023,"STRIPE, INC.",10,0,5,0,52,1111,CA,SAN FRANCISCO,94103\n'
    '2023,"AMAZON.COM SERVICES LLC",100,1,50,0,45,2222,WA,SEATTLE,98109\n'
    '2023,"TINY STARTUP LLC",1,0,0,0,54,3333,NY,NEW YORK,10001\n'
)

_SAMPLE_CSV_2022 = (
    '"Fiscal Year",Employer,"Initial Approval","Initial Denial",'
    '"Continuing Approval","Continuing Denial",NAICS,"Tax ID",State,City,ZIP\n'
    '2022,"AMAZON COM SERVICES LLC",80,0,40,0,45,2222,WA,SEATTLE,98109\n'
)


class TestNorm(unittest.TestCase):
    def test_strips_case_punctuation_and_suffix(self):
        self.assertEqual(h1b._norm("Stripe"), "stripe")
        self.assertEqual(h1b._norm("STRIPE, INC."), "stripe")

    def test_matches_across_suffix_variants(self):
        self.assertEqual(h1b._norm("Acme Corp"), h1b._norm("ACME CORPORATION"))
        self.assertEqual(h1b._norm("Acme, LLC"), h1b._norm("Acme L.L.C"))

    def test_amazon_dot_and_no_dot_merge(self):
        self.assertEqual(
            h1b._norm("Amazon.com Services LLC"), h1b._norm("AMAZON COM SERVICES LLC")
        )

    def test_never_reduces_nonempty_name_to_empty(self):
        # "LLC" alone is entirely a suffix token; must keep at least one token.
        self.assertEqual(h1b._norm("LLC"), "llc")

    def test_empty_input(self):
        self.assertEqual(h1b._norm(""), "")
        self.assertEqual(h1b._norm(None), "")


class TestParseDatahubCsv(unittest.TestCase):
    def test_parses_and_sums_approvals(self):
        agg: dict = {}
        h1b._parse_datahub_csv(_SAMPLE_CSV_2023, 2023, agg)
        entry = agg[h1b._norm("Stripe")]
        self.assertEqual(entry["filings"], 15)  # 10 + 5
        self.assertEqual(entry["last_fy"], 2023)
        self.assertEqual(entry["matched_name"], "STRIPE, INC.")

    def test_merges_punctuation_variants_across_rows(self):
        agg: dict = {}
        h1b._parse_datahub_csv(_SAMPLE_CSV_2023, 2023, agg)
        h1b._parse_datahub_csv(_SAMPLE_CSV_2022, 2022, agg)
        entry = agg[h1b._norm("Amazon.com Services LLC")]
        # 100 + 50 (2023, dotted) + 80 + 40 (2022, no dot) all merge into one key
        self.assertEqual(entry["filings"], 270)
        self.assertEqual(entry["last_fy"], 2023)

    def test_zero_approval_rows_do_not_advance_last_fy(self):
        agg: dict = {}
        csv_text = (
            '"Fiscal Year",Employer,"Initial Approval","Initial Denial",'
            '"Continuing Approval","Continuing Denial",NAICS,"Tax ID",State,City,ZIP\n'
            '2024,"ZERO ROWS INC",0,0,0,0,52,4444,CA,SF,94103\n'
        )
        h1b._parse_datahub_csv(csv_text, 2024, agg)
        entry = agg[h1b._norm("Zero Rows Inc")]
        self.assertEqual(entry["filings"], 0)
        self.assertEqual(entry["last_fy"], 0)

    def test_skips_rows_with_missing_employer_or_bad_counts(self):
        agg: dict = {}
        csv_text = (
            '"Fiscal Year",Employer,"Initial Approval","Initial Denial",'
            '"Continuing Approval","Continuing Denial",NAICS,"Tax ID",State,City,ZIP\n'
            '2023,,1,0,0,0,51,8070,DE,WILMINGTON,19801\n'
            '2023,"BAD COUNT CO",notanumber,0,0,0,51,9999,DE,WILMINGTON,19801\n'
        )
        h1b._parse_datahub_csv(csv_text, 2023, agg)
        self.assertEqual(agg, {})


class TestLookupCompanyWithMockedIndex(unittest.TestCase):
    """Exercise lookup_company() purely against a mocked in-memory index --
    no real network or bundled-file access."""

    def setUp(self):
        h1b._index = {
            h1b._norm("Stripe"): {
                "matched_name": "STRIPE, INC.",
                "filings": 15,
                "last_fy": 2023,
            },
            h1b._norm("Amazon.com Services LLC"): {
                "matched_name": "AMAZON.COM SERVICES LLC",
                "filings": 270,
                "last_fy": 2023,
            },
        }
        h1b._loaded_at = __import__("time").time()

    def tearDown(self):
        h1b._index = None
        h1b._loaded_at = 0.0

    def test_known_company_sponsors(self):
        result = h1b.lookup_company("Stripe")
        self.assertEqual(
            result,
            {
                "sponsors": True,
                "filings": 15,
                "last_fy": 2023,
                "matched_name": "STRIPE, INC.",
            },
        )

    def test_fuzzy_match_with_suffix_and_punctuation(self):
        result = h1b.lookup_company("amazon.com services, llc")
        self.assertTrue(result["sponsors"])
        self.assertEqual(result["matched_name"], "AMAZON.COM SERVICES LLC")

    def test_unknown_company_returns_false_result(self):
        result = h1b.lookup_company("Some Tiny Unknown Company XYZ")
        self.assertEqual(
            result,
            {"sponsors": False, "filings": 0, "last_fy": None, "matched_name": None},
        )

    def test_empty_string_company(self):
        result = h1b.lookup_company("")
        self.assertFalse(result["sponsors"])

    def test_return_shape_has_expected_keys(self):
        result = h1b.lookup_company("Stripe")
        self.assertEqual(
            set(result.keys()), {"sponsors", "filings", "last_fy", "matched_name"}
        )


class TestLookupCompanyGracefulDegradation(unittest.TestCase):
    def tearDown(self):
        h1b._index = None
        h1b._loaded_at = 0.0

    @patch("jobbot.h1b._ensure_loaded")
    def test_lookup_never_raises_on_internal_error(self, mock_ensure):
        mock_ensure.side_effect = RuntimeError("boom")
        result = h1b.lookup_company("Stripe")
        self.assertEqual(
            result,
            {"sponsors": False, "filings": 0, "last_fy": None, "matched_name": None},
        )


class TestEnsureLoadedFallsBackToBundled(unittest.TestCase):
    """With no live cache present, _ensure_loaded() must fall back to the
    checked-in jobbot/data_h1b.json snapshot -- fully offline."""

    def setUp(self):
        h1b._index = None
        h1b._loaded_at = 0.0

    def tearDown(self):
        h1b._index = None
        h1b._loaded_at = 0.0

    @patch("jobbot.h1b._load_fresh_cache", return_value=None)
    def test_falls_back_to_bundled_snapshot(self, _mock_cache):
        index = h1b._ensure_loaded()
        self.assertIsInstance(index, dict)
        self.assertGreater(len(index), 0)
        # A well-known major sponsor should be present in the bundled snapshot.
        self.assertIn("google", index)

    @patch("jobbot.h1b._load_fresh_cache", return_value=None)
    def test_lookup_company_works_end_to_end_offline(self, _mock_cache):
        result = h1b.lookup_company("Google LLC")
        self.assertTrue(result["sponsors"])
        self.assertGreater(result["filings"], 0)


class TestBundledSnapshotFile(unittest.TestCase):
    """Sanity-check the shape of jobbot/data_h1b.json directly."""

    def test_bundled_file_loads_and_has_meta_and_employers(self):
        raw = json.loads(h1b._BUNDLED_FILE.read_text(encoding="utf-8"))
        self.assertIn("_meta", raw)
        self.assertIn("employers", raw)
        self.assertGreater(len(raw["employers"]), 1000)

    def test_bundled_entries_have_expected_fields(self):
        raw = json.loads(h1b._BUNDLED_FILE.read_text(encoding="utf-8"))
        sample_key = next(iter(raw["employers"]))
        entry = raw["employers"][sample_key]
        self.assertIn("matched_name", entry)
        self.assertIn("filings", entry)
        self.assertIn("last_fy", entry)


class TestRefresh(unittest.TestCase):
    def setUp(self):
        h1b._index = None
        h1b._loaded_at = 0.0

    def tearDown(self):
        h1b._index = None
        h1b._loaded_at = 0.0

    @patch("jobbot.h1b._write_cache")
    @patch("jobbot.h1b._download_fy")
    def test_refresh_force_builds_from_downloaded_csvs(self, mock_download, mock_write):
        mock_download.side_effect = lambda fy: {
            2023: _SAMPLE_CSV_2023,
            2022: _SAMPLE_CSV_2022,
            2021: None,
        }.get(fy)

        h1b.refresh(force=True)

        self.assertIsNotNone(h1b._index)
        self.assertIn(h1b._norm("Stripe"), h1b._index)
        mock_write.assert_called_once()

    @patch("jobbot.h1b._write_cache")
    @patch("jobbot.h1b._download_fy", return_value=None)
    def test_refresh_all_downloads_fail_is_noop(self, mock_download, mock_write):
        h1b.refresh(force=True)
        self.assertIsNone(h1b._index)
        mock_write.assert_not_called()

    @patch("jobbot.h1b._load_fresh_cache")
    def test_refresh_without_force_reuses_fresh_cache(self, mock_cache):
        mock_cache.return_value = {"acme": {"matched_name": "ACME", "filings": 20, "last_fy": 2023}}
        h1b.refresh(force=False)
        self.assertEqual(h1b._index, {"acme": {"matched_name": "ACME", "filings": 20, "last_fy": 2023}})

    @patch("jobbot.h1b._download_fy")
    def test_refresh_min_filings_threshold_filters_small_employers(self, mock_download):
        mock_download.side_effect = lambda fy: _SAMPLE_CSV_2023 if fy == 2023 else None
        with patch("jobbot.h1b._write_cache"):
            h1b.refresh(force=True)
        # "TINY STARTUP LLC" only has 1 approval, below _MIN_FILINGS (15).
        self.assertNotIn(h1b._norm("Tiny Startup LLC"), h1b._index)
        self.assertIn(h1b._norm("Stripe"), h1b._index)

    @patch("jobbot.h1b._download_fy", side_effect=RuntimeError("network exploded"))
    def test_refresh_never_raises_even_on_unexpected_exception(self, _mock_download):
        try:
            h1b.refresh(force=True)
        except Exception as exc:  # pragma: no cover - test fails via assertion below
            self.fail(f"refresh() raised unexpectedly: {exc}")


class TestDownloadFyGracefulFailure(unittest.TestCase):
    @patch("jobbot.h1b.requests.get")
    def test_download_fy_returns_none_on_request_exception(self, mock_get):
        mock_get.side_effect = ConnectionError("no network")
        self.assertIsNone(h1b._download_fy(2023))

    @patch("jobbot.h1b.requests.get")
    def test_download_fy_returns_none_on_http_error(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = Exception("404")
        mock_get.return_value = mock_resp
        self.assertIsNone(h1b._download_fy(1999))

    @patch("jobbot.h1b.requests.get")
    def test_download_fy_returns_text_on_success(self, mock_get):
        mock_resp = MagicMock()
        mock_resp.raise_for_status.return_value = None
        mock_resp.text = _SAMPLE_CSV_2023
        mock_get.return_value = mock_resp
        self.assertEqual(h1b._download_fy(2023), _SAMPLE_CSV_2023)


class TestExtendedNameMatching(unittest.TestCase):
    """Bridging name extension between the job feed and the as-filed entity.

    Suffix stripping handles "Stripe" vs "STRIPE, INC.". These cover the other
    shape: the legal entity carries words the careers page drops, e.g. the ATS
    reports "Robinhood" while USCIS files under "Robinhood Markets".
    """

    INDEX = {
        "robinhood markets": {
            "filings": 540, "last_fy": 2023, "matched_name": "ROBINHOOD MARKETS INC",
        },
        "nimbus": {
            "filings": 12, "last_fy": 2023, "matched_name": "NIMBUS LABS INC",
        },
        "machine intelligence": {
            "filings": 99, "last_fy": 2023, "matched_name": "MACHINE INTELLIGENCE CO",
        },
        "acme": {"filings": 5, "last_fy": 2022, "matched_name": "ACME CORP"},
        "acme robotics": {"filings": 400, "last_fy": 2023, "matched_name": "ACME ROBOTICS INC"},
    }

    def _lookup(self, name: str) -> dict:
        with patch.object(h1b, "_ensure_loaded", return_value=self.INDEX):
            return h1b.lookup_company(name)

    def test_feed_name_shorter_than_filed_entity(self):
        result = self._lookup("Robinhood")
        self.assertTrue(result["sponsors"])
        self.assertEqual(result["filings"], 540)
        self.assertEqual(result["matched_name"], "ROBINHOOD MARKETS INC")

    def test_feed_name_longer_than_filed_entity(self):
        # Ashby slug "Nimbus%20Platform%20Inc" -> "Nimbus Platform"
        result = self._lookup("Nimbus Platform")
        self.assertTrue(result["sponsors"])
        self.assertEqual(result["matched_name"], "NIMBUS LABS INC")

    def test_does_not_match_on_partial_token(self):
        # "mach" is a prefix of "machine" but not a whole token — must not match,
        # or every short company name would collide with a larger unrelated one.
        self.assertFalse(self._lookup("Mach")["sponsors"])

    def test_rejects_generic_short_queries(self):
        for generic in ("Ai", "Co", "The"):
            with self.subTest(generic=generic):
                self.assertFalse(self._lookup(generic)["sponsors"])

    def test_exact_match_wins_over_a_larger_extension(self):
        # "acme" is present exactly AND prefixes "acme robotics" (400 filings).
        # The exact entry must win — we are not trying to find the biggest
        # lookalike, only to resolve the company actually named.
        self.assertEqual(self._lookup("Acme")["filings"], 5)

    def test_unknown_subsidiary_falls_back_to_parent(self):
        # An entity the feed names more specifically than USCIS does
        # ("Acme Robotics Division") should still resolve to the parent's
        # filing history. Over-matching here is the safe direction: a
        # subsidiary of a sponsor is very likely to sponsor, and the policy
        # layer keeps unlabeled companies regardless.
        result = self._lookup("Acme Widgets")
        self.assertTrue(result["sponsors"])
        self.assertEqual(result["matched_name"], "ACME CORP")

    def test_exact_match_still_preferred_over_extension(self):
        with patch.object(h1b, "_ensure_loaded", return_value=self.INDEX):
            self.assertEqual(h1b.lookup_company("Acme Robotics")["filings"], 400)

    def test_unmatched_company_returns_no_evidence(self):
        result = self._lookup("Some Company That Does Not Exist")
        self.assertFalse(result["sponsors"])
        self.assertEqual(result["filings"], 0)
        self.assertIsNone(result["matched_name"])


class TestExtendedMatchingAgainstRealSnapshot(unittest.TestCase):
    """Sanity checks against the bundled USCIS snapshot, not a fixture."""

    def test_known_large_sponsors_resolve(self):
        for name in ("Robinhood", "Palantir", "Databricks", "Stripe", "Lyft"):
            with self.subTest(company=name):
                self.assertTrue(
                    h1b.lookup_company(name)["sponsors"],
                    f"{name} should resolve to a known H-1B sponsor",
                )

    def test_generic_tokens_do_not_false_positive(self):
        for name in ("Ai", "Co", "Inc", "Labs"):
            with self.subTest(company=name):
                self.assertFalse(h1b.lookup_company(name)["sponsors"])


if __name__ == "__main__":
    unittest.main()
