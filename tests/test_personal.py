"""Tests for the personal-candidate policy layer (jobbot.personal).

Offline, no network: `sponsorship.lookup_company` and the optional
`jobbot.h1b` module are patched/mocked directly.
"""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from profiles import use_profile

from jobbot import personal, personal_config
from jobbot.models import SPONSOR_CITIZENSHIP, SPONSOR_H1B, SPONSOR_UNKNOWN, SPONSOR_UNLIKELY


class TestSponsorshipVerdict(unittest.TestCase):
    """The sponsorship policy table (see jobbot/personal.py docstring)."""

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_CITIZENSHIP)
    def test_company_citizenship_label_keeps_but_warns(self, _mock):
        # 2026-09-22: only the posting can eliminate a job. A company label is
        # a warning for the applying agent, not a drop.
        verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "low")
        self.assertIn("READ THE POSTING", verdict["reason"])
        self.assertIn("citizenship", verdict["reason"].lower())

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_UNLIKELY)
    def test_company_unlikely_label_keeps_but_warns(self, _mock):
        verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "low")
        self.assertIn("READ THE POSTING", verdict["reason"])

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_H1B)
    def test_h1b_keeps_high_confidence(self, _mock):
        verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "high")

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_UNKNOWN)
    def test_unknown_never_drops_no_h1b_module(self, _mock):
        """With no jobbot.h1b module available (the common case today), unknown
        sponsorship must still be KEPT — only confidence drops to low."""
        with patch("jobbot.personal._h1b", None):
            verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "low")

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_UNKNOWN)
    def test_unknown_with_h1b_filings_is_high_confidence(self, _mock):
        fake_h1b = Mock()
        fake_h1b.lookup_company.return_value = {
            "sponsors": True,
            "filings": 42,
            "last_fy": 2024,
            "matched_name": "SomeCorp Inc.",
        }
        with patch("jobbot.personal._h1b", fake_h1b):
            verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "high")
        self.assertIn("42", verdict["reason"])

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_UNKNOWN)
    def test_unknown_with_no_h1b_filings_is_low_confidence(self, _mock):
        fake_h1b = Mock()
        fake_h1b.lookup_company.return_value = {
            "sponsors": False,
            "filings": 0,
            "last_fy": None,
            "matched_name": None,
        }
        with patch("jobbot.personal._h1b", fake_h1b):
            verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "low")

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_UNKNOWN)
    def test_unknown_h1b_lookup_raises_degrades_gracefully(self, _mock):
        """If the h1b module errors at runtime (e.g. network/data issue), the
        policy must not raise — it degrades to 'no evidence' -> low confidence."""
        fake_h1b = Mock()
        fake_h1b.lookup_company.side_effect = RuntimeError("boom")
        with patch("jobbot.personal._h1b", fake_h1b):
            verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "low")

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_UNKNOWN)
    def test_unknown_h1b_lookup_returns_bad_type_degrades_gracefully(self, _mock):
        fake_h1b = Mock()
        fake_h1b.lookup_company.return_value = None  # not a dict
        with patch("jobbot.personal._h1b", fake_h1b):
            verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")
        self.assertEqual(verdict["confidence"], "low")

    @patch("jobbot.personal.sponsorship.lookup_company", return_value="some_unexpected_value")
    def test_unrecognized_sponsorship_value_treated_as_unknown(self, _mock):
        """Any value other than the four SPONSOR_* constants should fall back to
        the unknown-sponsorship (keep, confidence-from-evidence) behavior rather
        than raising or silently dropping."""
        with patch("jobbot.personal._h1b", None):
            verdict = personal.sponsorship_verdict("SomeCorp")
        self.assertEqual(verdict["decision"], "keep")


def _row(company="Acme", role_domain="SWE", job_type="newgrad", **extra) -> dict:
    row = {
        "job_id": f"gh-{company}-1",
        "source": "greenhouse",
        "title": f"{role_domain} New Grad",
        "company": company,
        "apply_url": "https://example.com/job/1",
        "location": "San Francisco, CA",
        "role_domain": role_domain,
        "job_type": job_type,
        "date_posted": "2026-01-01T00:00:00+00:00",
        "sponsorship": "",
    }
    row.update(extra)
    return row


@use_profile("intl_student")  # needs US sponsorship, so the sponsorship screen runs
class TestFilterRows(unittest.TestCase):
    def setUp(self):
        # Freeze the tuning surface for deterministic tests regardless of env.
        self._orig_targets = personal_config.TARGET_ROLE_DOMAINS
        self._orig_cap = personal_config.MAX_APPLICATIONS_PER_RUN
        self._orig_threshold = personal_config.SCORE_THRESHOLD
        personal_config.TARGET_ROLE_DOMAINS = ["AI", "DSAE", "SWE", "Quant"]
        personal_config.MAX_APPLICATIONS_PER_RUN = 25
        personal_config.SCORE_THRESHOLD = 50.0

    def tearDown(self):
        personal_config.TARGET_ROLE_DOMAINS = self._orig_targets
        personal_config.MAX_APPLICATIONS_PER_RUN = self._orig_cap
        personal_config.SCORE_THRESHOLD = self._orig_threshold

    @patch("jobbot.personal.sponsorship.lookup_company")
    def test_company_labels_never_drop_only_the_posting_does(self, mock_lookup):
        mock_lookup.side_effect = lambda company: {
            "CitizenCo": SPONSOR_CITIZENSHIP,
            "UnlikelyCo": SPONSOR_UNLIKELY,
            "UnknownCo": SPONSOR_UNKNOWN,
            "H1BCo": SPONSOR_H1B,
            "PostingSaysNo": SPONSOR_H1B,
            "PostingSaysCitizen": SPONSOR_H1B,
        }[company]

        rows = [
            _row(company="CitizenCo"),
            _row(company="UnlikelyCo"),
            _row(company="UnknownCo"),
            _row(company="H1BCo"),
            dict(_row(company="PostingSaysNo"),
                 description="This role is not eligible for visa sponsorship."),
            dict(_row(company="PostingSaysCitizen"),
                 description="Applicants must be a U.S. citizen due to ITAR."),
        ]
        with patch("jobbot.personal._h1b", None):
            kept = personal.filter_rows(rows)

        kept_companies = {r["company"] for r in kept}
        self.assertEqual(kept_companies, {"CitizenCo", "UnlikelyCo", "UnknownCo", "H1BCo"})

        for row in kept:
            self.assertIn("sponsorship_decision", row)
            self.assertIn("sponsorship_confidence", row)
            self.assertIn("sponsorship_reason", row)
            self.assertEqual(row["sponsorship_decision"], "keep")

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_H1B)
    def test_role_domain_outside_targets_is_dropped(self, _mock):
        rows = [_row(company="Acme", role_domain="PM")]
        kept = personal.filter_rows(rows)
        self.assertEqual(kept, [])

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_H1B)
    def test_role_domain_inside_targets_is_kept(self, _mock):
        rows = [_row(company="Acme", role_domain="AI")]
        kept = personal.filter_rows(rows)
        self.assertEqual(len(kept), 1)

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_H1B)
    def test_does_not_mutate_input_rows(self, _mock):
        row = _row(company="Acme")
        rows = [row]
        personal.filter_rows(rows)
        self.assertNotIn("sponsorship_decision", row)

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_H1B)
    def test_max_applications_per_run_cap_enforced(self, _mock):
        personal_config.MAX_APPLICATIONS_PER_RUN = 2
        rows = [_row(company=f"Co{i}") for i in range(5)]
        kept = personal.filter_rows(rows)
        self.assertEqual(len(kept), 2)

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_H1B)
    def test_score_threshold_filters_when_present(self, _mock):
        rows = [
            _row(company="LowScore", score=10),
            _row(company="HighScore", score=90),
        ]
        kept = personal.filter_rows(rows)
        kept_companies = {r["company"] for r in kept}
        self.assertEqual(kept_companies, {"HighScore"})

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_H1B)
    def test_no_score_field_is_not_filtered_by_threshold(self, _mock):
        rows = [_row(company="NoScore")]
        kept = personal.filter_rows(rows)
        self.assertEqual(len(kept), 1)

    def test_empty_rows_returns_empty(self):
        self.assertEqual(personal.filter_rows([]), [])


class TestFilterRowsCitizen(unittest.TestCase):
    """The example is a U.S. citizen: a refusal to sponsor or a citizenship
    requirement does not concern them; a clearance they lack still drops."""

    def setUp(self):
        for name, value in (("TARGET_ROLE_DOMAINS", ["AI", "DSAE", "SWE", "Quant"]),
                            ("MAX_APPLICATIONS_PER_RUN", 25), ("SCORE_THRESHOLD", 50.0)):
            p = patch.object(personal_config, name, value)
            p.start()
            self.addCleanup(p.stop)

    @patch("jobbot.personal.sponsorship.lookup_company", return_value=SPONSOR_CITIZENSHIP)
    def test_only_what_a_citizen_cannot_meet_drops(self, mock_lookup):
        rows = [
            dict(_row(company="PostingSaysNo"), description="This role is not eligible for visa sponsorship."),
            dict(_row(company="PostingSaysCitizen"), description="Applicants must be a U.S. citizen due to ITAR."),
            dict(_row(company="PostingSaysClearance"), description="Active Secret clearance required."),
        ]
        kept = personal.filter_rows(rows)
        self.assertEqual({r["company"] for r in kept}, {"PostingSaysNo", "PostingSaysCitizen"})
        mock_lookup.assert_not_called()  # company sponsorship labels are irrelevant to a citizen
        for row in kept:
            self.assertEqual(row["sponsorship_reason"], "US role: no sponsorship needed")


if __name__ == "__main__":
    unittest.main()


class TestPostingRequiresCitizenship(unittest.TestCase):
    def test_requirements_match(self):
        for text in [
            "Candidates must be a U.S. citizen.",
            "US citizenship is required for this position.",
            "This role requires U.S. citizenship.",
            "Must be a U.S. person as defined by ITAR.",
            "Active Secret clearance required.",
            "TS/SCI clearance required",
            "Must be able to obtain and maintain a security clearance.",
            "Open to U.S. citizens only.",
            # Bulleted requirement lists, with no "must" (Booz Allen, 30 rows
            # on the 2026-10-04 run, each spending a worker attempt).
            "You Have: Ability to obtain a Secret clearance",
            "Ability to obtain a Secret clearance and maintain eligibility",
            "Able to obtain a TS/SCI clearance",
            "Ability to obtain a US government security clearance",
            # Two clearance-type tokens in a row ("Secret security clearance")
            # broke a single-token group in both obtain-branches.
            "Eligible to obtain and maintain an active U.S. Secret security clearance",
            "Must be able to obtain an active U.S. Secret security clearance",
        ]:
            self.assertIsNotNone(personal.posting_requires_citizenship(text), text)

    def test_non_requirements_do_not_match(self):
        for text in [
            "Security clearance preferred but not required.",
            "We welcome U.S. citizens and visa holders alike.",
            "We sponsor H-1B visas.",
            "Experience with clearance systems for trading is a plus.",
            # "to obtain" is what makes it a requirement; these lack it.
            "Ability to work with cleared teams is a plus.",
            "Clearance sponsorship available for the right candidate.",
            "Clearance: not required. An active or previous clearance is a plus.",
            "Security Clearance Type: None/Not Required",
            "",
        ]:
            self.assertIsNone(personal.posting_requires_citizenship(text), text)
