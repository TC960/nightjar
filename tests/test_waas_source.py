import html
import json
import time
import unittest
from unittest import mock

from jobbot import early_career, portals, waas_source


def _page_html(props: dict) -> str:
    """A page shaped like the board's: Inertia props in an HTML-escaped
    `data-page` attribute, with more markup after it."""
    blob = html.escape(json.dumps({"component": "x", "props": props}), quote=True)
    return f'<html><body><div id="app" data-page="{blob}"></div><p>after</p></body></html>'


def _brief(jid, title="Software Engineer", company="Acme", **kw):
    d = {"id": jid, "title": title, "companyName": company, "jobType": "Full-time",
         "location": "San Francisco, CA, US", "salary": "$100K - $150K",
         "companySlug": company.lower(), "companyBatch": "S26"}
    d.update(kw)
    return d


def _detail(jid, title="Software Engineer", company="Acme", *, location="San Francisco, CA, US",
            experience="Any (new grads ok)", visa="US citizen/visa only",
            desc="<p>Build things</p>", skills=("Python",), questions=()):
    return {
        "job": {"id": str(jid), "title": title, "location": location, "jobType": "Full-time",
                "salaryRange": "$100K - $150K", "minExperience": experience,
                "sponsorsVisa": visa, "skills": list(skills), "descriptionHtml": desc,
                "interviewProcessHtml": ""},
        "company": {"name": company, "slug": company.lower(), "batch": "S26",
                    "description": "does a thing"},
        "customQuestions": [{"label": q} for q in questions],
    }


class TestPortalRegistration(unittest.TestCase):
    """Without this, every WaaS row is dropped as non-applyable."""

    def test_waas_host_is_its_own_portal(self):
        self.assertEqual(portals.portal_of("https://www.workatastartup.com/jobs/123"), "waas")
        self.assertEqual(portals.portal_of("https://workatastartup.com/companies/acme"), "waas")

    def test_waas_is_applyable(self):
        self.assertTrue(portals.is_applyable("https://www.workatastartup.com/jobs/123"))

    def test_lookalike_host_is_not_waas(self):
        self.assertEqual(portals.portal_of("https://workatastartup.com.evil.com/x"), "other")

    def test_one_account_not_per_company(self):
        self.assertEqual(portals.tenant_of("https://www.workatastartup.com/jobs/123"), "")

    def test_existing_portals_unchanged(self):
        for url, want in (
            ("https://job-boards.greenhouse.io/acme/jobs/1", "greenhouse"),
            ("https://jobs.ashbyhq.com/initech/abc", "ashby"),
            ("https://jobs.lever.co/globex/abc", "lever"),
            ("https://acme.wd5.myworkdayjobs.com/x/job/y", "workday"),
            ("https://careers.amd.com/careers-home/jobs/1", "other"),
        ):
            self.assertEqual(portals.portal_of(url), want, url)


class TestEarlyCareerAdmitsWaas(unittest.TestCase):
    """A second, separate portal allowlist. On 2026-10-04 the source
    contributed 59 rows and exactly one reached the ranker: `early_career`
    rejected every WaaS row at its portal check, before the title was looked
    at. Both lists have to know about a new portal."""

    def test_waas_is_in_the_early_career_allowlist(self):
        self.assertIn("waas", early_career.PORTALS)

    def test_a_waas_newgrad_title_is_admitted(self):
        row = {"title": "Founding Engineer", "company": "Acme",
               "apply_url": "https://www.workatastartup.com/jobs/7",
               "description": "Build the product.", "source": "waas"}
        self.assertIsNotNone(early_career.admit(row))

    def test_a_waas_senior_title_is_still_rejected(self):
        row = {"title": "Senior Software Engineer, AI", "company": "Acme",
               "apply_url": "https://www.workatastartup.com/jobs/7",
               "description": "Build the product.", "source": "waas"}
        self.assertIsNone(early_career.admit(row))

    def test_the_other_portals_are_untouched(self):
        for p in ("ashby", "greenhouse", "lever"):
            self.assertIn(p, early_career.PORTALS)


class TestPageProps(unittest.TestCase):
    def test_parses_escaped_data_page_attribute(self):
        with mock.patch.object(waas_source, "_get",
                               return_value=_page_html({"jobs": [_brief(1)]})):
            props = waas_source.page_props("https://x")
        self.assertEqual(props["jobs"][0]["id"], 1)

    def test_markup_after_the_attribute_does_not_break_the_parse(self):
        """A `.*?` capture runs past the attribute and the JSON then fails --
        the attribute value is escaped, so `[^\"]*` is the exact rule."""
        with mock.patch.object(waas_source, "_get",
                               return_value=_page_html({"jobs": []}) + '<div data-page="junk">'):
            self.assertEqual(waas_source.page_props("https://x"), {"jobs": []})

    def test_no_attribute_yields_none(self):
        with mock.patch.object(waas_source, "_get", return_value="<html>nothing</html>"):
            self.assertIsNone(waas_source.page_props("https://x"))

    def test_dead_fetch_yields_none(self):
        with mock.patch.object(waas_source, "_get", return_value=None):
            self.assertIsNone(waas_source.page_props("https://x"))

    def test_browser_headers_are_sent(self):
        """Plain headers get HTTP 406 with an empty body from this host."""
        self.assertIn("Mozilla/5.0", waas_source.HEADERS["User-Agent"])
        self.assertIn("text/html", waas_source.HEADERS["Accept"])


class TestFetchJobs(unittest.TestCase):
    def setUp(self):
        waas_source.last_dropped = {}

    def _run(self, briefs, details, **kw):
        with mock.patch.object(waas_source, "listing", side_effect=lambda role: briefs), \
             mock.patch.object(waas_source, "job_detail",
                               side_effect=lambda jid: details.get(str(jid))), \
             mock.patch.object(waas_source, "_load_job_cache", return_value={}), \
             mock.patch.object(waas_source, "_save_job_cache"):
            return waas_source.fetch_jobs(roles=("eng",), **kw)

    def test_row_shape_matches_the_source_contract(self):
        rows = self._run([_brief(7)], {"7": _norm_detail("7")})
        self.assertEqual(len(rows), 1)
        for field in waas_source._FIELDS:
            self.assertIn(field, rows[0])
        self.assertEqual(set(rows[0]), set(waas_source._FIELDS))

    def test_job_id_and_apply_url(self):
        rows = self._run([_brief(7)], {"7": _norm_detail("7")})
        self.assertEqual(rows[0]["job_id"], "waas::7")
        self.assertEqual(rows[0]["apply_url"], "https://www.workatastartup.com/jobs/7")
        self.assertTrue(portals.is_applyable(rows[0]["apply_url"]))

    def test_apply_url_is_the_board_not_the_account_host(self):
        """account.ycombinator.com is not a registered portal; a row pointing
        there would be dropped as non-applyable."""
        rows = self._run([_brief(7, applyUrl="https://account.ycombinator.com/authenticate?x=1")],
                         {"7": _norm_detail("7")})
        self.assertNotIn("ycombinator.com", rows[0]["apply_url"])

    def test_source_label(self):
        self.assertEqual(self._run([_brief(7)], {"7": _norm_detail("7")})[0]["source"], "waas")

    def test_dedupes_across_role_filters(self):
        details = {"7": _norm_detail("7")}
        with mock.patch.object(waas_source, "listing", return_value=[_brief(7)]), \
             mock.patch.object(waas_source, "job_detail", side_effect=lambda j: details.get(str(j))), \
             mock.patch.object(waas_source, "_load_job_cache", return_value={}), \
             mock.patch.object(waas_source, "_save_job_cache"):
            rows = waas_source.fetch_jobs(roles=("eng", "science", ""))
        self.assertEqual(len(rows), 1)

    def test_description_carries_the_posting_questions(self):
        d = _detail("7", questions=("Why us?", "Hardest bug?"))
        rows = self._run([_brief(7)], {"7": _flatten(d)})
        self.assertIn("Why us?", rows[0]["description"])
        self.assertIn("Hardest bug?", rows[0]["description"])

    def test_description_is_text_not_html(self):
        d = _flatten(_detail("7", desc="<p>Build <b>things</b></p>"))
        rows = self._run([_brief(7)], {"7": d})
        self.assertIn("Build things", rows[0]["description"])
        self.assertNotIn("<b>", rows[0]["description"])

    def test_no_detail_page_drops_the_row_rather_than_guessing(self):
        rows = self._run([_brief(7)], {})
        self.assertEqual(rows, [])
        self.assertEqual(waas_source.last_dropped.get("no detail page"), 1)

    def test_empty_board_yields_empty_list(self):
        with mock.patch.object(waas_source, "listing", return_value=[]):
            self.assertEqual(waas_source.fetch_jobs(roles=("eng",)), [])


class TestSponsorshipIsNeverADrop(unittest.TestCase):
    """Only a posting's own refusal / citizenship / clearance text may drop a
    row. A company-level label dropped Boeing, which had 15 H-1B filings."""

    def setUp(self):
        waas_source.last_dropped = {}

    def _rows(self, visa):
        with mock.patch.object(waas_source, "listing", return_value=[_brief(7)]), \
             mock.patch.object(waas_source, "job_detail",
                               return_value=_flatten(_detail("7", visa=visa))), \
             mock.patch.object(waas_source, "_load_job_cache", return_value={}), \
             mock.patch.object(waas_source, "_save_job_cache"):
            return waas_source.fetch_jobs(roles=("eng",))

    def test_us_citizen_visa_only_is_kept(self):
        """Reads literally as citizen OR visa holder: a student-visa holder is not excluded."""
        rows = self._rows("US citizen/visa only")
        self.assertEqual(len(rows), 1)

    def test_kept_row_says_read_the_posting(self):
        self.assertIn("READ THE POSTING", self._rows("US citizen/visa only")[0]["sponsorship"])

    def test_visa_value_is_carried_verbatim(self):
        self.assertIn("US citizen/visa only", self._rows("US citizen/visa only")[0]["sponsorship"])

    def test_not_required_is_also_kept(self):
        self.assertEqual(len(self._rows("US citizenship/visa not required")), 1)

    def test_missing_visa_field_is_empty_not_a_guess(self):
        self.assertEqual(self._rows("")[0]["sponsorship"], "")


class TestSeniorityFilter(unittest.TestCase):
    def setUp(self):
        waas_source.last_dropped = {}

    def _kept(self, experience, **kw):
        with mock.patch.object(waas_source, "listing", return_value=[_brief(7)]), \
             mock.patch.object(waas_source, "job_detail",
                               return_value=_flatten(_detail("7", experience=experience))), \
             mock.patch.object(waas_source, "_load_job_cache", return_value={}), \
             mock.patch.object(waas_source, "_save_job_cache"):
            return len(waas_source.fetch_jobs(roles=("eng",), **kw)) == 1

    def test_new_grad_kept(self):
        self.assertTrue(self._kept("Any (new grads ok)"))

    def test_one_and_three_years_kept(self):
        self.assertTrue(self._kept("1+ years"))
        self.assertTrue(self._kept("3+ years"))

    def test_five_six_eleven_years_dropped(self):
        for exp in ("5+ years", "6+ years", "11+ years"):
            self.assertFalse(self._kept(exp), exp)

    def test_drop_is_recorded_for_the_brief(self):
        self._kept("6+ years")
        self.assertTrue(any("seniority" in k for k in waas_source.last_dropped))

    def test_keep_senior_flag_overrides(self):
        self.assertTrue(self._kept("6+ years", drop_senior=False))

    def test_blank_experience_is_kept(self):
        self.assertTrue(self._kept(""))


class TestLocationFilter(unittest.TestCase):
    def setUp(self):
        waas_source.last_dropped = {}

    def _kept(self, location, **kw):
        with mock.patch.object(waas_source, "listing", return_value=[_brief(7)]), \
             mock.patch.object(waas_source, "job_detail",
                               return_value=_flatten(_detail("7", location=location))), \
             mock.patch.object(waas_source, "_load_job_cache", return_value={}), \
             mock.patch.object(waas_source, "_save_job_cache"):
            return len(waas_source.fetch_jobs(roles=("eng",), **kw)) == 1

    def test_us_kept(self):
        self.assertTrue(self._kept("San Francisco, CA, US"))

    def test_foreign_dropped(self):
        self.assertFalse(self._kept("Berlin, Germany"))

    def test_all_regions_flag_overrides(self):
        self.assertTrue(self._kept("Berlin, Germany", us_only=False))


class TestJobCache(unittest.TestCase):
    def test_cached_detail_is_not_refetched(self):
        cached = {"7": _flatten(_detail("7"))}
        with mock.patch.object(waas_source, "listing", return_value=[_brief(7)]), \
             mock.patch.object(waas_source, "job_detail") as detail, \
             mock.patch.object(waas_source, "_load_job_cache", return_value=cached), \
             mock.patch.object(waas_source, "_save_job_cache"):
            rows = waas_source.fetch_jobs(roles=("eng",))
        detail.assert_not_called()
        self.assertEqual(len(rows), 1)


class TestTargets(unittest.TestCase):
    """The account-gated gap: YC companies hiring with no reachable board."""

    def setUp(self):
        self.companies = [
            {"name": "Reachable Co", "slug": "reachable", "batch": "W20",
             "regions": ["United States of America"], "all_locations": "SF, CA, USA"},
            {"name": "Hidden Co", "slug": "hidden", "batch": "S26",
             "regions": ["United States of America"], "all_locations": "SF, CA, USA"},
            {"name": "Berlin Co", "slug": "berlin", "batch": "W24",
             "regions": ["Europe"], "all_locations": "Berlin, Germany"},
        ]

    def _targets(self, reachable=("reachable co",), **kw):
        with mock.patch.object(waas_source, "hiring_companies", return_value=self.companies), \
             mock.patch.object(waas_source, "reachable_company_names", return_value=set(reachable)):
            return waas_source.targets(**kw)

    def test_drops_companies_already_on_a_board(self):
        self.assertEqual([r["company"] for r in self._targets()], ["Hidden Co"])

    def test_non_us_dropped_by_default(self):
        self.assertNotIn("Berlin Co", {r["company"] for r in self._targets(reachable=())})

    def test_all_regions_includes_non_us(self):
        self.assertIn("Berlin Co",
                      {r["company"] for r in self._targets(reachable=(), us_only=False)})

    def test_waas_company_url(self):
        self.assertEqual(self._targets()[0]["waas_url"],
                         "https://www.workatastartup.com/companies/hidden")

    def test_rows_never_carry_a_title(self):
        """The mirror says a company is hiring, never which role is open."""
        for row in self._targets(reachable=()):
            self.assertNotIn("title", row)

    def test_newest_batch_first(self):
        self.companies = [
            {"name": "Old", "slug": "o", "batch": "Winter 2012",
             "regions": ["United States of America"]},
            {"name": "New", "slug": "n", "batch": "Fall 2026",
             "regions": ["United States of America"]},
        ]
        self.assertEqual([r["company"] for r in self._targets(reachable=())], ["New", "Old"])


class TestRegionHelper(unittest.TestCase):
    def test_remote_with_us_office_kept(self):
        self.assertTrue(waas_source.is_us(
            {"regions": ["Fully Remote"], "all_locations": "Austin, TX, USA"}))

    def test_remote_without_us_office_dropped(self):
        self.assertFalse(waas_source.is_us(
            {"regions": ["Remote"], "all_locations": "London, United Kingdom"}))

    def test_missing_fields_do_not_raise(self):
        self.assertFalse(waas_source.is_us({}))


class TestHiringCache(unittest.TestCase):
    def test_fetch_failure_falls_back_to_cache(self):
        payload = [{"name": "Cached Co", "slug": "cached"}]
        with mock.patch.object(waas_source, "_fetch_json", return_value=None), \
             mock.patch.object(waas_source, "CACHE") as cache:
            cache.exists.return_value = True
            cache.stat.return_value = mock.Mock(st_mtime=0)
            cache.read_text.return_value = json.dumps(payload)
            self.assertEqual(waas_source.hiring_companies(), payload)

    def test_fresh_cache_is_used_without_fetching(self):
        payload = [{"name": "Cached Co", "slug": "cached"}]
        with mock.patch.object(waas_source, "_fetch_json") as fetch, \
             mock.patch.object(waas_source, "CACHE") as cache:
            cache.exists.return_value = True
            cache.stat.return_value = mock.Mock(st_mtime=time.time())
            cache.read_text.return_value = json.dumps(payload)
            self.assertEqual(waas_source.hiring_companies(), payload)
            fetch.assert_not_called()

    def test_total_failure_yields_empty_not_raise(self):
        with mock.patch.object(waas_source, "_fetch_json", return_value=None), \
             mock.patch.object(waas_source, "CACHE") as cache:
            cache.exists.return_value = False
            cache.read_text.side_effect = OSError
            self.assertEqual(waas_source.hiring_companies(), [])


class TestNameNormalisation(unittest.TestCase):
    def test_suffixes_collapse(self):
        self.assertEqual(waas_source._norm("Volaren Inc."), waas_source._norm("Volaren"))
        self.assertEqual(waas_source._norm("Acme, LLC"), "acme")


def _flatten(detail: dict) -> dict:
    """The job-page props reduced to the record `job_detail` returns."""
    j, co = detail["job"], detail["company"]
    return {
        "job_id": j["id"], "at": time.time(), "title": j["title"], "location": j["location"],
        "job_type": j["jobType"], "salary": j["salaryRange"],
        "min_experience": j["minExperience"], "sponsors_visa": j["sponsorsVisa"],
        "skills": j["skills"], "description_html": j["descriptionHtml"],
        "interview_html": j.get("interviewProcessHtml", ""),
        "company": co["name"], "company_slug": co["slug"], "batch": co["batch"],
        "one_liner": co.get("description", ""),
        "custom_questions": [q["label"] for q in detail.get("customQuestions", [])],
    }


def _norm_detail(jid: str) -> dict:
    return _flatten(_detail(jid))


if __name__ == "__main__":
    unittest.main()
