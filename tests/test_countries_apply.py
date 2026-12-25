"""Per-country work-authorization answers in the apply phase.

The `two_countries` fixture (tests/profiles.py) is a U.S. citizen who also
applies in the UK, where they would need a sponsored visa: a UK row is the
mirror image of a US one. Its form says right to work No / sponsorship Yes,
and it must never carry the US visa status (nor a US form the UK one). The
`intl_student` fixture checks the other direction on a US form: an F-1
student needs sponsorship there. Every expected answer is read from the
active profile.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from profiles import use_profile

from jobbot import form_lint, profile
from jobbot.orchestrator.phases import apply


def _row(country="UK", **extra):
    return dict({
        "job_id": "gh-acme-1", "source": "greenhouse", "title": "Software Engineer, New Grad",
        "company": "Acme", "apply_url": "https://example.com/job/1",
        "location": "London, UK" if country == "UK" else "San Francisco, CA",
        "role_domain": "SWE", "job_type": "newgrad", "country": country,
    }, **extra)


@use_profile("two_countries")
class TestTwoCountriesFixture(unittest.TestCase):
    def test_the_fixture_is_the_mirror_image(self):
        self.assertEqual(list(profile.countries()), ["US", "UK"])
        self.assertFalse(profile.needs_sponsorship("US"))
        self.assertTrue(profile.authorized_any_employer("US"))
        self.assertTrue(profile.needs_sponsorship("UK"))
        self.assertFalse(profile.authorized_any_employer("UK"))


class TestExampleIsOneCountry(unittest.TestCase):
    def test_the_example_applies_in_the_us_only(self):
        self.assertEqual(list(profile.countries()), ["US"])
        self.assertFalse(profile.needs_sponsorship("US"))


@use_profile("two_countries")
class TestApplicationProfile(unittest.TestCase):
    def test_work_country_comes_from_the_row(self):
        self.assertEqual(apply.application_profile(_row("UK"))["work_country"], "UK")
        self.assertEqual(apply.application_profile(_row("US"))["work_country"], "US")

    def test_a_row_without_country_is_placed_from_its_location(self):
        row = {k: v for k, v in _row("UK").items() if k != "country"}
        with patch("jobbot.classifier.job_country", return_value="UK"):
            self.assertEqual(apply.work_country(row), "UK")
        with patch("jobbot.classifier.job_country", return_value="US"):
            self.assertEqual(apply.work_country(row), "US")

    def test_an_unplaced_row_gets_the_first_country(self):
        row = {k: v for k, v in _row("UK").items() if k != "country"}
        with patch("jobbot.classifier.job_country", return_value=None):
            self.assertEqual(apply.work_country(row), next(iter(profile.countries())))

    def test_uk_full_time_keeps_its_profile(self):
        prof = apply.application_profile(_row("UK"))
        spec = profile.application_profile("full_time")
        self.assertEqual(prof["application_profile"], "full_time")
        self.assertEqual(prof["expected_graduation"], spec["expected_graduation"])
        self.assertEqual(prof["start_date"], spec["start_date"])
        self.assertEqual(prof["resume_pdf"], spec["resume_pdf"])


def dump(*fields):
    return {"fields": [dict({"required": False, "invalid": False, "kind": "radio"}, **f) for f in fields],
            "errors": []}


def blocks(d, country):
    return [msg for level, _, msg in form_lint.lint(d, "full_time", country) if level == "BLOCK"]


@use_profile("two_countries")
class TestFormLint(unittest.TestCase):
    def test_uk_form_sponsorship_is_yes(self):
        q = "Will you now or in the future require visa sponsorship to work in the UK?"
        self.assertTrue(blocks(dump({"label": q, "value": ["No"]}), "UK"))
        self.assertEqual(blocks(dump({"label": q, "value": ["Yes"]}), "UK"), [])

    def test_uk_form_right_to_work_is_no(self):
        for q in ("Do you have the right to work in the UK?",
                  "Are you legally authorised to work in the country where this job is based?",
                  "Are you eligible to work in the UK without sponsorship?"):
            self.assertTrue(blocks(dump({"label": q, "value": ["Yes"]}), "UK"), q)
            self.assertEqual(blocks(dump({"label": q, "value": ["No"]}), "UK"), [], q)

    def test_uk_form_visa_status_must_not_be_the_us_status(self):
        us, uk = profile.work_auth("US")["visa_status"], profile.work_auth("UK")["visa_status"]
        q = "What is your current visa status?"
        self.assertTrue(blocks(dump({"label": q, "kind": "text", "value": us}), "UK"))
        self.assertTrue(blocks(dump({"label": q, "kind": "text", "value": "I am a U.S. citizen and need no visa sponsorship"}), "UK"))
        self.assertEqual(blocks(dump({"label": q, "kind": "text", "value": uk}), "UK"), [])
        # ...and the reverse on a US form, including a word only the UK status uses.
        self.assertTrue(blocks(dump({"label": q, "kind": "text", "value": uk}), "US"))
        self.assertTrue(blocks(dump({"label": q, "kind": "text", "value": "Skilled Worker visa"}), "US"))
        self.assertEqual(blocks(dump({"label": q, "kind": "text", "value": us}), "US"), [])

    def test_a_us_question_on_a_uk_form_keeps_the_us_answer(self):
        q = "Are you authorized to work in the United States without sponsorship?"
        self.assertTrue(blocks(dump({"label": q, "value": ["No"]}), "UK"))
        self.assertEqual(blocks(dump({"label": q, "value": ["Yes"]}), "UK"), [])

    def test_a_citizenship_question_follows_that_countrys_citizen_flag(self):
        self.assertFalse(profile.work_auth("UK")["citizen"])
        self.assertTrue(profile.work_auth("US")["citizen"])
        for country in ("US", "UK"):
            q = "Are you a British citizen?"
            self.assertTrue(blocks(dump({"label": q, "value": ["Yes"]}), country), country)
            self.assertEqual(blocks(dump({"label": q, "value": ["No"]}), country), [], country)
            q = "Are you a U.S. citizen?"
            self.assertTrue(blocks(dump({"label": q, "value": ["No"]}), country), country)
            self.assertEqual(blocks(dump({"label": q, "value": ["Yes"]}), country), [], country)

    def test_us_form(self):
        q = "Will you now or in the future require visa sponsorship?"
        self.assertTrue(blocks(dump({"label": q, "value": ["Yes"]}), "US"))
        self.assertEqual(blocks(dump({"label": q, "value": ["No"]}), "US"), [])
        q = "Are you authorized to work in the U.S. without company sponsorship?"
        self.assertTrue(blocks(dump({"label": q, "value": ["No"]}), "US"))

    def test_cli_takes_country(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a-answers.json"
            path.write_text(json.dumps(dump({"label": "Do you require visa sponsorship?", "value": ["No"]})))
            self.assertEqual(form_lint.main([str(path), "--profile", "full_time", "--country", "UK"]), 1)
            # The default country is the first in search.yml: the US, which needs none.
            self.assertEqual(form_lint.main([str(path), "--profile", "full_time"]), 0)


@use_profile("intl_student")
class TestFormLintStudentVisa(unittest.TestCase):
    """The other direction on a US form: an F-1 student needs sponsorship."""

    def test_us_form(self):
        q = "Will you now or in the future require visa sponsorship?"
        self.assertTrue(blocks(dump({"label": q, "value": ["No"]}), "US"))
        self.assertEqual(blocks(dump({"label": q, "value": ["Yes"]}), "US"), [])
        q = "Are you authorized to work in the U.S. without company sponsorship?"
        self.assertTrue(blocks(dump({"label": q, "value": ["Yes"]}), "US"))

    def test_a_uk_question_is_not_judged_without_uk_answers(self):
        q = "Do you have the right to work in the UK?"
        self.assertEqual(blocks(dump({"label": q, "value": ["No"]}), "US"), [])
        self.assertEqual(blocks(dump({"label": q, "value": ["Yes"]}), "US"), [])


class _PromptListsEveryCountry:
    def test_prompt_lists_every_country_from_the_profile(self):
        from jobbot.orchestrator.contracts import RunContext
        from jobbot.orchestrator.worker_prompt import build
        text = build(RunContext("r-uk", mode="clean"), "greenhouse", 3)
        flat = " ".join(text.split())
        self.assertIn("work_country", text)
        self.assertIn("--country <the slice row's work_country>", text)
        for cc in profile.countries():
            self.assertIn(f"`work_authorization.{cc}`", text)
            self.assertIn(profile.work_auth(cc)["visa_status"], flat)


class TestWorkerPrompt(_PromptListsEveryCountry, unittest.TestCase):
    pass


@use_profile("two_countries")
class TestWorkerPromptTwoCountries(_PromptListsEveryCountry, unittest.TestCase):
    def test_both_countries_are_listed(self):
        from jobbot.orchestrator.contracts import RunContext
        from jobbot.orchestrator.worker_prompt import build
        text = build(RunContext("r-uk", mode="clean"), "greenhouse", 3)
        self.assertIn("`work_authorization.US`", text)
        self.assertIn("`work_authorization.UK`", text)


if __name__ == "__main__":
    unittest.main()
