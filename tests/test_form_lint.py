"""jobbot.form_lint: each case is a mistake an audit of submitted forms found,
or a correct answer an early draft of the lint flagged.

Every expected answer is read from the active profile, so no rule can be a
hard-coded person. The default is the example (a U.S. citizen, not employed);
the work-authorization rules rerun on the `intl_student` fixture (F-1, needs
sponsorship later, holds no OPT yet) and on `two_graduation_dates` (a U.S.
permanent resident whose internship forms state a later graduation), and the
current-employer rules on `two_countries` (employed). See tests/profiles.py."""
import json
import re
import tempfile
import unittest
from pathlib import Path

from profiles import use_profile

from jobbot import form_lint, profile


def dump(*fields, errors=()):
    return {"fields": [dict({"required": False, "invalid": False, "kind": "text"}, **f) for f in fields],
            "errors": list(errors)}


def blocks(d, prof=None, country=None):
    return [(label, msg) for level, label, msg in form_lint.lint(d, prof, country) if level == "BLOCK"]


def radio(label, value):
    return dump({"label": label, "kind": "radio", "value": [value]})


def ident(key):
    return profile.identity()[key]


def yn(b):
    return "Yes" if b else "No"


FLIP = {"Yes": "No", "No": "Yes"}


class Blocks(unittest.TestCase):
    def test_on_opt_when_the_profile_holds_none(self):
        d = dump({"label": "Please describe your current visa status", "value": "F-1 student on OPT; will require H-1B"})
        self.assertTrue(blocks(d))
        d = dump({"label": "Explain", "value": "I am on F-1 OPT, so I am authorized to work in the US now"})
        self.assertTrue(blocks(d))

    def test_the_profiles_own_visa_status_is_fine(self):
        status = profile.work_auth("US")["visa_status"]
        self.assertEqual(blocks(dump({"label": "Visa status", "value": status}), country="US"), [])

    def test_a_nationality_the_profile_does_not_cover_is_not_judged(self):
        self.assertEqual(blocks(radio("Are you an EU citizen?", "Yes"), country="US"), [])
        self.assertEqual(blocks(radio("Are you authorized to work in Canada?", "No"), country="US"), [])

    def test_linkedin_and_github_come_from_the_profile(self):
        self.assertTrue(blocks(dump({"label": "LinkedIn Profile", "value": ident("github")})))
        self.assertEqual(blocks(dump({"label": "LinkedIn Profile", "value": ident("linkedin")})), [])
        bare = re.sub(r"^https?://(www\.)?", "", ident("linkedin")) + "/"
        self.assertEqual(blocks(dump({"label": "LinkedIn", "value": bare})), [])
        # A box listing several sites may hold GitHub.
        d = dump({"label": "Personal Site / LinkedIn / Github / X (2)", "value": ident("github")})
        self.assertEqual(blocks(d), [])
        self.assertTrue(blocks(dump({"label": "GitHub", "value": "https://github.com/someone-else"})))

    def test_still_student_follows_currently_enrolled(self):
        self.assertTrue(profile.education()["currently_enrolled"])
        self.assertTrue(blocks(dump({"label": "Still student?", "kind": "checkbox", "value": "False"})))
        self.assertEqual(blocks(dump({"label": "Still student?", "kind": "checkbox", "value": "True"})), [])

    def test_returning_to_school_follows_the_application_profile(self):
        q = "Will you be returning to school after this position?"
        for name, spec in profile.application_profiles().items():
            right, wrong = ("Yes", "No") if spec.get("returning_to_school") else ("No", "Yes")
            self.assertEqual(blocks(radio(q, right), name), [], name)
            self.assertTrue(blocks(radio(q, wrong), name), name)

    def test_field_of_study_other(self):
        first = profile.education()["field_of_study_fallbacks"][0]
        got = blocks(dump({"label": "Discipline", "value": "Other"}))
        self.assertTrue(got)
        self.assertIn(first, got[0][1])
        self.assertEqual(blocks(dump({"label": "Discipline", "value": first})), [])

    def test_names_come_from_the_profile(self):
        first, middle, last = profile.first_name(), ident("middle_name"), profile.last_name()
        self.assertTrue(middle)
        self.assertTrue(blocks(dump({"label": "First Name", "value": f"{first} {middle}"})))
        self.assertTrue(blocks(dump({"label": "Preferred Name", "value": profile.full_name()})))
        self.assertEqual(blocks(dump({"label": "First Name", "value": first},
                                     {"label": "Middle Name", "value": middle},
                                     {"label": "Last Name", "value": last},
                                     {"label": "Preferred Name", "value": profile.preferred_name()})), [])

    def test_email_must_be_one_of_the_profiles(self):
        for e in profile.emails():
            self.assertEqual(blocks(dump({"label": "Email", "kind": "email", "value": e})), [])
        self.assertTrue(blocks(dump({"label": "Email", "kind": "email", "value": "someone@example.org"})))

    def test_required_empty_and_hidden(self):
        self.assertTrue(blocks(dump({"label": "End date year", "required": True, "value": ""})))
        self.assertEqual(blocks(dump({"label": "Choose your AI preference", "required": True, "invalid": True,
                                      "value": ""})), [])

    def test_past_employer_called_current(self):
        self.assertEqual(profile.current_company(), "")
        letter = {"label": "Cover letter", "kind": "textarea"}
        self.assertTrue(blocks(dump(dict(letter, value="I currently work as an Applied AI intern at Acme Labs."))))
        self.assertEqual(blocks(dump(dict(letter, value="At Acme Labs (Jun-Sep 2026) I built a QA suite."))), [])
        school = profile.education()["school"]
        self.assertEqual(blocks(dump(dict(letter, value=f"I am currently a student at {school}, and I am "
                                                       "looking for a role with Globex."))), [])
        self.assertTrue(blocks(dump({"label": "Current company", "value": "Acme Labs"})))
        self.assertEqual(blocks(dump({"label": "Current company", "value": school})), [])
        self.assertTrue(blocks(radio("Are you currently employed?", "Yes")))

    def test_placeholder(self):
        self.assertTrue(blocks(dump({"label": "Why us?", "value": "I love what [Company] is building."})))

    def test_validation_error_vs_notice(self):
        self.assertTrue(blocks(dump(errors=["This field is required."])))
        self.assertEqual(blocks(dump(errors=["You've completed the application portion of our recruiting process!"])), [])


class WorkAuthorization(unittest.TestCase):
    """US work-authorization questions. Each verdict follows the active
    profile's work_authorization.US, so the subclasses below rerun every test
    on a different situation and every verdict flips with it."""

    def wa(self):
        return profile.work_auth("US")

    def test_any_employer_follows_the_profile(self):
        right = yn(profile.authorized_any_employer("US"))
        for q in ("Are you currently authorized to work for all employers in the country where this job is based?",
                  "Are you legally authorized to work in the United States for any employer?",
                  "Are you authorized to work in the U.S. without company sponsorship?",
                  "Are you authorized to work without restriction in the United States?"):
            self.assertEqual(blocks(radio(q, right), country="US"), [], q)
            self.assertTrue(blocks(radio(q, FLIP[right]), country="US"), q)

    def test_sponsorship_follows_the_profile(self):
        collapsed = self.wa().get("collapsed_now_or_future")
        right = yn(profile.needs_sponsorship("US")) if collapsed in (None, "") else str(collapsed)
        for q in ("Will you now or in the future require visa sponsorship?", "Do you require visa sponsorship?"):
            self.assertEqual(blocks(radio(q, right), country="US"), [], q)
            self.assertTrue(blocks(radio(q, FLIP[right]), country="US"), q)
        # The inverse question: Yes means no sponsorship is needed.
        q = "Are you a U.S. citizen or permanent resident who does not require work sponsorship?"
        wa = self.wa()
        right = yn((wa.get("citizen") or wa.get("permanent_resident")) and not profile.needs_sponsorship("US"))
        self.assertEqual(blocks(radio(q, right), country="US"), [])
        self.assertTrue(blocks(radio(q, FLIP[right]), country="US"))

    def test_now_only_and_future_only_follow_their_own_booleans(self):
        wa = self.wa()
        now, later = yn(wa["require_sponsorship_now"]), yn(wa["require_sponsorship_future"])
        q_now = "Do you currently require sponsorship to work in the US?"
        q_later = "Will you require sponsorship in the future?"
        self.assertEqual(blocks(radio(q_now, now), country="US"), [])
        self.assertTrue(blocks(radio(q_now, FLIP[now]), country="US"))
        self.assertEqual(blocks(radio(q_later, later), country="US"), [])
        self.assertTrue(blocks(radio(q_later, FLIP[later]), country="US"))

    def test_plain_and_permanent_authorization(self):
        wa = self.wa()
        q = "Are you legally authorized to work in the United States?"
        right = yn(wa["authorized_to_work"])
        self.assertEqual(blocks(radio(q, right), country="US"), [])
        self.assertTrue(blocks(radio(q, FLIP[right]), country="US"))
        q = "Are you legally authorized to work in the US on a permanent basis?"
        right = yn(wa["authorized_any_employer"] or wa.get("citizen") or wa.get("permanent_resident"))
        self.assertEqual(blocks(radio(q, right), country="US"), [])
        self.assertTrue(blocks(radio(q, FLIP[right]), country="US"))

    def test_citizen_and_permanent_resident_questions(self):
        wa = self.wa()
        for q, holds in (("Are you a U.S. citizen?", wa.get("citizen")),
                         ("Are you a lawful permanent resident of the United States?", wa.get("permanent_resident")),
                         ("Are you a U.S. citizen or permanent resident?",
                          wa.get("citizen") or wa.get("permanent_resident"))):
            self.assertEqual(blocks(radio(q, yn(holds)), country="US"), [], q)
            self.assertTrue(blocks(radio(q, FLIP[yn(holds)]), country="US"), q)

    def test_security_clearance(self):
        self.assertFalse(self.wa()["security_clearance"])
        self.assertTrue(blocks(radio("Do you hold an active security clearance?", "Yes"), country="US"))
        self.assertEqual(blocks(radio("Are you able to obtain a security clearance?", "Yes"), country="US"), [])

    def test_a_status_text_claiming_the_wrong_sponsorship_need(self):
        q = "Visa status"
        if profile.needs_sponsorship("US"):
            self.assertTrue(blocks(dump({"label": q, "value": "I am authorized and need no visa sponsorship"}),
                                   country="US"))
        else:
            self.assertTrue(blocks(dump({"label": q, "value": "I will require H-1B sponsorship"}), country="US"))


class CitizenOnly(unittest.TestCase):
    """The example is a U.S. citizen: export control and citizenship say so."""

    def test_the_example_is_a_citizen(self):
        self.assertTrue(profile.work_auth("US")["citizen"])
        self.assertFalse(profile.needs_sponsorship("US"))

    def test_export_control_us_person(self):
        q = "Export Administration Regulations: are you a U.S. person or a citizen of ..."
        self.assertEqual(blocks(dump({"label": q, "value": ["I am a U.S. person"]}), country="US"), [])
        self.assertTrue(blocks(dump({"label": q, "value": ["I am not a U.S. person, and I am not a current "
                                                           "citizen or permanent resident of Cuba"]}),
                               country="US"))


@use_profile("intl_student")
class WorkAuthorizationStudentVisa(WorkAuthorization):
    def test_the_fixture_needs_sponsorship_later(self):
        wa = self.wa()
        self.assertTrue(profile.needs_sponsorship("US"))
        self.assertFalse(wa["require_sponsorship_now"])
        self.assertTrue(wa["require_sponsorship_future"])
        self.assertFalse(profile.authorized_any_employer("US"))

    def test_export_control_not_a_yes(self):
        d = dump({"label": "Export Administration Regulations: are you a U.S. person or a citizen of ...",
                  "value": ["I am not a U.S. person, and I am not a current citizen or permanent resident of Cuba"]})
        self.assertEqual(blocks(d, country="US"), [])

    def test_opt_still_to_come_is_fine_and_opt_held_now_is_not(self):
        # The fixture's own status names OPT only as something expected later.
        self.assertIn("OPT", profile.work_auth("US")["visa_status"])
        letter = {"label": "Anything else?", "kind": "textarea"}
        self.assertEqual(blocks(dump(dict(letter, value="I expect to work on OPT after I graduate."))), [])
        self.assertTrue(blocks(dump(dict(letter, value="I am currently on OPT."))))
        self.assertTrue(blocks(dump(dict(letter, value="I hold an EAD."))))

    def test_claiming_us_citizenship_blocks(self):
        self.assertTrue(blocks(dump({"label": "Citizenship status", "value": "U.S. citizen"}), country="US"))


@use_profile("two_graduation_dates")
class WorkAuthorizationPermanentResident(WorkAuthorization):
    def test_the_fixture_is_a_permanent_resident(self):
        wa = self.wa()
        self.assertTrue(wa["permanent_resident"])
        self.assertFalse(wa["citizen"])
        self.assertFalse(profile.needs_sponsorship("US"))


@use_profile("two_countries")
class Employed(unittest.TestCase):
    """A candidate employed now: the current employer is allowed."""

    def test_current_employer_is_allowed(self):
        current = profile.current_company()
        self.assertTrue(current)
        letter = {"label": "Cover letter", "kind": "textarea",
                  "value": f"I currently work as an engineer at {current}."}
        self.assertEqual(blocks(dump(letter)), [])
        self.assertEqual(blocks(dump({"label": "Current company", "value": current})), [])
        self.assertEqual(blocks(radio("Are you currently employed?", "Yes")), [])
        self.assertTrue(blocks(radio("Are you currently employed?", "No")))
        self.assertTrue(blocks(dump({"label": "Current company", "value": "Globex"})))


# ------------------------------------------------------------ education dates

def _start():
    month, year = profile.education_start()
    return month, year


def _end(name):
    month, year = profile.application_profile(name)["expected_graduation"].split()
    return month, year


def _season(month: str) -> str:
    n = form_lint._month(month)
    return {1: "Spring", 2: "Spring", 3: "Spring", 4: "Spring", 5: "Summer", 6: "Summer", 7: "Summer",
            8: "Fall", 9: "Fall", 10: "Fall", 11: "Fall", 12: "Winter"}[n]


def greenhouse_education(start_month, start_year, end_month, end_year, school=None):
    return ({"label": "School", "value": school or profile.education()["school"]},
            {"label": "Degree", "value": profile.education()["degree"]},
            {"label": "Discipline", "value": profile.education()["field_of_study_fallbacks"][0]},
            {"label": "Start date month", "value": start_month},
            {"label": "Start date year", "value": start_year},
            {"label": "End date month", "value": end_month},
            {"label": "End date year", "value": end_year})


def workday_education(start_year, end_year, school=None):
    return ({"label": "School or University", "value": school or profile.education()["school"]},
            {"label": "Degree", "value": profile.education()["degree"]},
            {"label": "From", "value": start_year},
            {"label": "To (Actual or Expected)", "value": end_year})


class EducationDates(unittest.TestCase):
    """The degree START is one fact (answers.yml education.start_month /
    start_year) for every profile; only the END follows the row's profile.
    Three real forms went in with a wrong start year before this check."""

    def test_the_profile_states_a_start(self):
        month, year = _start()
        self.assertTrue(month)
        self.assertRegex(year, r"^(19|20)\d\d$")

    def test_correct_dates_pass_on_every_profile(self):
        sm, sy = _start()
        for name in profile.application_profiles():
            em, ey = _end(name)
            self.assertEqual(blocks(dump(*greenhouse_education(sm, sy, em, ey)), name), [], name)
            self.assertEqual(blocks(dump(*workday_education(sy, ey)), name), [], name)

    def test_a_wrong_start_year_blocks_on_every_profile(self):
        sm, sy = _start()
        for name in profile.application_profiles():
            em, ey = _end(name)
            for wrong in (str(int(sy) + 1), str(int(sy) - 1), ey):
                got = blocks(dump(*greenhouse_education(sm, wrong, em, ey)), name)
                self.assertEqual([label for label, _ in got], ["Start date year"], (name, wrong))
                self.assertIn(f"{sm} {sy}", got[0][1])
                got = blocks(dump(*workday_education(wrong, ey)), name)
                self.assertEqual([label for label, _ in got], ["From"], (name, wrong))

    def test_start_month_in_any_spelling(self):
        sm, sy = _start()
        n = form_lint._month(sm)
        em, ey = _end("full_time")
        for spelling in (sm, sm[:3], f"{n:02d}", str(n)):
            self.assertEqual(blocks(dump(*greenhouse_education(spelling, sy, em, ey)), "full_time"), [], spelling)
        other = form_lint.MONTHS[n % 12].title()  # the month after
        self.assertTrue(blocks(dump(*greenhouse_education(other, sy, em, ey)), "full_time"))
        self.assertTrue(blocks(dump(*greenhouse_education(f"{n % 12 + 1:02d}", sy, em, ey)), "full_time"))

    def test_the_end_follows_the_rows_profile(self):
        sm, sy = _start()
        for name in profile.application_profiles():
            em, ey = _end(name)
            got = blocks(dump(*workday_education(sy, str(int(ey) + 1))), name)
            self.assertEqual([label for label, _ in got], ["To (Actual or Expected)"], name)
            got = blocks(dump(*greenhouse_education(sm, sy, em, str(int(ey) - 1))), name)
            self.assertEqual([label for label, _ in got], ["End date year"], name)

    def test_prefixed_workday_dump(self):
        sm, sy = _start()
        em, ey = _end("internship")
        good = ({"label": "Education: School or University", "value": profile.education()["school"]},
                {"label": "Education: From", "value": sy},
                {"label": "Education: To (Actual or Expected)", "value": ey})
        self.assertEqual(blocks(dump(*good), "internship"), [])
        bad = (good[0], {"label": "Education: From", "value": str(int(sy) + 1)},
               {"label": "Education: To (Actual or Expected)", "value": str(int(ey) + 1)})
        self.assertEqual([label for label, _ in blocks(dump(*bad), "internship")],
                         ["Education: From", "Education: To (Actual or Expected)"])
        # Without any school label first, the prefix alone names the section.
        self.assertTrue(blocks(dump({"label": "Education: From", "value": str(int(sy) + 1)}), "internship"))

    def test_start_date_at_current_school(self):
        sm, sy = _start()
        q = "Start date at current school:"
        self.assertEqual(blocks(dump({"label": q, "value": f"{_season(sm)} {sy}"})), [])
        self.assertEqual(blocks(dump({"label": q, "value": f"{sm} {sy}"})), [])
        self.assertTrue(blocks(dump({"label": q, "value": f"{_season(sm)} {int(sy) + 1}"})))
        self.assertTrue(blocks(dump({"label": q, "value": f"{_season(sm)} {int(sy) - 1}"})))
        wrong_season = "Spring" if _season(sm) != "Spring" else "Fall"
        self.assertTrue(blocks(dump({"label": q, "value": f"{wrong_season} {sy}"})))
        self.assertTrue(blocks(dump({"label": "When did you start your degree?", "value": str(int(sy) + 1)})))

    def test_a_jobs_dates_are_not_the_degrees(self):
        sm, sy = _start()
        em, ey = _end("full_time")
        greenhouse = greenhouse_education(sm, sy, em, ey) + (
            {"label": "Company name", "value": "Acme Labs"},
            {"label": "Title", "value": "Software Engineering Intern"},
            {"label": "Start date month", "value": "June"},
            {"label": "Start date year", "value": "2026"},
            {"label": "End date month", "value": "August"},
            {"label": "End date year", "value": "2026"})
        self.assertEqual(blocks(dump(*greenhouse), "full_time"), [])
        workday = ({"label": "Job Title", "value": "Software Engineering Intern"},
                   {"label": "Company", "value": "Acme Labs"},
                   {"label": "From", "value": "06/2026"},
                   {"label": "To", "value": "08/2026"}) + workday_education(sy, ey)
        self.assertEqual(blocks(dump(*workday), "full_time"), [])
        self.assertEqual(blocks(dump({"label": "Work Experience: From", "value": "06/2026"}), "full_time"), [])

    def test_the_jobs_own_start_date_is_not_judged(self):
        d = dump({"label": "School", "value": profile.education()["school"]},
                 {"label": "Start date", "value": "June 2030"},
                 {"label": "When can you start?", "value": "June 2030"},
                 {"label": "Earliest start date at the company", "value": "2030"})
        self.assertEqual(blocks(d), [])

    def test_a_high_school_entry_is_not_the_degree(self):
        d = dump(*workday_education("2015", "2019", school="Example High School"))
        self.assertEqual(blocks(d, "full_time"), [])

    def test_no_start_in_the_profile_means_no_start_check(self):
        with use_profile("example", answers={"education.start_month": "", "education.start_year": ""}):
            self.assertEqual(blocks(dump({"label": "Start date at current school:", "value": "Fall 2001"})), [])


@use_profile("two_graduation_dates")
class EducationDatesTwoGraduationDates(EducationDates):
    """The same checks where the two profiles end in different years: the
    start stays the same, and each row's end is its own profile's."""

    def test_the_profiles_end_in_different_years(self):
        self.assertNotEqual(_end("full_time")[1], _end("internship")[1])

    def test_an_internship_row_takes_the_internship_end_year(self):
        sm, sy = _start()
        _, ft_year = _end("full_time")
        _, intern_year = _end("internship")
        self.assertEqual(blocks(dump(*workday_education(sy, intern_year)), "internship"), [])
        self.assertTrue(blocks(dump(*workday_education(sy, ft_year)), "internship"))
        self.assertEqual(blocks(dump(*workday_education(sy, ft_year)), "full_time"), [])
        self.assertTrue(blocks(dump(*workday_education(sy, intern_year)), "full_time"))


@use_profile("two_graduation_dates")
class GraduationByProfile(unittest.TestCase):
    def test_graduation_by_profile(self):
        ft = profile.application_profile("full_time")["expected_graduation"]
        intern = profile.application_profile("internship")["expected_graduation"]
        self.assertNotEqual(ft, intern)
        month, year = ft.split()
        edu = ({"label": "School", "value": profile.education()["school"]},
               {"label": "End date month", "value": month},
               {"label": "End date year", "value": year})
        self.assertEqual(blocks(dump(*edu), "full_time"), [])
        self.assertTrue(blocks(dump(*edu), "internship"))
        # A job's end date is not the graduation date.
        job = ({"label": "Company name", "value": "Acme Labs"}, {"label": "End date year", "value": "2019"})
        self.assertEqual(blocks(dump(*job), "full_time"), [])
        self.assertEqual(blocks(dump({"label": "Expected graduation date", "value": ft}), "full_time"), [])
        self.assertTrue(blocks(dump({"label": "Expected graduation date", "value": intern}), "full_time"))


class Cli(unittest.TestCase):
    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp, "bad-answers.json")
            bad.write_text(json.dumps(dump({"label": "Still student?", "value": "False"})))
            good = Path(tmp, "good-answers.json")
            good.write_text(json.dumps(dump({"label": "First Name", "value": profile.first_name()})))
            self.assertEqual(form_lint.main([str(bad), "--profile", "full_time"]), 1)
            self.assertEqual(form_lint.main([str(good)]), 0)
            self.assertEqual(form_lint.main([str(Path(tmp, "missing.json"))]), 1)

    def test_choices_come_from_the_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp, "good-answers.json")
            good.write_text(json.dumps(dump()))
            for name in profile.application_profiles():
                self.assertEqual(form_lint.main([str(good), "--profile", name]), 0)
            for cc in profile.countries():
                self.assertEqual(form_lint.main([str(good), "--country", cc.lower()]), 0)
            with self.assertRaises(SystemExit):
                form_lint.main([str(good), "--profile", "no_such_profile"])


if __name__ == "__main__":
    unittest.main()
