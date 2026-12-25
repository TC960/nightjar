import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from jobbot import responses


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.sent = d / "sent.jsonl"
        for p in (patch.object(responses, "PATH", d / "responses.jsonl"),
                  patch.object(responses, "SENT", self.sent)):
            p.start()
            self.addCleanup(p.stop)

    def write_sent(self, *rows):
        self.sent.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class TestRecord(_Base):
    def test_refuses_items_without_evidence_or_status(self):
        new, refused = responses.record([
            {"company": "Acme", "status": "rejected"},
            {"message_id": "m", "company": "Acme", "status": "ghosted"},
            {"message_id": "m", "company": "", "status": "rejected"},
        ], "t")
        self.assertEqual(new, [])
        self.assertEqual([why for _, why in refused],
                         ["no Gmail message id", "unknown status 'ghosted'", "no company"])

    def test_message_id_recorded_once(self):
        item = {"message_id": "m1", "company": "Acme", "status": "rejected"}
        self.assertEqual(len(responses.record([item], "t")[0]), 1)
        self.assertEqual(responses.record([item], "t"), ([], []))
        self.assertEqual(len(responses.load()), 1)

    def test_matches_the_only_role_at_a_company(self):
        self.write_sent({"job_id": "j1", "company": "Zenith, Inc.", "title": "SWE"})
        new, _ = responses.record([{"message_id": "m", "company": "Zenith",
                                    "status": "rejected"}], "t")
        self.assertEqual(new[0]["job_id"], "j1")

    def test_never_guesses_between_two_roles(self):
        self.write_sent({"job_id": "j1", "company": "Zenith", "title": "SWE, Early Career (SF)"},
                        {"job_id": "j2", "company": "Zenith", "title": "SWE, Early Career (NYC)"})
        new, _ = responses.record([
            {"message_id": "a", "company": "Zenith", "status": "rejected"},
            {"message_id": "b", "company": "Zenith", "status": "interview",
             "role": "SWE, Early Career (NYC)"},
        ], "t")
        self.assertEqual([r["job_id"] for r in new], ["", "j2"])


class TestViews(_Base):
    def test_rejected_companies_use_the_sent_name(self):
        self.write_sent({"job_id": "j1", "company": "Zenco USA", "title": "SWE"})
        responses.record([{"message_id": "m", "company": "Zenco", "status": "rejected"},
                          {"message_id": "n", "company": "Northwind", "status": "interview"}], "t")
        self.assertEqual(responses.rejected_companies(), ["Zenco USA"])

    def test_filter_rejected_matches_suffixes_not_prefixes(self):
        rows = [{"company": "Zenco"}, {"company": "Zen"}, {"company": "Acme"}]
        kept, dropped = responses.filter_rejected(rows, ["Zenco USA"])
        self.assertEqual([r["company"] for r in kept], ["Zen", "Acme"])
        self.assertEqual(dropped, [({"company": "Zenco"}, "Zenco USA")])

    def test_latest_by_job_prefers_later_then_further(self):
        self.write_sent({"job_id": "j1", "company": "Acme", "title": "SWE"})
        responses.record([
            {"message_id": "1", "company": "Acme", "status": "assessment", "date": "2026-10-01"},
            {"message_id": "2", "company": "Acme", "status": "interview", "date": "2026-10-05"},
            {"message_id": "3", "company": "Acme", "status": "other_response", "date": "2026-10-05"},
        ], "t")
        self.assertEqual(responses.latest_by_job()["j1"]["status"], "interview")


class TestProcesses(_Base):
    """One hiring process counts once, however many emails it sends."""

    def test_follow_ups_join_the_role_the_company_already_replied_about(self):
        self.write_sent({"job_id": "j1", "company": "Hooli", "title": "Founding Engineer"},
                        {"job_id": "j2", "company": "Hooli", "title": "Other Role"})
        responses.record([
            {"message_id": "1", "company": "Hooli", "status": "interview",
             "role": "Founding Engineer", "date": "2026-09-26"},
            {"message_id": "2", "company": "Hooli", "status": "interview", "date": "2026-10-03"},
            {"message_id": "3", "company": "Hooli", "status": "interview", "date": "2026-10-03"},
        ], "t")
        self.assertEqual(responses.processes(), {"interview": 1})
        self.assertEqual(set(responses.latest_by_job()), {"j1"})
        self.assertEqual(responses.unmatched(), [])

    def test_company_level_replies_collapse_per_status(self):
        self.write_sent({"job_id": "a", "company": "Pied Piper", "title": "A"},
                        {"job_id": "b", "company": "Pied Piper", "title": "B"})
        responses.record([
            {"message_id": "1", "company": "Pied Piper", "status": "assessment", "date": "2026-10-02"},
            {"message_id": "2", "company": "Pied Piper", "status": "assessment", "date": "2026-10-06"},
        ], "t")
        self.assertEqual(responses.processes(), {"assessment": 1})
        self.assertEqual(responses.unmatched()[0]["message_id"], "2")

    def test_correction_changes_status_without_rewriting(self):
        self.write_sent({"job_id": "j1", "company": "Umbrella", "title": "SWE Grad"})
        responses.record([{"message_id": "m", "company": "Umbrella", "status": "assessment"}], "t")
        self.assertTrue(responses.correct("m", "other_response", "screening questionnaire"))
        self.assertFalse(responses.correct("nope", "other_response", "x"))
        self.assertEqual(responses.processes(), {"other_response": 1})
        lines = responses.PATH.read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["status"], "assessment")
        # A corrected message id is still known, so a rescan does not re-add it.
        self.assertEqual(responses.record([{"message_id": "m", "company": "Umbrella",
                                            "status": "assessment"}], "t"), ([], []))

    def test_correcting_a_rejection_lifts_the_exclusion(self):
        responses.record([{"message_id": "m", "company": "Acme", "status": "rejected"}], "t")
        self.assertEqual(responses.rejected_companies(), ["Acme"])
        responses.correct("m", "other_response", "not a rejection")
        self.assertEqual(responses.rejected_companies(), [])


class TestDatesAndScreening(_Base):
    def test_reply_only_matches_roles_applied_before_it(self):
        self.write_sent(
            {"job_id": "old", "company": "Pied Piper", "title": "SWE", "submitted_at": "2026-09-20T10:00:00"},
            {"job_id": "new", "company": "Pied Piper", "title": "AI", "submitted_at": "2026-10-07T09:00:00"})
        new, _ = responses.record([{"message_id": "m", "company": "Pied Piper",
                                    "status": "assessment", "date": "2026-10-02T21:40:09Z"}], "t")
        self.assertEqual(new[0]["job_id"], "old")

    def test_unmatched_rows_are_rematched_when_the_ledger_grows(self):
        responses.record([{"message_id": "m", "company": "Acme", "status": "rejected"}], "t")
        self.assertEqual(responses.load()[0]["process_job_id"], "")
        self.write_sent({"job_id": "j1", "company": "Acme", "title": "SWE"})
        self.assertEqual(responses.load()[0]["process_job_id"], "j1")

    def test_screening_is_not_heard_back(self):
        self.assertNotIn("screening", responses.POSITIVE)
        responses.record([{"message_id": "m", "company": "Umbrella", "status": "screening"}], "t")
        self.assertEqual(responses.processes(), {"screening": 1})


class TestNameVariants(_Base):
    """Misses found 2026-10-09: the email and the ledger name one company two ways."""

    INITECH_URL = ("https://initech.wd115.myworkdayjobs.com/en-US/initech_careers/job/"
                   "IL---Springfield/Entry-Level-Software-Engineer_R100001")

    def _reject(self, company, role="", sender="no-reply@ashbyhq.com", date="2026-10-06"):
        return responses.record([{"message_id": f"m-{company}-{role}", "company": company,
                                  "role": role, "from": sender, "date": date,
                                  "status": "rejected"}], "t")[0][0]

    def test_parent_rejection_joins_the_brand_row_on_its_tenant(self):
        self.write_sent({"job_id": "x1", "company": "Initrode", "apply_url": self.INITECH_URL,
                         "title": "Entry Level Software Engineer- Springfield - IL- ONSITE",
                         "submitted_at": "2026-10-03T13:42:23"})
        new = self._reject("Initech", "Entry Level Software Engineer- Springfield, IL- ONSITE",
                           sender="initech@myworkday.com")
        self.assertEqual(new["job_id"], "x1")
        self.assertEqual(responses.rejected_companies(), ["Initrode"])
        self.assertEqual(responses.latest_by_job()["x1"]["status"], "rejected")

    def test_parent_rejection_skips_future_postings_on_the_tenant(self):
        self.write_sent({"job_id": "x1", "company": "Initrode", "apply_url": self.INITECH_URL,
                         "title": "SWE"})
        self._reject("Initech", sender="initech@myworkday.com")
        other = "https://initech.wd115.myworkdayjobs.com/en-US/initech_careers/job/Y_R1"
        rows = [{"company": "Initrode", "apply_url": other}, {"company": "Initech"},
                {"company": "Penetrode", "apply_url": other}, {"company": "Acme"}]
        kept, dropped = responses.filter_rejected(rows)
        self.assertEqual([r["company"] for r in kept], ["Acme"])
        self.assertEqual({c for _, c in dropped}, {"Initrode"})

    def test_ashby_slug_names(self):
        cases = (("Vortex", "Vortexlabs", "vortexlabs"), ("Euler", "Eulers", "eulers"),
                 ("Lightning Compute", "Lightningcompute", "lightningcompute"))
        self.write_sent(*({"job_id": slug, "company": ledger, "title": "Software Engineer",
                           "apply_url": f"https://jobs.ashbyhq.com/{slug}/abc/application"}
                          for _, ledger, slug in cases))
        for email, ledger, slug in cases:
            with self.subTest(email=email):
                self.assertTrue(responses.company_matches(email, ledger))
                self.assertEqual(self._reject(email)["job_id"], slug)
        self.assertEqual(responses.rejected_companies(),
                         ["Eulers", "Lightningcompute", "Vortexlabs"])

    def test_compute_role_picks_one_of_two(self):
        url = "https://jobs.ashbyhq.com/lightningcompute/{}/application"
        self.write_sent(
            {"job_id": "infra", "company": "Lightningcompute", "title": "Software Engineer (Infrastructure)",
             "apply_url": url.format("a")},
            {"job_id": "cpp", "company": "Lightningcompute", "title": "Software Engineer (C++ Systems)",
             "apply_url": url.format("b")})
        self.assertEqual(self._reject("Lightning Compute", "Software Engineer (Infrastructure)")["job_id"],
                         "infra")

    def test_engineering_vs_engineer(self):
        url = "https://jobs.ashbyhq.com/Nimbus%20Platform%20Inc/{}/application"
        self.write_sent(
            {"job_id": "ec", "company": "Nimbus Platform", "title": "Software Engineer, Early Career",
             "apply_url": url.format("a"), "submitted_at": "2026-08-03T10:00:00"},
            {"job_id": "intern", "company": "Nimbus", "title": "Software Engineer Intern - Summer 2027",
             "apply_url": url.format("b"), "submitted_at": "2026-08-05T09:00:00"})
        new = self._reject("Nimbus", "Software Engineering Intern - Summer 2027", date="2026-08-10")
        self.assertEqual(new["job_id"], "intern")

    def test_engineering_does_not_merge_two_roles_into_a_guess(self):
        self.write_sent({"job_id": "a", "company": "Tyrell", "title": "Data Engineer Intern"},
                        {"job_id": "b", "company": "Tyrell", "title": "Data Engineering Intern"})
        self.assertEqual(self._reject("Tyrell", "Data Engineering Intern")["job_id"], "")

    def test_no_over_matching(self):
        for a, b in (("Applied Widgets", "Applied Gadgets"), ("Zen", "Zenco"),
                     ("Orbit", "Orbiter"), ("Star", "StarAI Labs"), ("Kite", "Kites")):
            with self.subTest(a=a, b=b):
                self.assertFalse(responses.company_matches(a, b))
        self.assertTrue(responses.company_matches("Orbit AI", "Orbit"))
        self.write_sent({"job_id": "am", "company": "Applied Widgets", "title": "SWE"})
        self.assertEqual(self._reject("Applied Gadgets")["job_id"], "")
        kept, dropped = responses.filter_rejected([{"company": "Applied Widgets"}])
        self.assertEqual(dropped, [])

    def test_a_shared_tenant_alone_is_not_one_company(self):
        # Quantico hires on its parent's `megacorp` tenant; Quantico's rejection
        # is not the parent's.
        tenant = "https://megacorp.wd5.myworkdayjobs.com/Megacorp_Careers/job/X_{}"
        self.write_sent({"job_id": "k", "company": "Quantico", "title": "SWE Intern",
                         "apply_url": tenant.format(1)},
                        {"job_id": "s", "company": "Megacorp Global", "title": "Data Intern",
                         "apply_url": tenant.format(2)})
        self.assertEqual(self._reject("Quantico", "SWE Intern", sender="megacorp@myworkday.com")["job_id"], "k")
        kept, _ = responses.filter_rejected([{"company": "Megacorp Global", "apply_url": tenant.format(3)}])
        self.assertEqual(len(kept), 1)

    def test_sender_domain_names_the_employer(self):
        # Spark is Cobalt's product: the email signs "Spark", the board is `cobalt`.
        self.write_sent({"job_id": "f", "company": "Cobalt", "title": "Forward Deployed Engineer",
                         "apply_url": "https://job-boards.greenhouse.io/cobalt/jobs/1"})
        new = self._reject("Spark", sender="jobs@recruiting.cobalt.com")
        self.assertEqual(new["job_id"], "f")
        # An ATS's own domain names nobody.
        self.write_sent({"job_id": "g", "company": "Gem", "title": "SWE"})
        self.assertEqual(self._reject("Northwind", sender="no-reply@appreview.gem.com")["job_id"], "")


if __name__ == "__main__":
    unittest.main()
