"""Unit tests for the keyword classifier — precedence is the whole point."""

from __future__ import annotations

import unittest

from jobbot.classifier import classify, detect_role_domain, detect_job_type, is_us_location
from jobbot.models import (
    ROLE_AI,
    ROLE_CYBERSECURITY,
    ROLE_DSAE,
    ROLE_HARDWARE,
    ROLE_OTHER,
    ROLE_PM,
    ROLE_QUANT,
    ROLE_SWE,
    JOB_TYPE_INTERNSHIP,
    JOB_TYPE_NEWGRAD,
)


class TestJobType(unittest.TestCase):
    def test_internship_from_title(self):
        self.assertEqual(detect_job_type("Software Engineer Intern", ""), JOB_TYPE_INTERNSHIP)

    def test_coop_variants(self):
        self.assertEqual(detect_job_type("Data Co-op", ""), JOB_TYPE_INTERNSHIP)

    def test_newgrad(self):
        self.assertEqual(detect_job_type("Software Engineer, New Grad", ""), JOB_TYPE_NEWGRAD)

    def test_intern_from_ashby_employment_type(self):
        self.assertEqual(detect_job_type("Software Engineer", "", "Intern"), JOB_TYPE_INTERNSHIP)
        self.assertEqual(detect_job_type("Backend Engineer", "", "Internship"), JOB_TYPE_INTERNSHIP)

    def test_matched_in_description_only_is_not_enough(self):
        self.assertIsNone(
            detect_job_type("Software Engineer", "This is a summer 2026 internship program.")
        )

    def test_neither_matches_is_dropped(self):
        self.assertIsNone(detect_job_type("Senior Staff Software Engineer", "10+ years experience"))


class TestRoleDomainPrecedence(unittest.TestCase):
    def test_pm_beats_quant_in_description(self):
        self.assertEqual(
            detect_role_domain(
                "Product Management Intern (Fall 2026)",
                "quantitative metrics and trading desk exposure",
            ),
            ROLE_PM,
        )

    def test_fde_is_swe(self):
        self.assertEqual(detect_role_domain("Forward Deployed Software Engineer", ""), ROLE_SWE)

    def test_quant_developer_is_quant_not_swe(self):
        self.assertEqual(detect_role_domain("Quant Developer", ""), ROLE_QUANT)

    def test_research_scientist_is_ai(self):
        self.assertEqual(detect_role_domain("Research Scientist", ""), ROLE_AI)

    def test_ml_engineer_is_ai_not_swe(self):
        self.assertEqual(detect_role_domain("Machine Learning Engineer", ""), ROLE_AI)

    def test_data_scientist_is_dsae(self):
        self.assertEqual(detect_role_domain("Data Scientist", ""), ROLE_DSAE)

    def test_data_analyst_is_dsae(self):
        self.assertEqual(detect_role_domain("Data Analyst", ""), ROLE_DSAE)

    def test_software_engineer_newgrad_is_swe(self):
        self.assertEqual(detect_role_domain("Software Engineer, New Grad", ""), ROLE_SWE)

    def test_cybersecurity_is_kept(self):
        self.assertEqual(detect_role_domain("Security Engineer Intern", ""), ROLE_CYBERSECURITY)

    def test_junk_titles_dropped(self):
        junk = (
            "China Subject Matter Expert Intern",
            "2026 Early Career Manufacturing Engineer",
            "Manufacturing Technician Co-op",
            "Flight Test Operations Pilot Intern - Fall 2026",
            "Supply Chain Analyst Intern",
            "Warehouse Associate Intern",
        )
        for title in junk:
            self.assertIsNone(classify(f"{title}", ""), title)

    def test_strict_drops_other(self):
        self.assertIsNone(classify("Program Coordinator Intern", ""))

    def test_description_only_dropped_in_strict_mode(self):
        self.assertIsNone(
            classify("New Grad Associate", "You will build machine learning pipelines.")
        )


class TestExcludedDrop(unittest.TestCase):
    def test_bioinformatics_role_dropped(self):
        self.assertIsNone(classify("Bioinformatics Intern", ""))

    def test_cybersecurity_role_kept(self):
        c = classify("Security Engineer Intern", "")
        assert c is not None
        self.assertEqual(c.role_domain, ROLE_CYBERSECURITY)


class TestClassifyDrop(unittest.TestCase):
    def test_recruiting_and_sales_titles_dropped(self):
        boilerplate = "Summer 2026 internship program for university students."
        for title in (
            "Future Opportunities: Early Career Sales Talent",
            "Privacy & Civil Liberties Engineer - New Grad",
            "Technical Support Engineer Intern (Fall 2026)",
            "Deployment Strategist, New Grad - Intel, US Government",
        ):
            self.assertIsNone(classify(title, boilerplate), title)

    def test_valid_intern_roles_kept(self):
        c = classify("Forward Deployed Software Engineer, Internship - Commercial", "")
        assert c is not None
        self.assertEqual(c.role_domain, ROLE_SWE)


class TestUsLocation(unittest.TestCase):
    def test_us_state_suffix(self):
        self.assertTrue(is_us_location("San Francisco, CA"))

    def test_non_us_dropped(self):
        self.assertFalse(is_us_location("London, United Kingdom"))

    def test_us_city_only_kept(self):
        # City-only, no state suffix — allowlist gazetteer keeps it.
        self.assertTrue(is_us_location("Austin"))
        self.assertTrue(is_us_location("New York"))

    def test_us_state_name_kept(self):
        self.assertTrue(is_us_location("Remote - Texas"))

    def test_foreign_city_only_dropped(self):
        # These leaked under the old denylist whenever they weren't enumerated.
        self.assertFalse(is_us_location("Paris"))
        self.assertFalse(is_us_location("Ho Chi Minh, Vietnam"))
        self.assertFalse(is_us_location("Bengaluru"))
        self.assertFalse(is_us_location("Porto"))

    def test_country_veto_beats_ambiguous_city(self):
        self.assertFalse(is_us_location("Ontario, Canada"))
        self.assertTrue(is_us_location("Ontario, CA"))  # US state suffix wins

    def test_us_suffix_beats_lookalike_city(self):
        self.assertTrue(is_us_location("Athens, GA"))
        self.assertTrue(is_us_location("Paris, TX"))

    def test_workplace_token_and_empty_kept(self):
        self.assertTrue(is_us_location("Remote"))
        self.assertTrue(is_us_location(""))
        self.assertTrue(is_us_location("Remote, US"))
        self.assertFalse(is_us_location("Remote - Canada"))


if __name__ == "__main__":
    unittest.main()
