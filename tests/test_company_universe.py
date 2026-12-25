"""Company universe: LCA aggregation, name keys, ATS detection. No network."""
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import requests

from jobbot import board_discovery
from jobbot import company_universe as cu
from jobbot import lca


class FakeResp:
    def __init__(self, status=200, body=None, text="", url=""):
        self.status_code = status
        self._body = body
        self.text = text if text else (json.dumps(body) if body is not None else "")
        self.url = url

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


class FakeSession:
    """Routes (method, url-prefix) to responses; records every call."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, **kw):
        self.calls.append((method, url))
        for (m, prefix), resp in self.routes.items():
            if m == method and url.startswith(prefix):
                return resp(url) if callable(resp) else resp
        return FakeResp(404, None, "nope", url)


def fast():
    return patch("jobbot.company_universe.random.uniform", return_value=0)


class TestLcaAggregate(unittest.TestCase):
    ROW = {"VISA_CLASS": "H-1B", "CASE_STATUS": "Certified", "SOC_CODE": "15-1252.00",
           "EMPLOYER_NAME": "Acme Robotics, Inc.", "PW_WAGE_LEVEL": "II", "SECONDARY_ENTITY": "No",
           "EMPLOYER_POC_EMAIL": "hr@acmerobotics.com", "JOB_TITLE": "Software Engineer",
           "TOTAL_WORKER_POSITIONS": "1", "H_1B_DEPENDENT": "No"}

    def rows(self, **over):
        return {**self.ROW, **over}

    def test_filters_visa_status_and_soc(self):
        rows = [self.rows(), self.rows(VISA_CLASS="E-3 Australian"), self.rows(CASE_STATUS="Denied"),
                self.rows(SOC_CODE="13-2011.00"), self.rows(CASE_STATUS="Certified - Withdrawn"),
                self.rows(SOC_CODE="15-2051.00", PW_WAGE_LEVEL="IV")]
        agg = lca.aggregate(rows, norm=cu.brand_key)
        e = agg["acmerobotics"]
        self.assertEqual(e["lca_tech"], 3)
        self.assertEqual(e["lca_tech_level12"], 2)
        self.assertEqual(e["domain"], "acmerobotics.com")

    def test_law_firm_domain_shared_by_many_employers_is_dropped(self):
        rows = [self.rows(EMPLOYER_NAME=f"Company {i}", EMPLOYER_POC_EMAIL=f"p{i}@biglaw.com")
                for i in range(lca.SHARED_DOMAIN_EMPLOYERS)]
        rows.append(self.rows(EMPLOYER_POC_EMAIL="someone@gmail.com"))
        agg = lca.aggregate(rows, norm=cu.brand_key)
        self.assertTrue(all(e["domain"] == "" for e in agg.values()))

    def test_third_party_share(self):
        rows = [self.rows(SECONDARY_ENTITY="Yes"), self.rows(SECONDARY_ENTITY="Yes"), self.rows()]
        e = lca.aggregate(rows, norm=cu.brand_key)["acmerobotics"]
        self.assertAlmostEqual(e["third_party_share"], 0.667, places=3)

    def test_streams_a_real_xlsx(self):
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(["CASE_STATUS", "VISA_CLASS", "SOC_CODE", "EMPLOYER_NAME", "UNUSED"])
        ws.append(["Certified", "H-1B", "15-1252.00", "Acme & Sons, LLC", "x"])
        ws.append(["Denied", "H-1B", "15-1252.00", "Other <Co>", "y"])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "lca.xlsx"
            wb.save(p)
            got = list(lca.iter_rows(str(p), chunk=64))
        self.assertEqual(got[0]["EMPLOYER_NAME"], "Acme & Sons, LLC")
        self.assertEqual(got[1]["EMPLOYER_NAME"], "Other <Co>")
        self.assertNotIn("UNUSED", got[0])


class TestNames(unittest.TestCase):
    def test_brand_key_merges_legal_entities(self):
        for name in ("Amazon.com Services LLC", "AMAZON WEB SERVICES, INC.", "Amazon Development Center U.S., Inc.",
                     "Amazon Data Services, Inc"):
            self.assertEqual(cu.brand_key(name), "amazon", name)
        self.assertEqual(cu.brand_key("Meta Platforms, Inc"), "meta")
        self.assertEqual(cu.brand_key("Capital One Services, LLC"), "capitalone")
        self.assertEqual(cu.brand_key("Capital One, National Association"), "capitalone")
        self.assertEqual(cu.brand_key("Fidelity Technology Group, LLC d/b/a Fidelity Investments"),
                         "fidelityinvestments")      # the trade name is the brand
        self.assertEqual(cu.brand_key("People Center, Inc. d/b/a Rippling"), "rippling")
        self.assertEqual(cu.brand_key("Anthropic, PBC"), "anthropic")
        self.assertEqual(cu.brand_key("Bank of America N.A."), "bankofamerica")

    def test_distinguishing_words_are_kept(self):
        # Lucid Software and Lucid Group (the carmaker) are different companies.
        self.assertNotEqual(cu.brand_key("Lucid Software Inc"), cu.brand_key("Lucid Group, Inc."))

    def test_brand_key_never_strips_to_nothing(self):
        self.assertEqual(cu.brand_key("Services LLC"), "services")
        self.assertEqual(cu.brand_key("X Corp"), "xcorp")

    def test_display_name(self):
        self.assertEqual(cu.display_name("GOOGLE LLC"), "Google")
        self.assertEqual(cu.display_name("Stripe, Inc."), "Stripe")


class TestScan(unittest.TestCase):
    def test_workday_from_url(self):
        w = cu.workday_from_url("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/x_1")
        self.assertEqual(w, {"tenant": "nvidia", "host": "nvidia.wd5.myworkdayjobs.com",
                             "site": "NVIDIAExternalCareerSite"})
        w = cu.workday_from_url("https://wd3.myworkdaysite.com/recruiting/acme/Careers/job/1")
        self.assertEqual((w["tenant"], w["site"]), ("acme", "Careers"))

    def test_scan_ats_finds_embedded_boards(self):
        html = ('<script src="https://boards.greenhouse.io/embed/job_board/js?for=acme"></script>'
                '<a href="https://jobs.lever.co/acme/123">'
                '<a href="https://acme.wd1.myworkdayjobs.com/External">'
                '<a href="https://careers.smartrecruiters.com/AcmeCorp">'
                '<a href="https://recruiting.paylocity.com/x">')
        hits = cu.scan_ats(html)
        self.assertIn(("gh", "acme"), hits)
        self.assertIn(("lv", "acme"), hits)
        self.assertIn(("workday", "acme.wd1.myworkdayjobs.com/External"), hits)
        self.assertIn(("smartrecruiters", "AcmeCorp"), hits)
        self.assertIn(("paylocity", "recruiting.paylocity.com"), hits)

    def test_scan_ats_is_linear_on_huge_alphanumeric_runs(self):
        # 2026-09-27: a careers page with ~1 MB of inline base64 made the
        # `([a-z0-9-]+)\.icims\.com` search quadratic and stalled detection.
        import time
        page = "A" * 1_500_000 + " https://acme.icims.com/jobs " + "b" * 1_500_000
        t = time.monotonic()
        self.assertEqual(cu.scan_ats(page), [("icims", "acme")])
        self.assertLess(time.monotonic() - t, 2.0)

    def test_scan_ats_skips_non_slugs(self):
        self.assertNotIn(("gh", "embed"), cu.scan_ats("https://boards.greenhouse.io/embed/foo"))


class TestBuild(unittest.TestCase):
    LCA = {"employers": {
        "a": {"name": "Amazon.com Services LLC", "lca_tech": 100, "lca_tech_level12": 60,
              "third_party_share": 0.0, "domain": "amazon.com"},
        "b": {"name": "Amazon Web Services, Inc.", "lca_tech": 50, "lca_tech_level12": 10,
              "third_party_share": 0.0, "domain": ""},
        "c": {"name": "Bodyshop Consulting Inc", "lca_tech": 40, "lca_tech_level12": 30,
              "third_party_share": 0.9, "domain": "fragomen.com"},
        "d": {"name": "Tiny LLC", "lca_tech": 2, "lca_tech_level12": 0, "third_party_share": 0.0, "domain": ""},
    }}
    LISTS = {"sp500": [{"name": "Amazon", "ticker": "AMZN", "sector": "Consumer Discretionary"},
                       {"name": "3M", "ticker": "MMM", "sector": "Industrials"}],
             "curated": [{"name": "Jane Street", "domain": "janestreet.com", "category": "quant"}]}

    def test_merges_sources_by_brand(self):
        uni = {e["key"]: e for e in cu.build(self.LCA, self.LISTS, min_lca=5, lca_label="FY2026Q3")}
        amzn = uni["amazon"]
        self.assertEqual(amzn["h1b_lca_tech"], 150)
        self.assertEqual(amzn["sources"], ["dol_lca_fy2026q3", "sp500"])
        self.assertEqual(amzn["domain"], "amazon.com")
        self.assertNotIn("tiny", uni)                      # under min_lca
        self.assertIn("3m", uni)                            # S&P without LCA still in
        self.assertEqual(uni["janestreet"]["sources"], ["curated:quant"])
        self.assertTrue(uni["bodyshopconsulting"]["staffing_like"])
        self.assertEqual(uni["bodyshopconsulting"]["domain"], "")   # law-firm domain does not fit


    def test_curated_joins_legal_name_by_prefix_only_when_safe(self):
        lca_rows = {"employers": {
            "p": {"name": "Palantir Technologies Inc.", "lca_tech": 30, "lca_tech_level12": 1,
                  "third_party_share": 0.0, "domain": ""},
            "m": {"name": "Millennium Software Inc", "lca_tech": 20, "lca_tech_level12": 1,
                  "third_party_share": 0.9, "domain": "millenniumsoft.com"},
            "h": {"name": "Harvey Nash Inc", "lca_tech": 20, "lca_tech_level12": 1,
                  "third_party_share": 0.9, "domain": ""},
        }}
        lists = {"curated": [{"name": "Palantir", "domain": "palantir.com", "category": "tech"},
                             {"name": "Millennium", "domain": "mlp.com", "category": "quant"},
                             {"name": "Harvey", "domain": "harvey.ai", "category": "tech"}]}
        uni = {e["key"]: e for e in cu.build(lca_rows, lists, min_lca=5)}
        self.assertEqual(uni["palantirtechnologies"]["aliases"], ["palantir"])
        self.assertEqual(uni["palantirtechnologies"]["name"], "Palantir")
        self.assertEqual(uni["millennium"]["h1b_lca_tech"], 0)     # the fund, not the staffing firm
        self.assertEqual(uni["harvey"]["h1b_lca_tech"], 0)


class TestLookupKeys(unittest.TestCase):
    def test_entity_words_dropped_for_feed_lookup(self):
        self.assertIn("uber", cu.lookup_keys({"name": "Uber Technologies", "key": "ubertechnologies"}))
        self.assertIn("visa", cu.lookup_keys({"name": "Visa Technology & Operations", "key": "visatechnologyandoperations"}))
        self.assertNotIn("lucid", cu.lookup_keys({"name": "Lucid Software", "key": "lucidsoftware"}))


class TestSameCompany(unittest.TestCase):
    def test_domains_decide_when_both_known(self):
        e = {"name": "Genesis", "key": "genesis", "domain": "genesis10.com"}
        self.assertFalse(cu.same_company(e, "Genesis", "https://genesis.ai"))
        self.assertTrue(cu.same_company(e, "Genesis 10", "https://www.genesis10.com/"))

    def test_brand_key_or_alias(self):
        e = {"name": "Robinhood Markets", "key": "robinhoodmarkets", "aliases": ["robinhood"], "domain": ""}
        self.assertTrue(cu.same_company(e, "Robinhood"))
        self.assertFalse(cu.same_company(e, "Robin"))

    def test_prefix_needs_domain_label(self):
        e = {"name": "Crusoe Energy Systems", "key": "crusoeenergysystems", "domain": "crusoe.ai"}
        self.assertTrue(cu.same_company(e, "Crusoe"))
        e2 = {"name": "Genesis Healthcare", "key": "genesishealthcare", "domain": ""}
        self.assertFalse(cu.same_company(e2, "Genesis"))


class TestHttpGuard(unittest.TestCase):
    def test_real_session_refused_under_test_runner(self):
        with patch.object(cu._session, "request") as req:
            # _session is still a real Session: the guard must not call it.
            self.assertIsNone(cu._http("GET", "https://boards-api.greenhouse.io/v1/boards/x"))
            req.assert_not_called()
        self.assertIsInstance(cu._session, requests.Session)

    def test_retries_on_429(self):
        seq = [FakeResp(429, {}), FakeResp(200, {"ok": 1})]
        fs = FakeSession({("GET", "https://x.test/"): lambda url: seq.pop(0)})
        with patch.object(cu, "_session", fs), fast(), patch("jobbot.company_universe.time.sleep"):
            r = cu._http("GET", "https://x.test/a")
        self.assertEqual(r.json(), {"ok": 1})
        self.assertEqual(len(fs.calls), 2)


class TestDetect(unittest.TestCase):
    def entry(self, name, domain="", key=None):
        return {"name": name, "key": key or cu.brand_key(name), "domain": domain}

    def test_api_probe_greenhouse_validated_by_name(self):
        fs = FakeSession({
            ("GET", "https://boards-api.greenhouse.io/v1/boards/acmerobotics/jobs"): FakeResp(200, {"jobs": [{}, {}]}),
            ("GET", "https://boards-api.greenhouse.io/v1/boards/acmerobotics"): FakeResp(200, {"name": "Acme Robotics"}),
        })
        with patch.object(cu, "_session", fs), fast():
            res = cu.detect(self.entry("Acme Robotics", "acmerobotics.com"), {}, {})
        self.assertEqual((res["ats"], res["board"], res["evidence"], res["jobs"]), ("gh", "acmerobotics", "api", 2))

    def test_api_probe_rejects_other_company_on_same_slug(self):
        fs = FakeSession({
            ("GET", "https://boards-api.greenhouse.io/v1/boards/"): FakeResp(200, {"name": "Someone Else", "jobs": [{}]}),
        })
        with patch.object(cu, "_session", fs), fast():
            res = cu.detect(self.entry("Acme Robotics"), {}, {})
        self.assertEqual(res["ats"], "unknown")

    def test_lever_slug_must_match_known_domain(self):
        posting = [{"descriptionPlain": "Genesis builds robots", "text": "SWE"}]
        fs = FakeSession({("GET", "https://api.lever.co/v0/postings/genesis"): FakeResp(200, posting)})
        with patch.object(cu, "_session", fs), fast():
            staffing = {"name": "Genesis", "key": "genesis", "domain": "genesis10.com"}
            self.assertEqual(cu.probe_lv("genesis", staffing), 0)
            robots = {"name": "Genesis", "key": "genesis", "domain": "genesis.ai"}
            self.assertEqual(cu.probe_lv("genesis", robots), 1)

    def test_feed_workday_counts_open_jobs(self):
        feed = {"bigbank": Counter({("workday", "bigbank.wd5.myworkdayjobs.com/External"): 7})}
        fs = FakeSession({("POST", "https://bigbank.wd5.myworkdayjobs.com/wday/cxs/bigbank/External/jobs"):
                          FakeResp(200, {"total": 321})})
        with patch.object(cu, "_session", fs), fast():
            res = cu.detect(self.entry("Big Bank", key="bigbank"), feed, {})
        self.assertEqual((res["ats"], res["evidence"], res["jobs"]), ("workday", "feed", 321))
        self.assertFalse(any("greenhouse" in u for _m, u in fs.calls))   # no API probes wasted

    def test_careers_page_workday_confirmed_by_cxs(self):
        page = '<a href="https://globex.wd1.myworkdayjobs.com/en-US/GlobexCareers">Jobs</a>'
        fs = FakeSession({
            ("GET", "https://www.globex.com/careers"): FakeResp(200, None, page, "https://www.globex.com/careers"),
            ("POST", "https://globex.wd1.myworkdayjobs.com/wday/cxs/globex/GlobexCareers/jobs"): FakeResp(200, {"total": 12}),
        })
        with patch.object(cu, "_session", fs), fast():
            res = cu.detect(self.entry("Globex", "globex.com"), {}, {})
        self.assertEqual((res["ats"], res["board"], res["evidence"], res["jobs"]),
                         ("workday", "globex.wd1.myworkdayjobs.com/GlobexCareers", "careers", 12))

    def test_careers_page_other_ats_is_reported(self):
        page = '<a href="https://initech.icims.com/jobs">Jobs</a>'
        fs = FakeSession({("GET", "https://www.initech.com/careers"): FakeResp(200, None, page, "https://www.initech.com/careers")})
        with patch.object(cu, "_session", fs), fast():
            res = cu.detect(self.entry("Initech", "initech.com"), {}, {})
        self.assertEqual((res["ats"], res["board"]), ("icims", "initech"))

    def test_known_custom_sites_make_no_requests(self):
        fs = FakeSession({})
        with patch.object(cu, "_session", fs), fast():
            res = cu.detect(self.entry("Google", "google.com"), {}, {})
        self.assertEqual(res["ats"], "custom")
        self.assertEqual(fs.calls, [])


class TestRunDetect(unittest.TestCase):
    def test_offline_applies_cache_without_requests(self):
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "cache.json"
            import time as _t
            cache.write_text(json.dumps({"acme": {"ats": "gh", "board": "acme", "evidence": "api",
                                                  "jobs": 4, "at": _t.time()}}))
            fs = FakeSession({})
            uni = [{"name": "Acme", "key": "acme", "domain": ""}, {"name": "Beta", "key": "beta", "domain": ""}]
            with patch.object(cu, "PROBE_CACHE_PATH", cache), patch.object(cu, "_session", fs), \
                 patch.object(cu, "known_slugs", return_value={"gh": set(), "lv": set(), "as": set()}):
                cu.run_detect(uni, data_dir=Path(d), probe=False)
            self.assertEqual(fs.calls, [])
            self.assertEqual((uni[0]["ats"], uni[0]["ats_jobs"], uni[0]["already_crawled"]), ("gh", 4, False))
            self.assertNotIn("ats", uni[1])


class TestOutputs(unittest.TestCase):
    def test_derived_outputs(self):
        uni = [
            {"name": "Acme", "ats": "gh", "board": "acme", "ats_jobs": 3},
            {"name": "Empty", "ats": "gh", "board": "empty", "ats_jobs": 0},
            {"name": "Globex", "ats": "workday", "board": "globex.wd1.myworkdayjobs.com/GlobexCareers",
             "ats_evidence": "careers", "ats_jobs": 12, "h1b_lca_tech": 40},
            {"name": "Globex 2", "ats": "workday", "board": "globex.wd1.myworkdayjobs.com/GlobexCareers"},
            {"name": "Site", "ats": "workday", "board": "wd3.myworkdaysite.com/acme/Careers"},
        ]
        slugs, wd = cu.derived_outputs(uni)
        self.assertEqual(slugs, {"gh": ["acme"], "lv": [], "as": [], "sr": [], "wk": []})
        self.assertEqual(len(wd), 2)
        self.assertEqual({k: wd[0][k] for k in ("tenant", "host", "site", "company", "source")},
                         {"tenant": "globex", "host": "globex.wd1.myworkdayjobs.com", "site": "GlobexCareers",
                          "company": "Globex", "source": "company_universe:careers"})
        self.assertEqual((wd[1]["tenant"], wd[1]["host"], wd[1]["site"]), ("acme", "wd3.myworkdaysite.com", "Careers"))

    def test_merge_workday_adds_only_new_sites(self):
        from jobbot import workday_source as wd

        with tempfile.TemporaryDirectory() as d:
            reg = Path(d) / "workday_tenants.json"
            wd.save_registry([{"tenant": "nvidia", "host": "nvidia.wd5.myworkdayjobs.com",
                               "site": "NVIDIAExternalCareerSite", "company": "NVIDIA", "source": "queue",
                               "added": "2026-09-27", "status": "ok", "checked": "2026-09-27",
                               "jobs_total": 2000}], reg)
            rows = [{"tenant": "nvidia", "host": "nvidia.wd5.myworkdayjobs.com", "site": "nvidiaexternalcareersite",
                     "company": "Nvidia Corp", "source": "company_universe:feed", "jobs_total": 5},
                    {"tenant": "globex", "host": "globex.wd1.myworkdayjobs.com", "site": "GlobexCareers",
                     "company": "Globex", "source": "company_universe:careers", "jobs_total": 12},
                    {"tenant": "initech", "host": "initech.wd3.myworkdayjobs.com", "site": "Jobs",
                     "company": "Initech", "source": "company_universe:feed", "jobs_total": 0}]
            self.assertEqual(cu.merge_workday(rows, path=reg), 2)
            got = {e["tenant"]: e for e in wd.load_registry(reg)}
        self.assertEqual(got["nvidia"]["company"], "NVIDIA")          # existing entry untouched
        self.assertEqual(got["nvidia"]["jobs_total"], 2000)
        self.assertEqual((got["globex"]["status"], got["globex"]["jobs_total"]), ("ok", 12))
        self.assertEqual((got["initech"]["status"], got["initech"]["jobs_total"]), ("unchecked", None))
        self.assertEqual(got["globex"]["source"], "company_universe:careers")

    def test_board_discovery_merges_universe_slugs(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "universe_slugs.json"
            p.write_text(json.dumps({"gh": ["bigco"], "lv": [], "as": ["Other Co"]}))
            with patch.object(cu, "SLUGS_PATH", p), \
                 patch.object(board_discovery, "_discover", return_value=[]), \
                 patch.object(board_discovery, "_portfolio", return_value=[]), \
                 patch.object(board_discovery.config, "GREENHOUSE_DISCOVER_BOARDS", True), \
                 patch.object(board_discovery.config, "ASHBY_DISCOVER_BOARDS", True):
                self.assertIn("bigco", board_discovery.greenhouse_boards())
                self.assertIn("Other Co", board_discovery.ashby_boards())

    def test_missing_slug_file_is_empty(self):
        with patch.object(cu, "SLUGS_PATH", Path("/nonexistent/universe_slugs.json")):
            self.assertEqual(cu.load_universe_slugs(), {"gh": [], "lv": [], "as": [], "sr": [], "wk": []})

    def test_shipped_files_parse(self):
        meta, companies = cu.load_universe()
        self.assertTrue(companies)
        self.assertTrue(all("name" in c and "key" in c for c in companies))
        lists = json.loads(cu.LISTS_PATH.read_text())
        self.assertGreater(len(lists["sp500"]), 400)
        slugs = cu.load_universe_slugs()
        self.assertEqual(set(slugs), {"gh", "lv", "as", "sr", "wk"})


if __name__ == "__main__":
    unittest.main()
