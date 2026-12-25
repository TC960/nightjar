"""Per-country discovery: which countries a job may come from, and what each
country's rows need, all read from the profile (search.yml `countries`,
answers.yml `work_authorization`).

The example profile applies in the US only, as a citizen. The per-country
cases run on the `two_countries` fixture (tests/profiles.py): in the US it
targets new-grad roles and internships and needs no sponsorship; in the UK it
targets new-grad roles only and needs a sponsored visa. A row from a country
where no sponsorship is needed must not be dropped for "we cannot sponsor";
a row from a country where it is needed still is. The `intl_student` fixture
covers a US-only applicant who needs US sponsorship.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from profiles import use_profile

from jobbot import config, personal, personal_config, profile, ranker, run_personal, workday_source
from jobbot.classifier import Classification, classify, is_uk_location, job_country, should_drop_title

US_ONLY = {"US": {"job_types": ["newgrad", "internship"], "role_domains": ["SWE"]}}
UK_ONLY = {"UK": {"job_types": ["newgrad"], "role_domains": ["SWE", "AI", "DSAE"]}}
LOCATION = {"US": "Seattle, WA", "UK": "London, UK"}


class _UKOn(unittest.TestCase):
    def setUp(self):
        p = patch.object(config, "GEO_INCLUDE_UK", True)
        p.start()
        self.addCleanup(p.stop)


class TestIncludeUK(unittest.TestCase):
    def test_follows_the_profile(self):
        with patch.object(config, "GEO_INCLUDE_UK", None):
            self.assertEqual(config.include_uk(), "UK" in profile.countries())
            with patch.object(profile, "countries", return_value=US_ONLY):
                self.assertFalse(config.include_uk())
            with patch.object(profile, "countries", return_value=UK_ONLY):
                self.assertTrue(config.include_uk())

    def test_env_override_wins(self):
        with patch.object(config, "GEO_INCLUDE_UK", False), \
                patch.object(profile, "countries", return_value=UK_ONLY):
            self.assertFalse(config.include_uk())
        with patch.object(config, "GEO_INCLUDE_UK", True), \
                patch.object(profile, "countries", return_value=US_ONLY):
            self.assertTrue(config.include_uk())


class TestJobCountry(_UKOn):
    def test_uk_locations(self):
        for loc in ("London, United Kingdom", "London", "London, England", "Cambridge, UK",
                    "Edinburgh, Scotland", "Manchester", "Remote - UK", "UK", "London; Remote (UK)"):
            self.assertEqual(job_country("Software Engineer", loc), "UK", loc)

    def test_us_cities_sharing_a_uk_name_stay_us(self):
        for loc in ("Cambridge, MA", "Birmingham, AL", "Manchester, NH", "Reading, PA",
                    "New London, CT", "London, KY", "Cambridge, Massachusetts", "New York",
                    "San Francisco, CA", "Austin"):
            self.assertEqual(job_country("Software Engineer", loc), "US", loc)

    def test_uk_city_names_elsewhere_are_not_uk(self):
        for loc in ("London, ON", "London, Ontario, Canada", "Sydney, New South Wales",
                    "Perth, Australia", "Berlin, Germany", "Remote - Europe"):
            self.assertIsNone(job_country("Software Engineer", loc), loc)

    def test_title_decides_when_location_says_nothing(self):
        self.assertEqual(job_country("Software Engineer (UK)", "Remote"), "UK")
        self.assertEqual(job_country("Graduate Data Scientist - London", ""), "UK")
        self.assertEqual(job_country("Software Engineer", "Remote"), "US")
        self.assertEqual(job_country("Software Engineer", ""), "US")

    def test_uk_title_with_a_us_location_stays_dropped(self):
        self.assertIsNone(job_country("Software Engineer, UK", "Austin, TX"))

    def test_uk_title_is_no_longer_a_hard_drop(self):
        self.assertFalse(should_drop_title("Software Engineer, UK"))
        self.assertTrue(should_drop_title("Software Engineer, EMEA"))

    def test_off_is_the_us_only_gate(self):
        with patch.object(config, "GEO_INCLUDE_UK", False):
            self.assertIsNone(job_country("Software Engineer", "London, United Kingdom"))
            self.assertEqual(job_country("Software Engineer (UK)", "Remote"), "US")
            self.assertTrue(should_drop_title("Software Engineer, UK"))
            self.assertFalse(is_uk_location("London") and config.include_uk())


class TestRegionOf(_UKOn):
    def _c(self, job_type="newgrad", domain="SWE"):
        return Classification(job_type=job_type, role_domain=domain, needs_review=False)

    def _region(self, cc, job_type="newgrad", domain="SWE"):
        job = {"title": "Software Engineer", "location": LOCATION[cc]}
        return run_personal.region_of(job, self._c(job_type, domain))

    def test_every_country_keeps_only_its_job_types_and_domains(self):
        countries = profile.countries()
        self.assertTrue(countries)
        for cc in LOCATION:
            spec = countries.get(cc, {"job_types": [], "role_domains": []})
            for job_type in ("newgrad", "internship"):
                for domain in ("SWE", "AI", "DSAE", "Quant", "PM", "Hardware", "other"):
                    wanted = cc in countries and job_type in spec["job_types"] and (
                        not spec["role_domains"] or domain in spec["role_domains"])
                    self.assertEqual(self._region(cc, job_type, domain), cc if wanted else None,
                                     (cc, job_type, domain))

    def test_example_profile(self):
        for domain in ("SWE", "AI", "DSAE"):
            self.assertEqual(self._region("US", domain=domain), "US", domain)
            self.assertEqual(self._region("US", "internship", domain), "US", domain)
            self.assertIsNone(self._region("UK", domain=domain), domain)  # not a country of the example
        self.assertIsNone(self._region("US", "internship", "Quant"))      # outside the US domains


@use_profile("two_countries")
class TestRegionOfTwoCountries(TestRegionOf):
    def test_example_profile(self):
        for domain in ("SWE", "AI", "DSAE"):
            self.assertEqual(self._region("UK", domain=domain), "UK", domain)
            self.assertEqual(self._region("US", domain=domain), "US", domain)
            self.assertEqual(self._region("US", "internship", domain), "US", domain)
        self.assertIsNone(self._region("UK", "internship"))           # UK: new-grad only
        self.assertIsNone(self._region("US", "internship", "Quant"))  # outside the US domains

    def test_a_country_not_in_the_profile_is_dropped(self):
        with patch.object(profile, "countries", return_value=UK_ONLY):
            self.assertIsNone(self._region("US"))
            self.assertEqual(self._region("UK"), "UK")
        with patch.object(profile, "countries", return_value=US_ONLY):
            self.assertIsNone(self._region("UK"))
            self.assertEqual(self._region("US", "internship"), "US")
            self.assertIsNone(self._region("US", domain="AI"))

    def test_uk_new_grad_titles_classify_as_new_grad(self):
        for title in ("Graduate Software Engineer", "Graduate Data Scientist",
                      "2027 Graduate Programme - Software Engineer", "Graduate Machine Learning Engineer"):
            c = classify(title, "Join our London team as a software engineer.", "Monzo")
            self.assertIsNotNone(c, title)
            self.assertEqual(c.job_type, "newgrad", title)
        self.assertIsNone(classify("Graduate Research Assistant", "", "Some University"))


def _row(country="UK", description="", **extra):
    return dict({
        "job_id": "gh-acme-1", "source": "greenhouse", "title": "Software Engineer, New Grad",
        "company": "Acme", "apply_url": "https://example.com/job/1",
        "location": "London, UK" if country == "UK" else "San Francisco, CA",
        "role_domain": "SWE", "job_type": "newgrad", "country": country,
        "description": description,
    }, **extra)


class _Screen(unittest.TestCase):
    def setUp(self):
        for name, value in (("TARGET_ROLE_DOMAINS", ["AI", "DSAE", "SWE", "Quant"]),
                            ("MAX_APPLICATIONS_PER_RUN", 25), ("SCORE_THRESHOLD", 50.0)):
            p = patch.object(personal_config, name, value)
            p.start()
            self.addCleanup(p.stop)


@use_profile("two_countries")
class TestSponsorshipScreen(_Screen):
    def test_fixture_preconditions(self):
        self.assertFalse(profile.needs_sponsorship("US"))
        self.assertTrue(profile.needs_sponsorship("UK"))

    def test_no_sponsorship_country_survives_a_refusal_to_sponsor(self):
        text = "We are unable to sponsor visas. You must be authorized to work in the US."
        with patch("jobbot.personal.sponsorship.lookup_company") as lookup:
            out = personal.filter_rows([_row("US", text)])
        lookup.assert_not_called()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["sponsorship_reason"], "US role: no sponsorship needed")
        self.assertEqual(out[0]["sponsorship_confidence"], "high")

    def test_no_sponsorship_country_still_drops_on_a_required_clearance(self):
        self.assertFalse(profile.work_auth("US").get("security_clearance"))
        out = personal.filter_rows([_row("US", "Active security clearance is required.")])
        self.assertEqual(out, [])

    def test_sponsorship_country_drops_on_a_refusal(self):
        text = "We are unable to sponsor visas. You must have the right to work in the UK."
        out = personal.filter_rows([_row("UK", text)])
        self.assertEqual(out, [])

    def test_sponsorship_country_keeps_a_posting_that_does_not_refuse(self):
        with patch("jobbot.personal.sponsorship.lookup_company") as lookup:
            out = personal.filter_rows([_row("UK", "Graduate software engineer, London.")])
        lookup.assert_not_called()  # the company datasets are about US sponsorship
        self.assertEqual(len(out), 1)
        self.assertIn("READ THE POSTING", out[0]["sponsorship_reason"])

    def test_a_profile_that_needs_no_us_sponsorship_skips_the_us_screen(self):
        with patch.object(profile, "needs_sponsorship", return_value=False), \
                patch("jobbot.personal.sponsorship.lookup_company") as lookup:
            out = personal.filter_rows([_row("US", "This role is not eligible for visa sponsorship.")])
        lookup.assert_not_called()
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["sponsorship_reason"], "US role: no sponsorship needed")

    def test_a_country_not_in_the_profile_is_dropped(self):
        with patch.object(profile, "countries", return_value=US_ONLY):
            self.assertEqual(personal.filter_rows([_row("UK")]), [])


@use_profile("intl_student")
class TestSponsorshipScreenUSStudentVisa(_Screen):
    def test_sponsorship_country_drops_on_a_refusal(self):
        self.assertTrue(profile.needs_sponsorship("US"))
        out = personal.filter_rows([_row("US", "This role is not eligible for visa sponsorship.")])
        self.assertEqual(out, [])

    def test_a_student_visa_exclusion_is_a_refusal(self):
        out = personal.filter_rows([_row("US", "This position is not eligible for F-1 students.")])
        self.assertEqual(out, [])

    def test_a_uk_row_is_dropped(self):
        self.assertEqual(personal.filter_rows([_row("UK")]), [])


class TestSponsorshipScreenExample(_Screen):
    """The example is a U.S. citizen: refusals to sponsor never drop a row."""

    def test_a_refusal_does_not_drop(self):
        self.assertFalse(profile.needs_sponsorship("US"))
        out = personal.filter_rows([_row("US", "This role is not eligible for visa sponsorship.")])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["sponsorship_reason"], "US role: no sponsorship needed")

    def test_a_citizenship_requirement_does_not_drop(self):
        out = personal.filter_rows([_row("US", "Applicants must be a U.S. citizen.")])
        self.assertEqual(len(out), 1)


@use_profile("two_countries")
class TestRanker(unittest.TestCase):
    def test_no_sponsorship_country_tells_the_model_so(self):
        text = ranker._job_summary(_row("US"))
        self.assertIn("Country: United States", text)
        self.assertIn("no visa or sponsorship is needed", text)

    def test_sponsorship_country_tells_the_model_so(self):
        text = ranker._job_summary(_row("UK"))
        self.assertIn("Country: United Kingdom", text)
        self.assertIn("needs visa sponsorship", text)

    def test_row_without_a_country_gets_no_line(self):
        row = {k: v for k, v in _row("US").items() if k != "country"}
        self.assertNotIn("Country:", ranker._job_summary(row))


@use_profile("intl_student")
class TestRankerStudentVisa(unittest.TestCase):
    def test_sponsorship_country_tells_the_model_so(self):
        text = ranker._job_summary(_row("US"))
        self.assertIn("Country: United States", text)
        self.assertIn("needs visa sponsorship", text)


class TestWorkday(_UKOn):
    def test_gb_posting_is_kept_with_a_uk_location(self):
        info = {"location": "London", "country": {"alpha2Code": "GB", "descriptor": "United Kingdom"}}
        self.assertIsNone(workday_source._us_location(info))
        self.assertEqual(workday_source._uk_location(info), "London")
        info = {"location": "LDN-Office-2", "country": {"descriptor": "United Kingdom"}}
        self.assertEqual(workday_source._uk_location(info), "LDN-Office-2, United Kingdom")

    def test_search_listing_lets_uk_through(self):
        self.assertTrue(workday_source.maybe_us("London, England, United Kingdom"))
        self.assertFalse(workday_source.maybe_us("Berlin, Germany"))
        with patch.object(config, "GEO_INCLUDE_UK", False):
            self.assertFalse(workday_source.maybe_us("London, England, United Kingdom"))
            self.assertIsNone(workday_source._uk_location(
                {"location": "London", "country": {"alpha2Code": "GB"}}))


if __name__ == "__main__":
    unittest.main()
