"""Amazon's SDE titles spell out "Software Development Engineer"; until
2026-11-14 that matched no SWE keyword, so every Amazon SDE role was dropped
as an unknown domain before ranking."""
import unittest

from jobbot import classifier


class TestSoftwareDevelopmentEngineer(unittest.TestCase):
    def test_amazon_sde_titles_classify_as_swe_new_grad(self):
        for title in ("Software Development Engineer – Early Career",
                      "Software Development Engineer 1 Early Career - Annapurna Labs",
                      "Software Dev Engineer I, Graviton Software - Early Career"):
            c = classifier.classify(title)
            self.assertIsNotNone(c, title)
            self.assertEqual((c.job_type, c.role_domain), ("newgrad", "SWE"), title)


if __name__ == "__main__":
    unittest.main()
