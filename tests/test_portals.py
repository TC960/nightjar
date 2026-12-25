import unittest
from unittest import mock

from jobbot import accounts, portals, simplify_source

NVIDIA = ("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/"
          "US-TX-Austin/Power-Methodology-and-Modeling-Engineer_JR2017486-1")


class TestPortalOf(unittest.TestCase):
    def test_known_portals(self):
        self.assertEqual(portals.portal_of("https://job-boards.greenhouse.io/acme/jobs/1"), "greenhouse")
        self.assertEqual(portals.portal_of("https://jobs.ashbyhq.com/initech/abc/application"), "ashby")
        self.assertEqual(portals.portal_of("https://jobs.lever.co/globex/abc"), "lever")
        self.assertEqual(portals.portal_of(NVIDIA), "workday")
        self.assertEqual(portals.portal_of("https://wd1.myworkdaysite.com/recruiting/acme/External/job/x"), "workday")

    def test_other_and_empty(self):
        self.assertEqual(portals.portal_of("https://careers.amd.com/careers-home/jobs/1"), "other")
        self.assertEqual(portals.portal_of(""), "other")
        # A lookalike host must not pass as a real portal.
        self.assertEqual(portals.portal_of("https://notlever.co.evil.com/x"), "other")

    def test_workday_is_applyable_now(self):
        self.assertTrue(simplify_source.has_known_portal(NVIDIA))
        self.assertFalse(simplify_source.has_known_portal("https://careers.amd.com/x"))


class TestBigNames(unittest.TestCase):
    """Curated big employers on their own sites (jobbot/big_names.json, 2026-11-04)."""

    def test_kept_at_discovery_but_never_applyable(self):
        for url, portal in (("https://amazon.jobs/en/jobs/3012345/sde-new-grad", "amazon"),
                            ("https://www.metacareers.com/jobs/123456789/", "meta"),
                            ("https://www.google.com/about/careers/applications/jobs/results/1", "google"),
                            ("https://lifeattiktok.com/search/7400000000000000001", "tiktok"),
                            ("https://www.tesla.com/careers/search/job/123", "tesla")):
            self.assertEqual(portals.portal_of(url), portal, url)
            self.assertTrue(portals.is_admitted(url), url)
            self.assertTrue(simplify_source.has_known_portal(url), url)
            # Switched to auto-apply in big_names.json -> applyable; else the deck.
            auto = portal in portals.AUTO_APPLY
            self.assertEqual(portals.is_applyable(url), auto, url)
            self.assertEqual(portals.is_manual(url), not auto, url)

    def test_applyable_portals_keep_their_names(self):
        self.assertEqual(portals.portal_of(NVIDIA), "workday")
        self.assertFalse(portals.is_manual(NVIDIA))

    def test_lookalike_host_is_not_a_big_name(self):
        self.assertEqual(portals.portal_of("https://amazon.jobs.evil.com/x"), "other")
        self.assertFalse(portals.is_admitted("https://notamazon.jobs/x"))

    def test_path_rules_claim_only_their_path(self):
        linkedin = "https://jobs.smartrecruiters.com/LinkedIn3/744000012345-software-engineer"
        self.assertEqual(portals.portal_of(linkedin), "linkedin")
        self.assertEqual(portals.portal_of("https://jobs.smartrecruiters.com/Visa/123"), "smartrecruiters")
        self.assertFalse(portals.is_admitted("https://jobs.smartrecruiters.com/Visa/123"))
        self.assertEqual(portals.portal_of("https://www.citadel.com/careers/details/swe-2027/"), "citadel")
        self.assertEqual(portals.portal_of("https://www.citadel.com/what-we-do/"), "other")

    def test_greenhouse_on_own_domain_is_kept_for_gh_custom(self):
        self.assertTrue(portals.is_admitted("https://stripe.com/jobs/search?gh_jid=4000000001"))
        self.assertFalse(portals.is_admitted("https://stripe.com/jobs/search?gh_jid=abc"))

    def test_no_worker_runs_on_a_manual_big_name_site(self):
        from jobbot.orchestrator import contracts
        self.assertFalse(set(portals.MANUAL) & set(contracts.PORTALS))
        self.assertFalse(set(portals.MANUAL) & set(portals.APPLYABLE))


class TestAutoApplyRegistry(unittest.TestCase):
    """A big name switched to auto-apply (big_names.json `auto_apply`) must
    have a playbook on disk and a budget, and leave the Big names deck."""

    def test_every_auto_apply_portal_is_fully_wired(self):
        from jobbot.orchestrator import contracts as C
        for portal in portals.AUTO_APPLY:
            with self.subTest(portal=portal):
                self.assertIn(portal, portals.APPLYABLE)
                self.assertIn(portal, C.PORTALS)
                self.assertNotIn(portal, portals.MANUAL)
                self.assertTrue((C.PLAYBOOKS / C.PORTAL_PLAYBOOK[portal]).is_file(), C.PORTAL_PLAYBOOK[portal])
                target, ceiling = C.PORTAL_BUDGETS[portal]
                self.assertTrue(0 < target <= ceiling)

    def test_amazon_and_google_auto_apply_with_their_playbooks(self):
        from jobbot.orchestrator import contracts as C
        urls = {"amazon": "https://amazon.jobs/en/jobs/3012345/sde",
                "google": "https://www.google.com/about/careers/applications/jobs/results/1"}
        for portal, url in urls.items():
            with self.subTest(portal=portal):
                self.assertIn(portal, portals.AUTO_APPLY)
                self.assertTrue(portals.is_applyable(url), url)
                self.assertEqual(C.PORTAL_PLAYBOOK[portal], f"{portal}.md")
                self.assertEqual(C.PORTAL_PROFILES[portal], frozenset({"full_time"}))
        # Google: the candidate ticks the attestations and submits; Amazon submits.
        self.assertIn("google", C.HANDOFF_PORTALS)
        self.assertNotIn("amazon", C.HANDOFF_PORTALS)
        self.assertIn("candidate", C.HANDOFF_REASONS["google"])
        # Never more Google applications prepared than its 3-per-30-days cap.
        self.assertLessEqual(C.PORTAL_BUDGETS["google"][1], 3)

    def test_big_name_sites_get_one_account_per_company(self):
        from jobbot import accounts
        self.assertEqual(portals.tenant_of("https://www.amazon.jobs/applicant/jobs/3012345/apply"), "amazon")
        self.assertEqual(accounts.service_name("https://www.amazon.jobs/applicant/jobs/3012345/apply"),
                         "jobbot.amazon.amazon")
        self.assertEqual(portals.tenant_of("https://lifeattiktok.com/search/1"), "tiktok")
        self.assertEqual(portals.tenant_of("https://job-boards.greenhouse.io/acme/jobs/1"), "")

    def test_manual_and_applyable_never_overlap(self):
        self.assertFalse(set(portals.MANUAL) & set(portals.APPLYABLE))


class TestSimplifyDates(unittest.TestCase):
    def test_unix_seconds_become_iso_so_they_sort_with_ats_rows(self):
        iso = simplify_source._iso_date("1769728382")
        self.assertTrue(iso.startswith("2026-01-29"), iso)
        self.assertGreater(iso, "2025-12-31T00:00:00+00:00")

    def test_unparseable_passes_through(self):
        self.assertEqual(simplify_source._iso_date(""), "")
        self.assertEqual(simplify_source._iso_date("2026-09-01"), "2026-09-01")


class TestTenantOf(unittest.TestCase):
    def test_myworkdayjobs_tenant_is_first_label(self):
        self.assertEqual(portals.tenant_of(NVIDIA), "nvidia")

    def test_myworkdaysite_tenant_from_path(self):
        self.assertEqual(
            portals.tenant_of("https://wd1.myworkdaysite.com/recruiting/Acme/External/job/x"), "acme")

    def test_no_tenant_outside_workday(self):
        self.assertEqual(portals.tenant_of("https://jobs.ashbyhq.com/initech/abc"), "")


class TestBoardSlug(unittest.TestCase):
    def test_each_portal(self):
        cases = {
            "https://comcast.wd115.myworkdayjobs.com/en-US/comcast_careers/job/X_R100001": "comcast",
            "https://jobs.ashbyhq.com/acmelabs/00000000-0000-4000-8000-000000000004/application": "acmelabs",
            "https://jobs.ashbyhq.com/Nimbus%20Platform%20Inc/0a1b2c3d/application": "nimbus platform inc",
            "https://job-boards.greenhouse.io/globex/jobs/4000000003": "globex",
            "https://boards.greenhouse.io/embed/job_app?for=acme&token=1": "acme",
            "https://my.greenhouse.io/jobs/umbrella/123": "umbrella",
            "https://jobs.lever.co/acme/0b1c/apply": "acme",
            "https://example.com/careers/1": "",
            "": "",
        }
        for url, slug in cases.items():
            self.assertEqual(portals.board_slug(url), slug, url)


class TestAccounts(unittest.TestCase):
    def test_service_name_per_tenant(self):
        self.assertEqual(accounts.service_name(NVIDIA), "jobbot.nvidia.workday")

    def test_no_account_for_greenhouse(self):
        with self.assertRaises(SystemExit):
            accounts.service_name("https://job-boards.greenhouse.io/acme/jobs/1")

    def test_password_has_every_class(self):
        for _ in range(50):
            pw = accounts.generate_password()
            self.assertEqual(len(pw), 24)
            self.assertTrue(any(c.isupper() for c in pw))
            self.assertTrue(any(c.islower() for c in pw))
            self.assertTrue(any(c.isdigit() for c in pw))
            self.assertTrue(any(c in accounts._SPECIALS for c in pw))

    def test_existing_keychain_entry_is_never_overwritten(self):
        with mock.patch.object(accounts, "_keychain_get", return_value="old"), \
             mock.patch.object(accounts, "_keychain_put") as put:
            service, created = accounts.ensure_password(NVIDIA)
        self.assertFalse(created)
        put.assert_not_called()
        self.assertEqual(service, "jobbot.nvidia.workday")

    def test_sign_on_account_records_without_a_password(self):
        # Microsoft careers, 2026-11-05: created through "Sign in using Google".
        import tempfile
        from pathlib import Path
        url = "https://apply.careers.microsoft.com/careers/apply?pid=1"
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(accounts, "LEDGER", Path(d) / "accounts.jsonl"), \
                mock.patch.object(accounts, "_keychain_get", return_value=None), \
                mock.patch.object(accounts, "account_email", return_value="me@example.com"):
            with self.assertRaises(SystemExit):
                accounts.record(url, "1")               # no password, no sso: refused
            row = accounts.record(url, "1", sso="google")
            self.assertEqual((row["sso"], row["keychain_service"]), ("google", "jobbot.microsoft.microsoft"))
            self.assertEqual(accounts.find(url)["sso"], "google")


if __name__ == "__main__":
    unittest.main()
