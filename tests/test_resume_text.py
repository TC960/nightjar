"""Role descriptions read back out of the uploaded resume (jobbot/resume_text.py)."""
import unittest
from unittest.mock import patch

from jobbot import profile, resume_text

# The shape plain pdftotext gives for a resume (the fictional example
# candidate): dates sometimes before the header, sometimes after; bullets
# wrapped onto continuation lines.
TEXT = """Skills
Languages: Python
Work Experience
May 2026 - Aug 2026
Software Engineering Intern — Example Analytics Co., Seattle
• Built a Python service that deduplicated 2M customer records a day, replacing a manual
weekly cleanup.
• Cut a nightly Spark job from 3 hours to 40 minutes.
Undergraduate Research Assistant — Example State ML Lab, Example State University
Jan 2025 - Present
• Fine-tuned small language models for document classification.
Teaching Assistant — Example State University
Sep 2024 - Dec 2024
• Ran weekly sections for an intro programming course.

Projects
Trailmix | React — not a role
• Built a route planner for hikers.
"""


class ParseRoles(unittest.TestCase):
    def setUp(self):
        self.roles = resume_text.parse_roles(TEXT)

    def test_every_role_in_order_and_nothing_from_projects(self):
        self.assertEqual([r["title"] for r in self.roles],
                         ["Software Engineering Intern", "Undergraduate Research Assistant",
                          "Teaching Assistant"])

    def test_dates_before_or_after_the_header(self):
        self.assertEqual([r["dates"] for r in self.roles],
                         ["May 2026 - Aug 2026", "Jan 2025 - Present", "Sep 2024 - Dec 2024"])

    def test_wrapped_bullets_rejoined_verbatim(self):
        intern = resume_text.find_role(self.roles, "analytics")
        self.assertEqual(intern["company"], "Example Analytics Co., Seattle")
        self.assertEqual(intern["description"],
                         "• Built a Python service that deduplicated 2M customer records a day, "
                         "replacing a manual weekly cleanup.\n"
                         "• Cut a nightly Spark job from 3 hours to 40 minutes.")

    def test_workday_dates(self):
        self.assertEqual([(r["start"], r["end"], r["current"]) for r in self.roles],
                         [("05/2026", "08/2026", False), ("01/2025", "", True),
                          ("09/2024", "12/2024", False)])

    def test_by_priority_puts_listed_roles_first(self):
        ordered = resume_text.by_priority(self.roles, ["ML Lab", "Example Analytics"])
        self.assertEqual([r["title"] for r in ordered],
                         ["Undergraduate Research Assistant", "Software Engineering Intern",
                          "Teaching Assistant"])
        self.assertEqual(resume_text.by_priority(self.roles, []), self.roles)

    def test_find_role_misses_cleanly(self):
        self.assertIsNone(resume_text.find_role(self.roles, "Nonexistent Corp"))

    def test_no_experience_section(self):
        self.assertEqual(resume_text.parse_roles("Education\nExample State University\n"), [])

    def test_other_experience_headings(self):
        text = TEXT.replace("Work Experience", "Professional Experience")
        self.assertEqual(len(resume_text.parse_roles(text)), 3)
        split = TEXT.replace("Undergraduate Research Assistant —",
                             "Research Experience\nUndergraduate Research Assistant —")
        self.assertEqual([r["title"] for r in resume_text.parse_roles(split)],
                         [r["title"] for r in self.roles])


class ExperiencePriority(unittest.TestCase):
    def test_read_from_the_profile(self):
        want = [str(x) for x in profile.preferences().get("experience_priority") or []]
        self.assertEqual(resume_text.experience_priority(), want)

    def test_profile_value_is_used(self):
        with patch.object(profile, "preferences", return_value={"experience_priority": ["ML Lab"]}):
            self.assertEqual(resume_text.experience_priority(), ["ML Lab"])

    def test_unreadable_profile_means_resume_order(self):
        with patch.object(profile, "preferences", side_effect=profile.ProfileError("missing")):
            self.assertEqual(resume_text.experience_priority(), [])


if __name__ == "__main__":
    unittest.main()
