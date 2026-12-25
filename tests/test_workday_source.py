"""Direct Workday discovery (jobbot/workday_source.py). Mocked HTTP only.

The module refuses the network under a test runner (`_http` raises), so a test
that forgets to patch cannot reach a real Workday tenant.
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobbot import early_career, personal_config, run_personal, workday_source as wd

US = {"id": wd.US_COUNTRY_ID, "descriptor": "United States of America"}
GERMANY = {"id": "c4f78be1a8f14da0ab49ce1162348a5e", "descriptor": "Germany"}


class _Resp:
    def __init__(self, status: int, payload=None, headers=None):
        self.status_code = status
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeWorkday:
    """A tiny in-memory Workday: sites -> postings, plus request log."""

    def __init__(self):
        self.sites: dict[str, list[dict]] = {}   # cxs base -> postings
        self.details: dict[str, dict] = {}       # cxs base + path -> jobPostingInfo
        self.status: dict[str, int] = {}         # cxs base -> forced status
        self.calls: list[tuple[str, str, dict | None]] = []

    def add_site(self, entry, postings, infos):
        base = wd.cxs_base(entry)
        self.sites[base] = postings
        for p, info in zip(postings, infos):
            if info is not None:
                self.details[base + p["externalPath"]] = info

    def __call__(self, method, url, body=None):
        self.calls.append((method, url, body))
        if method == "POST" and url.endswith("/jobs"):
            base = url[: -len("/jobs")]
            if base in self.status:
                return _Resp(self.status[base])
            if base not in self.sites:
                return _Resp(404)
            text = (body or {}).get("searchText", "").lower()
            hits = [p for p in self.sites[base]
                    if not text or any(w in p["title"].lower() for w in text.split())]
            off, lim = body.get("offset", 0), body.get("limit", 20)
            return _Resp(200, {"total": len(hits) if off == 0 else 0,
                               "jobPostings": hits[off:off + lim]})
        if method == "GET" and url in self.details:
            return _Resp(200, {"jobPostingInfo": self.details[url]})
        return _Resp(404)

    def n(self, method):
        return sum(1 for m, _u, _b in self.calls if m == method)


def _entry(tenant="acme", site="External", company="Acme Corp", dc="wd5"):
    return {"tenant": tenant, "host": f"{tenant}.{dc}.myworkdayjobs.com", "site": site,
            "company": company, "source": "curated", "status": "ok", "jobs_total": 3}


def _posting(title, slug, loc="US, CA, San Jose"):
    return {"title": title, "externalPath": f"/job/San-Jose/{slug}", "locationsText": loc,
            "postedOn": "Posted 2 Days Ago", "bulletFields": [slug.rsplit("_", 1)[-1]]}


def _info(entry, title, slug, country=US, loc="US, CA, San Jose", start="2026-09-20", extra=None):
    return {
        "title": title, "jobDescription": "<p>We build <b>things</b>.</p><ul><li>Python</li></ul>"
                                          "<p>Graduating 2027.</p>",
        "location": loc, "startDate": start, "timeType": "Full time",
        "jobReqId": slug.rsplit("_", 1)[-1], "country": country,
        "externalUrl": f"https://{entry['host']}/{entry['site']}/job/San-Jose/{slug}",
        "additionalLocations": extra or [],
    }


class _Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeWorkday()
        patches = [
            mock.patch.object(wd, "_http", self.fake),
            mock.patch.object(wd, "_sleep", lambda s: None),
            mock.patch.object(wd, "_SPACING", (0.0, 0.0)),
            mock.patch.object(personal_config, "WORKDAY_POSTED_WITHIN_DAYS", 0),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.tmp = Path(tempfile.mkdtemp())
        self.cache = self.tmp / "cache.jsonl"
        wd._gates.clear()


class TestNetworkGuard(unittest.TestCase):
    def test_real_http_refused_under_test_runner(self):
        with self.assertRaises(RuntimeError):
            wd._http("POST", "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs", {})

    def test_fetch_jobs_without_entries_does_nothing_under_tests(self):
        with mock.patch.object(wd, "_http", side_effect=AssertionError("network")):
            self.assertEqual(wd.fetch_jobs(), [])


class TestParseUrl(unittest.TestCase):
    def test_locale_prefixed_posting(self):
        got = wd.parse_url("https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/"
                           "job/US-CA-Santa-Clara/DFT-Engineer_JR2016865/apply")
        self.assertEqual(got, {"tenant": "nvidia", "host": "nvidia.wd5.myworkdayjobs.com",
                               "site": "NVIDIAExternalCareerSite",
                               "path": "/job/US-CA-Santa-Clara/DFT-Engineer_JR2016865"})

    def test_myworkdaysite_shape(self):
        got = wd.parse_url("https://wd5.myworkdaysite.com/recruiting/microchiphr/External/job/"
                           "CO---Boulder/Engineer_R2226-25")
        self.assertEqual((got["tenant"], got["host"], got["site"]),
                         ("microchiphr", "wd5.myworkdaysite.com", "External"))
        self.assertEqual(wd.cxs_base(got), "https://wd5.myworkdaysite.com/wday/cxs/microchiphr/External")
        self.assertEqual(wd.public_url(got, got["path"]),
                         "https://wd5.myworkdaysite.com/recruiting/microchiphr/External/job/CO---Boulder/Engineer_R2226-25")

    def test_site_root_and_rejects(self):
        self.assertEqual(wd.parse_url("https://adobe.wd5.myworkdayjobs.com/external_experienced")["path"], "")
        self.assertIsNone(wd.parse_url("https://acme.wd5.myworkdayjobs.com"))
        self.assertIsNone(wd.parse_url("https://job-boards.greenhouse.io/acme/jobs/1"))
        self.assertIsNone(wd.parse_url("https://acme.wd5.myworkdayjobs.com/en-US/"))

    def test_req_keys_match_across_url_variants(self):
        direct = {"apply_url": "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/"
                               "US-CA-Santa-Clara/Security-Architect_JR2026387",
                  "req_id": "JR2026387", "workday_tenant": "nvidia"}
        community = {"apply_url": "https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/"
                                  "job/US-CA-Remote/Security-Architect_JR2026387-1"}
        self.assertTrue(wd.row_keys(community) & wd.direct_keys([direct]))
        other = {"apply_url": "https://nvidia.wd5.myworkdayjobs.com/en-US/x/job/a/Other_JR1"}
        self.assertFalse(wd.row_keys(other) & wd.direct_keys([direct]))


class TestFilters(unittest.TestCase):
    def test_title_rank(self):
        self.assertEqual(wd.title_rank("Software Engineer Intern - Summer 2027"), 2)
        self.assertEqual(wd.title_rank("Data Scientist - New Grad"), 2)
        self.assertEqual(wd.title_rank("Merchandising Intern - Summer 2027"), 0)
        self.assertEqual(wd.title_rank("Software Engineer I"), 1)
        self.assertEqual(wd.title_rank("Associate Data Scientist"), 1)
        self.assertEqual(wd.title_rank("Software Engineer"), 0)      # unlevelled at a big employer
        self.assertEqual(wd.title_rank("Software Engineer II"), 0)
        self.assertEqual(wd.title_rank("Senior Software Engineer"), 0)

    def test_listing_location(self):
        self.assertTrue(wd.maybe_us("US, CA, Santa Clara"))
        self.assertTrue(wd.maybe_us("3 Locations"))
        self.assertFalse(wd.maybe_us("Berlin, Germany"))

    def test_detail_location(self):
        e = _entry()
        self.assertEqual(wd._us_location(_info(e, "t", "s_1")), "US, CA, San Jose")
        self.assertEqual(wd._us_location(_info(e, "t", "s_1", loc="Headquarters")),
                         "Headquarters, United States")
        self.assertIsNone(wd._us_location(_info(e, "t", "s_1", country=GERMANY, loc="Berlin")))
        # Primary abroad, but also open in the US.
        self.assertEqual(wd._us_location(_info(e, "t", "s_1", country=GERMANY, loc="Berlin",
                                               extra=["Austin, TX"])), "Austin, TX")

    def test_html_to_text_keeps_structure(self):
        self.assertEqual(wd.html_to_text("<p>A&amp;B</p><ul><li>x</li><li>y</li></ul>"), "A&B\n- x\n- y")

    def test_posted_date(self):
        import datetime as dt
        today = dt.date(2026, 9, 27)
        self.assertEqual(wd.posted_date({"startDate": "2026-09-01"}, today), "2026-09-01")
        self.assertEqual(wd.posted_date({"postedOn": "Posted 3 Days Ago"}, today), "2026-09-24")
        self.assertEqual(wd.posted_date({"postedOn": "Posted Today"}, today), "2026-09-27")


class TestRowSchema(unittest.TestCase):
    def test_job_from_detail(self):
        e = _entry()
        row = wd.job_from_detail(e, _info(e, "Software Engineer Intern", "SWE-Intern_R100"),
                                 "/job/San-Jose/SWE-Intern_R100")
        self.assertEqual(row["job_id"], "wd::acme::R100")
        self.assertEqual(row["source"], "workday")
        self.assertEqual(row["portal"], "workday")
        self.assertEqual(row["description_source"], "workday_cxs")
        self.assertEqual(row["company"], "Acme Corp")
        self.assertEqual(row["apply_url"], "https://acme.wd5.myworkdayjobs.com/External/job/San-Jose/SWE-Intern_R100")
        self.assertEqual(row["date_posted"], "2026-09-20")
        self.assertIn("Graduating 2027.", row["description"])
        self.assertNotIn("<", row["description"])
        for key in ("title", "location", "arrangement", "sponsorship", "commitment"):
            self.assertIn(key, row)


class TestCrawl(_Base):
    def test_small_site_is_listed_in_full_and_filtered(self):
        e = _entry()
        posts = [_posting("Software Engineer Intern", "SWE-Intern_R1"),
                 _posting("Senior Staff Engineer", "Staff_R2"),
                 _posting("Data Scientist Intern", "DS-Intern_R3", loc="Berlin, Germany"),
                 _posting("Machine Learning Engineer - New Grad", "MLE_R4", loc="2 Locations")]
        infos = [_info(e, p["title"], p["externalPath"].rsplit("/", 1)[-1]) for p in posts]
        infos[3] = _info(e, posts[3]["title"], "MLE_R4", country=GERMANY, loc="Toronto",
                         extra=["Munich, Germany"])  # both locations abroad
        self.fake.add_site(e, posts, infos)
        rows = wd.fetch_jobs([e], cache_path=self.cache, workers=1)
        self.assertEqual([r["job_id"] for r in rows], ["wd::acme::R1"])
        self.assertTrue(rows[0]["description"])
        # One empty search (small site, listed in full), details only for the
        # two title+location candidates -- never for the Staff or Germany rows.
        self.assertEqual(self.fake.n("POST"), 1)
        self.assertEqual(self.fake.n("GET"), 2)

    def test_large_site_searched_per_term(self):
        e = _entry()
        posts = [_posting(f"Warehouse Associate {i}", f"W_{i}X") for i in range(120)]
        posts.append(_posting("Software Engineer Intern", "SWE_R9"))
        self.fake.add_site(e, posts, [None] * 120 + [_info(e, "Software Engineer Intern", "SWE_R9")])
        with mock.patch.object(personal_config, "WORKDAY_LIST_ALL_MAX", 100):
            rows = wd.fetch_jobs([e], terms=["intern", "new grad"], cache_path=self.cache)
        self.assertEqual([r["title"] for r in rows], ["Software Engineer Intern"])
        texts = [b["searchText"] for m, _u, b in self.fake.calls if m == "POST"]
        self.assertEqual(texts[0], "")
        self.assertIn("intern", texts)
        self.assertIn("new grad", texts)

    def test_cache_prevents_refetch(self):
        e = _entry()
        posts = [_posting("Software Engineer Intern", "SWE_R1")]
        self.fake.add_site(e, posts, [_info(e, posts[0]["title"], "SWE_R1")])
        wd.fetch_jobs([e], cache_path=self.cache)
        self.assertEqual(self.fake.n("GET"), 1)
        rows = wd.fetch_jobs([e], cache_path=self.cache)
        self.assertEqual(self.fake.n("GET"), 1)  # served from data/workday_cache.jsonl
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["description"])

    def test_dead_tenant_does_not_cost_the_others(self):
        good, bad = _entry("acme"), _entry("gone")
        self.fake.status[wd.cxs_base(bad)] = 422
        posts = [_posting("Software Engineer Intern", "SWE_R1")]
        self.fake.add_site(good, posts, [_info(good, posts[0]["title"], "SWE_R1")])
        rows = wd.fetch_jobs([bad, good], cache_path=self.cache)
        self.assertEqual(len(rows), 1)
        self.assertEqual(wd.last_summary["tenants_failed"], 1)
        self.assertEqual(wd.last_summary["tenants_ok"], 1)
        self.assertIn("gone/External", wd.last_summary["failed"])

    def test_dead_and_empty_registry_entries_are_skipped(self):
        dead, empty = dict(_entry("a"), status="dead"), dict(_entry("b"), jobs_total=0)
        self.assertEqual(wd.fetch_jobs([dead, empty], cache_path=self.cache), [])
        self.assertEqual(self.fake.calls, [])

    def test_zero_budget_crawls_nothing(self):
        e = _entry()
        self.fake.add_site(e, [_posting("Software Engineer Intern", "S_R1")], [None])
        self.assertEqual(wd.fetch_jobs([e], budget_sec=0, cache_path=self.cache), [])
        self.assertEqual(self.fake.calls, [])

    def test_retries_transient_errors(self):
        e = _entry()
        posts = [_posting("Software Engineer Intern", "SWE_R1")]
        self.fake.add_site(e, posts, [_info(e, posts[0]["title"], "SWE_R1")])
        flaky = iter([_Resp(503), _Resp(429, headers={"Retry-After": "1"})])

        def http(method, url, body=None):
            try:
                return next(flaky)
            except StopIteration:
                return self.fake(method, url, body)

        with mock.patch.object(wd, "_http", http):
            rows = wd.fetch_jobs([e], cache_path=self.cache)
        self.assertEqual(len(rows), 1)

    def test_stale_postings_dropped(self):
        e = _entry()
        posts = [_posting("Software Engineer Intern", "SWE_R1"), _posting("Data Science Intern", "DS_R2")]
        self.fake.add_site(e, posts, [_info(e, posts[0]["title"], "SWE_R1", start="2020-01-01"),
                                      _info(e, posts[1]["title"], "DS_R2", start="2099-01-01")])
        with mock.patch.object(personal_config, "WORKDAY_POSTED_WITHIN_DAYS", 60):
            rows = wd.fetch_jobs([e], cache_path=self.cache)
        self.assertEqual([r["job_id"] for r in rows], ["wd::acme::R2"])


class TestFillDescriptions(_Base):
    def test_fills_community_rows_and_leaves_unobtainable_empty(self):
        e = _entry("nvidia", "NVIDIAExternalCareerSite", "NVIDIA")
        posts = [_posting("DFT Engineer - New College Grad", "DFT_JR1")]
        self.fake.add_site(e, posts, [_info(e, posts[0]["title"], "DFT_JR1")])
        rows = [
            {"job_id": "simplify::1", "apply_url": "https://nvidia.wd5.myworkdayjobs.com/en-US/"
                                                  "NVIDIAExternalCareerSite/job/San-Jose/DFT_JR1"},
            {"job_id": "simplify::2", "apply_url": "https://nvidia.wd5.myworkdayjobs.com/en-US/"
                                                  "NVIDIAExternalCareerSite/job/San-Jose/Closed_JR2"},
            {"job_id": "gh-3", "apply_url": "https://job-boards.greenhouse.io/x/jobs/3"},
            {"job_id": "gh-4", "apply_url": "https://acme.wd5.myworkdayjobs.com/External/job/a/b_1",
             "description": "already here"},
        ]
        counts = wd.fill_descriptions(rows, cache_path=self.cache)
        self.assertIn("Graduating 2027.", rows[0]["description"])
        self.assertEqual(rows[0]["description_source"], "workday_cxs")
        self.assertNotIn("description", rows[1])
        self.assertNotIn("description", rows[2])
        self.assertEqual(rows[3]["description"], "already here")
        self.assertEqual(counts["filled"], 1)
        self.assertEqual(counts["failed"], 1)
        self.assertEqual(self.fake.n("GET"), 2)  # never re-fetched the one it already had
        # Second pass: served from the cache the crawl shares.
        again = [{"job_id": "z", "apply_url": rows[0]["apply_url"]}]
        wd.fill_descriptions(again, cache_path=self.cache)
        self.assertEqual(self.fake.n("GET"), 2)
        self.assertEqual(again[0]["description_source"], "workday_cxs")


class TestRankerFill(unittest.TestCase):
    """ranker.fill_descriptions hands Workday rows to workday_source."""

    def test_workday_rows_filled_before_ranking(self):
        from jobbot import ranker

        rows = [
            {"job_id": "wd::acme::R1", "apply_url": "https://acme.wd5.myworkdayjobs.com/External/job/a/b_R1",
             "description": "direct crawl text", "description_source": "workday_cxs"},
            {"job_id": "simplify::2", "apply_url": "https://acme.wd5.myworkdayjobs.com/en-US/External/job/a/c_R2"},
            {"job_id": "simplify::3", "apply_url": "https://acme.wd5.myworkdayjobs.com/en-US/External/job/a/d_R3"},
        ]
        seen = []

        def fake_fill(wd_rows):
            seen.extend(r["job_id"] for r in wd_rows)
            wd_rows[0]["description"] = "fetched posting"

        with tempfile.TemporaryDirectory() as d:
            counts = ranker.fill_descriptions(rows, fetch=lambda rs, st: {}, cache_path=Path(d) / "c.jsonl",
                                              workday_fill=fake_fill)
        self.assertEqual(seen, ["simplify::2", "simplify::3"])  # never the direct row
        self.assertEqual([r["description_source"] for r in rows], ["workday_cxs", "workday_cxs", "none"])
        self.assertEqual(rows[1]["description"], "fetched posting")
        self.assertEqual(counts["workday_cxs"], 2)
        self.assertEqual(counts["none"], 1)  # unobtainable: the ranker's neutral prior


class TestRegistry(unittest.TestCase):
    def test_committed_registry_is_well_formed(self):
        reg = wd.load_registry()
        self.assertGreater(len(reg), 100)
        keys = set()
        for e in reg:
            for f in ("tenant", "host", "site", "company", "source", "status"):
                self.assertTrue(e.get(f), (f, e))
            self.assertIn(e["status"], ("ok", "dead", "unchecked"))
            self.assertIn(".myworkday", e["host"])
            self.assertNotIn(wd.entry_key(e), keys)
            keys.add(wd.entry_key(e))

    def test_add_tenants_merges_case_insensitively(self):
        path = Path(tempfile.mkdtemp()) / "reg.json"
        path.write_text(json.dumps({"version": 1, "tenants": []}))
        a = wd.make_entry("https://acme.wd1.myworkdayjobs.com/en-US/External/job/x/y_1",
                          company="Acme", source="h1b")
        reg, added = wd.add_tenants([a], path=path)
        self.assertEqual(added, 1)
        b = wd.make_entry("acme.wd1.myworkdayjobs.com", site="external", company="Acme Inc", source="f500")
        reg, added = wd.add_tenants([b], path=path)
        self.assertEqual(added, 0)
        self.assertEqual(len(wd.load_registry(path)), 1)
        self.assertEqual(wd.load_registry(path)[0]["source"], "h1b")
        self.assertIsNone(wd.make_entry("https://example.com/careers", site="x"))


class TestAdmission(unittest.TestCase):
    def test_direct_workday_rows_admitted_unlabeled_but_not_community_ones(self):
        url = "https://rtx.wd5.myworkdayjobs.com/External/job/x/Software-Engineer-I_R1"
        direct = {"title": "Software Engineer I", "apply_url": url, "source": "workday"}
        community = {"title": "Software Engineer I", "apply_url": url, "source": "simplify"}
        self.assertIsNotNone(early_career.admit(direct))
        self.assertIsNone(early_career.admit(community))


class TestDiscoverRows(unittest.TestCase):
    def test_direct_row_replaces_community_copy(self):
        url_c = ("https://nvidia.wd5.myworkdayjobs.com/en-US/nvidiaexternalcareersite/job/"
                 "US-CA-Santa-Clara/Software-Engineer-Intern_JR5-1")
        community = {"job_id": "simplify::9", "source": "simplify", "title": "Software Engineer Intern",
                     "company": "Nvidia", "apply_url": url_c, "location": "Santa Clara, CA",
                     "date_posted": "2026-09-26", "description": ""}
        direct = {"job_id": "wd::nvidia::JR5", "source": "workday", "portal": "workday",
                  "title": "Software Engineer Intern", "company": "NVIDIA",
                  "apply_url": "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/"
                               "US-CA-Santa-Clara/Software-Engineer-Intern_JR5",
                  "location": "US, CA, Santa Clara", "date_posted": "2026-09-20",
                  "description": "Full posting text.", "description_source": "workday_cxs",
                  "req_id": "JR5", "workday_tenant": "nvidia", "commitment": "Full time"}
        with mock.patch.object(run_personal.ats_client, "fetch_jobs", return_value=[]), \
                mock.patch.object(run_personal.simplify_source, "fetch_jobs", return_value=[community]), \
                mock.patch.object(run_personal.speedyapply_source, "fetch_jobs", return_value=[]), \
                mock.patch.object(run_personal.zshah_source, "fetch_jobs", return_value=[]), \
                mock.patch.object(run_personal.extra_source, "fetch_jobs", return_value=[]), \
                mock.patch.object(run_personal.waas_source, "fetch_jobs", return_value=[]), \
                mock.patch.object(run_personal.workday_source, "fetch_jobs", return_value=[direct]), \
                mock.patch.object(personal_config, "PERSONAL_USE_WORKDAY", True), \
                mock.patch("jobbot.rows.apply_sponsorship", return_value="unknown"), \
                mock.patch("jobbot.rows.lookup",
                           return_value={"company_size": "", "company_domain": ""}):
            rows = run_personal.discover_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["job_id"], "wd::nvidia::JR5")
        self.assertEqual(rows[0]["description"], "Full posting text.")
        self.assertEqual(rows[0]["description_source"], "workday_cxs")


if __name__ == "__main__":
    unittest.main()
