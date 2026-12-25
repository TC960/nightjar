"""Workday dedup keys on (tenant, requisition id), not the URL slug.

A subsidiary's two summer internships were submitted on
gbx/initrode_careers and came back queued from gbx/Globex_Careers as
its parent, "Globex", with another repost counter. Every dedup path let them through.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobbot import attempts, portals, responses, run_personal
from jobbot import workday_source as wd

SENT_SWE = ("https://gbx.wd5.myworkdayjobs.com/en-US/initrode_careers/job/Austin-TX/"
            "Software-Engineer---Summer-Intern-2027_482201-1")
SENT_ML = ("https://gbx.wd5.myworkdayjobs.com/en-US/initrode_careers/job/Austin-TX/"
           "Machine-Learning-Engineer---Summer-Intern-2027_482207")
QUEUED_SWE = ("https://gbx.wd5.myworkdayjobs.com/Globex_Careers/job/Austin-TX/"
              "Software-Engineer---Summer-Intern-2027_482201-2")
QUEUED_ML = ("https://gbx.wd5.myworkdayjobs.com/Globex_Careers/job/Austin-TX/"
             "Machine-Learning-Engineer---Summer-Intern-2027_482207-1")


def _wd(tenant: str, slug: str, site: str = "External") -> str:
    return f"https://{tenant}.wd5.myworkdayjobs.com/{site}/job/Somewhere/{slug}"


def _sent(job_id: str, company: str, title: str, url: str) -> dict:
    return {"job_id": job_id, "company": company, "title": title, "apply_url": url}


def _queued(job_id: str, title: str, url: str) -> dict:
    return {"job_id": job_id, "company": "Globex", "title": title, "apply_url": url,
            "location": "Cambridge, MA"}


QUEUE = [_queued("wd::gbx::482201", "Software Engineer - Summer Intern 2027", QUEUED_SWE),
         _queued("wd::gbx::482207", "Machine Learning Engineer - Summer Intern 2027", QUEUED_ML),
         _queued("wd::gbx::482999", "Data Engineer - Summer Intern 2027",
                 _wd("gbx", "Data-Engineer---Summer-Intern-2027_482999", "Globex_Careers"))]
SENT = [_sent("speedyapply::0f1e2d3c4b5a6978", "Initrode", "Software Engineer - Summer Intern 2027", SENT_SWE),
        _sent("speedyapply::8796a5b4c3d2e1f0", "Initrode",
              "Machine Learning Engineer - Summer Intern 2027", SENT_ML)]


class TestWorkdayReq(unittest.TestCase):
    def test_repost_counter_is_stripped(self):
        for slug, req in [("Software-Engineer---Summer-Intern-2027_482201-2", "482201"),
                          ("X_482207", "482207"),
                          ("College-Intern_JR100001-3", "jr100001"),
                          ("Data-Scientist-Intern_R-100002-1", "r-100002"),
                          ("SWE-_R_1000003-1", "1000003"),
                          ("Power-Engineer_JR2017486-1", "jr2017486")]:
            self.assertEqual(portals.workday_req(slug), req, slug)

    def test_hyphenated_requisition_ids_are_kept_whole(self):
        # Stripping any "-<n>" would make every 2026 req at these tenants one job.
        for slug, req in [("Software-Engineer-Intern_REQ-2026-0001", "req-2026-0001"),
                          ("Intern--AI_R26-0002", "r26-0002"),
                          ("GenAI-Applications_202601-000003", "202601-000003"),
                          ("Data-Engineer-Internship_R-2026-00004", "r-2026-00004"),
                          ("Internship_2026-0005", "2026-0005")]:
            self.assertEqual(portals.workday_req(slug), req, slug)

    def test_no_requisition_tail(self):
        self.assertEqual(portals.workday_req("software-engineer-intern"), "")
        self.assertEqual(portals.workday_req("software_engineer"), "")
        self.assertEqual(portals.workday_req(""), "")


class TestJobKey(unittest.TestCase):
    def test_same_req_on_another_career_site_is_one_job(self):
        self.assertEqual(portals.job_key(SENT_SWE), "wd:gbx:482201")
        self.assertEqual(portals.job_key(QUEUED_SWE), "wd:gbx:482201")
        self.assertEqual(portals.job_key(SENT_ML), portals.job_key(QUEUED_ML))

    def test_different_reqs_and_tenants_stay_apart(self):
        self.assertNotEqual(portals.job_key(QUEUED_SWE), portals.job_key(QUEUED_ML))
        self.assertNotEqual(portals.job_key(_wd("acme", "SWE_R100")),
                            portals.job_key(_wd("other", "SWE_R100")))
        self.assertNotEqual(portals.job_key(_wd("ds", "Intern_REQ-2026-0001")),
                            portals.job_key(_wd("ds", "Intern_REQ-2026-2560")))

    def test_apply_suffix_and_myworkdaysite_shape(self):
        self.assertEqual(portals.job_key(QUEUED_SWE + "/apply"), "wd:gbx:482201")
        self.assertEqual(
            portals.job_key("https://wd1.myworkdaysite.com/recruiting/acme/Ext/job/X/SWE_R10006-3"),
            "wd:acme:r10006")

    def test_slug_without_req_falls_back_to_the_slug(self):
        self.assertEqual(portals.job_key(_wd("acme", "Software-Engineer")), "wd:acme:software-engineer")


class TestAlreadyApplied(unittest.TestCase):
    def test_ledger_drops_the_same_req_from_another_site(self):
        ledger = "".join(json.dumps(r) + "\n" for r in SENT)
        with mock.patch.object(Path, "read_text", return_value=ledger):
            kept = run_personal._drop_already_applied(QUEUE)
        self.assertEqual([r["job_id"] for r in kept], ["wd::gbx::482999"])

    def test_in_run_dedup_keeps_one_of_two_sites(self):
        rows = [dict(SENT[0], location="Cambridge, MA"), QUEUE[0]]
        self.assertEqual(len(run_personal._dedup(rows)), 1)


class TestAttempts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name in ("_ATTEMPTS", "_SENT"):
            p = mock.patch.object(attempts, name, Path(tmp.name) / f"{name}.jsonl")
            p.start()
            self.addCleanup(p.stop)

    def test_submitted_attempt_blocks_the_repost(self):
        s = SENT[0]
        attempts.record_attempt(s["job_id"], s["company"], s["title"], "submitted", "",
                                apply_url=s["apply_url"])
        self.assertTrue(attempts.is_blocked(QUEUE[0]))
        self.assertFalse(attempts.is_blocked(QUEUE[2]))


class TestRejected(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        sent = d / "sent.jsonl"
        sent.write_text("".join(json.dumps(r) + "\n" for r in SENT), encoding="utf-8")
        for p in (mock.patch.object(responses, "PATH", d / "responses.jsonl"),
                  mock.patch.object(responses, "SENT", sent)):
            p.start()
            self.addCleanup(p.stop)
        responses.record([
            {"message_id": "a", "company": "Initrode", "status": "rejected",
             "role": "Software Engineer - Summer Intern 2027"},
            {"message_id": "b", "company": "Initrode", "status": "rejected",
             "role": "Machine Learning Engineer - Summer Intern 2027"},
        ], "t")

    def test_rejected_job_keys(self):
        self.assertEqual(responses.rejected_job_keys(),
                         {"wd:gbx:482201": "Initrode", "wd:gbx:482207": "Initrode"})

    def test_rejected_req_drops_under_another_company_name(self):
        kept, dropped = responses.filter_rejected(QUEUE)
        self.assertEqual([r["job_id"] for r in kept], ["wd::gbx::482999"])
        self.assertEqual([(r["job_id"], c) for r, c in dropped],
                         [("wd::gbx::482201", "Initrode"), ("wd::gbx::482207", "Initrode")])


class TestCacheKeys(unittest.TestCase):
    def test_legacy_slug_keys_are_upgraded_on_read(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "cache.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in [
            {"key": "wd:gbx:software-engineer---summer-intern-2027_482201-2", "job": None,
             "fetched_at": "2026-10-01"},
            {"key": "wd:acme:r100", "job": None, "fetched_at": "2026-10-01"},
            {"key": "wd:acme:software-engineer", "job": None, "fetched_at": "2026-10-01"},
        ]), encoding="utf-8")
        cache = wd.read_cache(path)
        self.assertEqual(sorted(cache), ["wd:acme:r100", "wd:acme:software-engineer", "wd:gbx:482201"])
        self.assertEqual(cache["wd:gbx:482201"]["key"], "wd:gbx:482201")
        self.assertIn(wd._cache_key(QUEUED_SWE), cache)


if __name__ == "__main__":
    unittest.main()
