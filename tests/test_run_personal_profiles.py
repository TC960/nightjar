"""run_personal drops rows of a job type whose application profile is never
applied to (search.yml apply_profiles), before the ranking cap."""
import unittest
from unittest import mock

from jobbot import personal_config, profile, run_personal


class TestDropUnappliedProfiles(unittest.TestCase):
    ROWS = [{"job_id": "i", "job_type": "internship"}, {"job_id": "n", "job_type": "newgrad"}, {"job_id": "u"}]

    def _kept(self, profiles):
        with mock.patch("jobbot.personal_config.APPLY_PROFILES", profiles):
            return [r["job_id"] for r in run_personal.drop_unapplied_profiles(self.ROWS)]

    def test_full_time_only_drops_internships(self):
        self.assertEqual(self._kept(("full_time",)), ["n", "u"])

    def test_internship_only_drops_new_grad_rows(self):
        self.assertEqual(self._kept(("internship",)), ["i", "u"])

    def test_both_keep_everything(self):
        self.assertEqual(self._kept(("internship", "full_time")), ["i", "n", "u"])

    def test_default_is_the_profile(self):
        self.assertEqual(tuple(personal_config.APPLY_PROFILES), tuple(profile.apply_profiles()))
        self.assertEqual([r["job_id"] for r in run_personal.drop_unapplied_profiles(self.ROWS)],
                         ["i", "n", "u"])  # the example profile applies to both


if __name__ == "__main__":
    unittest.main()
