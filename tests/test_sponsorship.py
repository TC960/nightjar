"""Tests for sponsorship lookup (Simplify + ambicuity)."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from jobbot.sponsorship import _from_ambicuity, _from_simplify, _merge, lookup_company


class TestSponsorshipMerge(unittest.TestCase):
    def test_simplify_positive_wins(self):
        listings = [
            {"company_name": "Acme Corp", "sponsorship": "Does Not Offer Sponsorship"},
            {"company_name": "Acme Corp", "sponsorship": "Offers Sponsorship"},
        ]
        m = _from_simplify(listings)
        self.assertEqual(m["acme corp"], "H1B")

    def test_ambicuity_false_flag_is_not_a_sponsor_signal(self):
        # Used to assert "H1B". `no_sponsorship: false` is the feed's default
        # on every row, so reading it as "sponsors" labelled SpaceX, Anduril
        # and Boeing H1B (2026-09-22).
        data = {
            "jobs": [
                {
                    "company": "Palantir",
                    "flags": {"no_sponsorship": False, "us_citizenship_required": False},
                }
            ]
        }
        m = _from_ambicuity(data)
        self.assertNotIn("palantir", m)

    def test_merge_prefers_higher_priority(self):
        merged = _merge({"palantir": "unlikely"}, {"palantir": "H1B"})
        self.assertEqual(merged["palantir"], "H1B")

    @patch("jobbot.sponsorship._ensure_loaded")
    def test_lookup_company(self, mock_load):
        mock_load.return_value = {"palantir": "H1B", "stripe": "H1B"}
        self.assertEqual(lookup_company("Palantir"), "H1B")


if __name__ == "__main__":
    unittest.main()


class TestAmbicuityFlags(unittest.TestCase):
    """2026-09-22: `no_sponsorship: false` was read as "sponsors H-1B"."""

    def _feed(self, *rows):
        return {"jobs": [{"company": c, "flags": f} for c, f in rows]}

    def test_citizenship_flag_survives(self):
        out = _from_ambicuity(self._feed(
            ("Anduril", {"no_sponsorship": False, "us_citizenship_required": True}),
            ("Anduril", {"no_sponsorship": False, "us_citizenship_required": False})))
        self.assertEqual(out["anduril"], "citizenship_required")

    def test_simplify_citizenship_no_longer_overridden(self):
        amb = _from_ambicuity(self._feed(("Boeing", {"no_sponsorship": False})))
        sim = _from_simplify(
            [{"company_name": "Boeing", "sponsorship": "U.S. Citizenship is Required"}])
        self.assertEqual(_merge(amb, sim)["boeing"], "citizenship_required")
