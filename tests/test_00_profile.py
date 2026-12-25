"""Every test runs on the fictional example profile, never a real one.

`jobbot.profile` already falls back to profile.example/ under a test runner;
this pins it explicitly for the whole run (discovery imports this module
first) and checks the example stays complete and fictional. Tests that need
another situation switch to a fixture under tests/fixtures/profiles/
(tests/profiles.py); those are checked here too.
"""
import os
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["PROFILE_DIR"] = str(ROOT / "profile.example")

from jobbot import profile  # noqa: E402

profile.reload()

from profiles import fixture_names, use_profile  # noqa: E402


def _problems_but_resumes() -> list[str]:
    """profile.problems() without the missing resume PDFs (no profile here ships any)."""
    return [p for p in profile.problems() if ".resume_pdf " not in p]


class TestExampleProfile(unittest.TestCase):
    def test_runs_on_the_example(self):
        self.assertTrue(profile.is_example())
        self.assertEqual(profile.full_name(), "Alex Jordan Rivera")

    def test_every_country_has_work_authorization(self):
        for cc in profile.countries():
            profile.work_auth(cc)

    def test_every_apply_profile_is_defined(self):
        for name in profile.apply_profiles():
            self.assertIn("expected_graduation", profile.application_profile(name))

    def test_example_addresses_are_reserved_domains(self):
        for e in profile.emails():
            self.assertRegex(e, r"@example\.(com|edu)$")

    def test_the_example_is_a_plain_us_new_grad(self):
        self.assertEqual(list(profile.countries()), ["US"])
        wa = profile.work_auth("US")
        self.assertTrue(wa["citizen"])
        self.assertFalse(profile.needs_sponsorship("US"))
        self.assertFalse(profile.education().get("major_second"))
        self.assertEqual(set(profile.apply_profiles()), {"full_time", "internship"})
        grads = {s["expected_graduation"] for s in profile.application_profiles().values()}
        self.assertEqual(len(grads), 1, grads)   # one graduation date, stated by every profile

    def test_the_example_is_complete(self):
        self.assertEqual(_problems_but_resumes(), [])
        self.assertEqual(profile.education_start(), ("August", "2024"))


class TestFixtures(unittest.TestCase):
    def test_every_fixture_is_complete_and_fictional(self):
        self.assertEqual(fixture_names(), ["intl_student", "two_countries", "two_graduation_dates"])
        for name in fixture_names():
            with self.subTest(name), use_profile(name):
                self.assertFalse(profile.is_example())
                self.assertEqual(_problems_but_resumes(), [])
                for e in profile.emails():
                    self.assertRegex(e, r"@example\.(com|edu)$")

    def test_a_switch_is_undone(self):
        with use_profile("two_countries"):
            self.assertIn("UK", profile.countries())
        self.assertTrue(profile.is_example())
        self.assertEqual(list(profile.countries()), ["US"])


class TestProfileCheck(unittest.TestCase):
    def test_a_missing_degree_start_is_flagged(self):
        with use_profile("example", answers={"education.start_month": "", "education.start_year": ""}):
            found = profile.problems()
        self.assertIn("answers.yml: education.start_month is empty", found)
        self.assertIn("answers.yml: education.start_year is empty", found)

    def test_a_degree_start_that_is_no_date_is_flagged(self):
        with use_profile("example", answers={"education.start_month": "Autumnish",
                                             "education.start_year": "23"}):
            found = " | ".join(profile.problems())
        self.assertIn("education.start_month 'Autumnish' is not a month", found)
        self.assertIn("education.start_year '23' is not a year", found)

    def test_a_start_after_the_graduation_is_flagged(self):
        with use_profile("example", answers={"education.start_year": "2030"}):
            found = profile.problems()
        self.assertTrue(any("is before education.start_year (2030)" in p for p in found), found)

    def test_main_reports_problems(self):
        import contextlib
        import io
        with use_profile("example", answers={"education.start_year": ""}), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = profile.main(["check"])
        self.assertEqual(code, 1)
        self.assertIn("education.start_year is empty", out.getvalue())


if __name__ == "__main__":
    unittest.main()
