"""Full-time focus, budgets, Lever hand-off, and several roles per company."""
from __future__ import annotations

import unittest

from jobbot import classifier, early_career
from jobbot.orchestrator import contracts
from jobbot.orchestrator.contracts import RunContext

ASHBY = "https://jobs.ashbyhq.com/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"


def _job(title: str, url: str = ASHBY) -> dict:
    return {"title": title, "apply_url": url, "description": "", "commitment": ""}


class TestUnlabeledEarlyCareer(unittest.TestCase):
    def test_admits_startup_engineering_titles(self):
        for title in [
            "Research Engineer, Machine Learning Systems",
            "Backend Engineer- Inference Services",
            "Billing & Analytics Software Engineer",
            "ML Ops Infrastructure Engineer",
            "Data Scientist",
        ]:
            c = early_career.admit(_job(title))
            self.assertIsNotNone(c, title)
            self.assertEqual(c.job_type, "newgrad")

    def test_rejects_senior_management_and_non_engineering(self):
        for title in [
            "Senior Data Scientist, Audio",
            "Software Engineer - Applied AI (Senior or Staff Level)",
            "Staff Product Analyst (Product-Led Growth)",
            "Engineering Manager, Console Team",
            "Systems Architect AI/ML Infrastructure",
            "Software Engineer II",
            "Lead Machine Learning Engineer",
            "Backend Engineer (5+ years)",
            "Strategic Account Executive",
            "Customer Success Engineer (Americas)",
            "Director, Technical Accounting",
        ]:
            self.assertIsNone(early_career.admit(_job(title)), title)

    def test_only_direct_ats_boards(self):
        wd = "https://nvidia.wd5.myworkdayjobs.com/External/job/X_JR1"
        self.assertIsNone(early_career.admit(_job("Backend Engineer", wd)))
        self.assertIsNone(early_career.admit(_job("Backend Engineer", "https://careers.example.com/1")))

    def test_labelled_titles_are_left_to_the_classifier(self):
        # "New Grad" is a job-type keyword, so the shared classifier owns it.
        self.assertIsNone(early_career.admit(_job("Software Engineer, New Grad")))

    def test_shared_classifier_unchanged(self):
        # The shared watcher still drops unlabeled titles.
        self.assertIsNone(classifier.classify("Backend Engineer- Inference Services"))
        self.assertIsNotNone(classifier.classify("Software Engineer, New Grad"))


class TestFullTimeBonus(unittest.TestCase):
    def test_newgrad_outranks_internship_at_similar_score(self):
        from jobbot.orchestrator.phases import apply

        intern = {"score": 85, "job_type": "internship"}
        ft = {"score": 80, "job_type": "newgrad"}
        self.assertGreater(apply._priority(ft), apply._priority(intern))

    def test_bonus_cannot_lift_a_poor_fit(self):
        from jobbot.orchestrator.phases import apply

        self.assertLess(apply._priority({"score": 60, "job_type": "newgrad"}),
                        apply._priority({"score": 90, "job_type": "internship"}))


class TestBudgets(unittest.TestCase):
    def test_new_budgets(self):
        self.assertEqual(contracts.PORTAL_BUDGETS["ashby"], (30, 90))
        self.assertEqual(contracts.PORTAL_BUDGETS["greenhouse"], (20, 70))
        self.assertEqual(contracts.PORTAL_BUDGETS["workday"], (12, 45))
        self.assertEqual(contracts.PORTAL_BUDGETS["lever"], (4, 8))
        self.assertEqual(RunContext("x").budget("ashby"), (30, 90))


class TestLeverHandoff(unittest.TestCase):
    def test_lever_prompt_is_handoff_and_others_are_not(self):
        from jobbot.orchestrator.worker_prompt import build

        lever = build(RunContext("x"), "lever", 3)
        self.assertIn("LEVER HAND-OFF", lever)
        self.assertIn(contracts.HANDOFF_PREFIX, lever)
        self.assertNotIn("LEVER HAND-OFF", build(RunContext("x"), "ashby", 3))

    def test_every_handoff_portal_never_submits_or_attests(self):
        from jobbot.orchestrator.phases import apply
        from jobbot.orchestrator.worker_prompt import build

        for portal in contracts.HANDOFF_PORTALS - {"lever"}:
            with self.subTest(portal=portal):
                prompt = build(RunContext("x"), portal, 3)
                self.assertIn("HAND-OFF", prompt)
                self.assertIn("never tick a box that certifies", prompt)
                self.assertIn(contracts.HANDOFF_PREFIX, prompt)
                hooks = apply.hooks_for(RunContext("x", mode="clean"), portal)
                click = ("mcp__browseros-neo__act", {"kind": "click", "name": "Submit application"})
                self.assertTrue(any(h(*click) for h in hooks))

    def test_submit_click_denied_on_lever_in_clean_mode(self):
        from jobbot.orchestrator.phases import apply

        hooks = apply.hooks_for(RunContext("x", mode="clean"), "lever")
        tool, inp = "mcp__browseros-neo__act", {"kind": "click", "name": "Submit application"}
        self.assertTrue(any(h(tool, inp) for h in hooks))
        ashby_hooks = apply.hooks_for(RunContext("x", mode="clean"), "ashby")
        self.assertFalse(any(h(tool, inp) for h in ashby_hooks))

    def test_brief_lists_handoffs(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        from jobbot.orchestrator.phases import brief

        with tempfile.TemporaryDirectory() as d, patch.object(contracts, "RUNS", Path(d)):
            cd = contracts.claims_dir("r")
            cd.mkdir(parents=True)
            claim = contracts.Claim("lv-1", "Acme", "Intern", "https://jobs.lever.co/acme/abc",
                                    "lever", "parked",
                                    reason=f"{contracts.HANDOFF_PREFIX} filled; Lever hCaptcha")
            (cd / "lever.jsonl").write_text(claim.to_json() + "\n")
            lines = brief._handoff_section(RunContext("r"))
        self.assertTrue(any("Ready for you to submit: 1" in l for l in lines))
        self.assertTrue(any("https://jobs.lever.co/acme/abc" in l for l in lines))


class TestSeveralRolesPerCompany(unittest.TestCase):
    def test_rules_no_longer_say_choose_one(self):
        text = (contracts.PLAYBOOKS / "ashby.md").read_text()
        self.assertIn("portal quota", text)
        self.assertNotIn("chooses which reqs to spend the slots on", text)
        self.assertIn("Several roles at one company",
                      (contracts.PLAYBOOKS / "AGENT-RULES.md").read_text())


if __name__ == "__main__":
    unittest.main()
