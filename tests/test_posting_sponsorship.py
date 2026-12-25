"""Tests for posting-level sponsorship refusal detection.

The company-level H-1B signal answers "has this employer ever sponsored".
The posting answers "does THIS role sponsor". They can contradict, and when
they do the posting wins -- so this check runs before ranking, deterministically
and for free, rather than being left to the model to notice.
"""

from __future__ import annotations

import unittest

from profiles import use_profile

from jobbot.personal import filter_rows, posting_excludes_sponsorship


class TestDetectsRefusal(unittest.TestCase):
    CASES = [
        "This role is not eligible for immigration sponsorship.",
        "We are unable to provide visa sponsorship for this position.",
        "Candidates must be authorized to work without sponsorship now or in the future.",
        "We will not sponsor applicants for work visas.",
        "No visa sponsorship is available for this role.",
        "Sponsorship is not available.",
        "We are not able to offer visa sponsorship at this time.",
        # Found live on an Indeed-surfaced Atlassian posting, 2026-09-21. Every
        # alternative above requires the negation next to offer/provide/sponsor;
        # this phrasing inverts the order and used to pass the filter.
        "This position is not eligible for F1 and J1 students. "
        "It is not available for any work sponsorship.",
        "It is not available for any work sponsorship.",
        "This role is not open to candidates requiring sponsorship.",
        "We are not open to applicants needing visa sponsorship.",
        # A visa-class exclusion is a sponsorship refusal for a candidate on a
        # student visa (the intl_student fixture is F-1), even with no
        # "sponsorship" word.
        "This position is not eligible for F-1 students.",
        "F-1 and J-1 visa holders are not eligible.",
    ]

    def test_each_refusal_is_detected(self):
        for text in self.CASES:
            with self.subTest(text=text[:45]):
                self.assertIsNotNone(posting_excludes_sponsorship(text))

    def test_detected_across_html_markup(self):
        # Phrases straddle tags in real ATS payloads; tags must be stripped first.
        html_text = "<li>This role is <strong>not eligible for immigration sponsorship</strong>.</li>"
        self.assertIsNotNone(posting_excludes_sponsorship(html_text))

    def test_returns_the_matched_phrase(self):
        got = posting_excludes_sponsorship("This role is not eligible for immigration sponsorship.")
        self.assertIn("sponsorship", got.lower())


class TestDoesNotFalsePositive(unittest.TestCase):
    """A false positive silently discards a job the candidate could have taken,
    so the negation and the sponsorship term must co-occur."""

    CASES = [
        "We sponsor visas for qualified candidates.",
        "Visa sponsorship is available for this role.",
        "We are happy to provide immigration sponsorship.",
        "Do you require sponsorship now or in the future?",
        "This role is eligible for our employee referral bonus.",
        "We offer visa sponsorship and relocation assistance.",
        # The 2026-09-21 F-1 alternatives must not invert into a false positive:
        # dropping a job that explicitly WELCOMES F-1 candidates would be the
        # most expensive possible failure of this filter.
        "F-1 students are eligible to apply.",
        "We welcome F-1 and J-1 candidates.",
        "Sponsorship available for exceptional candidates.",
        "This team sponsors H-1B and green cards.",
        "",
    ]

    def test_none_are_treated_as_refusals(self):
        for text in self.CASES:
            with self.subTest(text=text[:45]):
                self.assertIsNone(posting_excludes_sponsorship(text))


@use_profile("intl_student")  # needs US sponsorship: refusals drop
class TestFilterRowsDropsRefusals(unittest.TestCase):
    def _row(self, description: str) -> dict:
        return {
            "company": "Example Corp",
            "title": "Software Engineer Intern",
            "role_domain": "SWE",
            "description": description,
        }

    def test_refusing_posting_is_dropped(self):
        rows = [self._row("This role is not eligible for immigration sponsorship.")]
        self.assertEqual(filter_rows(rows), [])

    def test_ordinary_posting_survives(self):
        rows = [self._row("Great team, Python and distributed systems.")]
        self.assertEqual(len(filter_rows(rows)), 1)

    def test_refusal_overrides_a_strong_company_signal(self):
        # The case that motivated this: an employer with real H-1B filing
        # history whose specific posting excludes sponsorship.
        rows = [
            self._row("This role is not eligible for immigration sponsorship."),
            self._row("Backend internship, Summer 2027."),
        ]
        kept = filter_rows(rows)
        self.assertEqual(len(kept), 1)
        self.assertIn("Backend", kept[0]["title"] + kept[0]["description"])

    def test_missing_description_does_not_drop(self):
        row = {"company": "X", "title": "SWE Intern", "role_domain": "SWE"}
        self.assertEqual(len(filter_rows([row])), 1)


class TestFilterRowsCitizenKeepsRefusals(unittest.TestCase):
    """The example needs no sponsorship: the same refusal does not drop."""

    def test_refusing_posting_is_kept(self):
        row = {"company": "Example Corp", "title": "Software Engineer Intern", "role_domain": "SWE",
               "description": "This role is not eligible for immigration sponsorship."}
        self.assertEqual(len(filter_rows([row])), 1)


if __name__ == "__main__":
    unittest.main()
