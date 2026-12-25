import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jobbot import top_tech
from jobbot.orchestrator.phases import apply


def _universe(rows):
    d = tempfile.mkdtemp()
    p = Path(d) / "u.json"
    p.write_text(json.dumps({"companies": rows}))
    return p


class TestTopTech(unittest.TestCase):
    def setUp(self):
        top_tech.companies.cache_clear()
        top_tech._keys.cache_clear()
        self.addCleanup(top_tech.companies.cache_clear)
        self.addCleanup(top_tech._keys.cache_clear)

    def use(self, rows):
        p = patch.object(top_tech, "UNIVERSE", _universe(rows))
        p.start()
        self.addCleanup(p.stop)

    def test_curated_first_then_lca_and_no_staffing(self):
        self.use([
            {"name": "BigLCA", "sources": ["dol"], "h1b_lca_tech": 900},
            {"name": "Google", "sources": ["curated:bigtech"], "h1b_lca_tech": 10},
            {"name": "Staffer", "sources": ["dol"], "h1b_lca_tech": 5000, "staffing_like": True},
            {"name": "Tiny", "sources": ["dol"], "h1b_lca_tech": 3},
        ])
        self.assertEqual(top_tech.companies(), ("Google", "BigLCA"))

    def test_suffix_matches_prefix_does_not(self):
        self.use([{"name": "DoorDash", "sources": ["curated:tech"]}])
        self.assertTrue(top_tech.is_top("DoorDash USA"))
        self.assertFalse(top_tech.is_top("Door"))
        self.assertFalse(top_tech.is_top(""))

    def test_missing_universe_is_empty_not_an_error(self):
        with patch.object(top_tech, "UNIVERSE", Path("/nonexistent/u.json")):
            self.assertEqual(top_tech.companies(), ())
            self.assertFalse(top_tech.is_top("Google"))

    def test_apply_priority_puts_big_names_first_at_similar_score(self):
        self.use([{"name": "Google", "sources": ["curated:bigtech"]}])
        g = {"company": "Google", "score": 70}
        s = {"company": "Startup", "score": 75}
        self.assertGreater(apply._priority(g), apply._priority(s))
        weak = {"company": "Google", "score": 50}
        strong = {"company": "Startup", "score": 85}
        self.assertLess(apply._priority(weak), apply._priority(strong))


if __name__ == "__main__":
    unittest.main()
