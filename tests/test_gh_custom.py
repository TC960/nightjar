import unittest

from jobbot import gh_custom


def _row(url, company="Stripe"):
    return {"company": company, "title": "SWE, New Grad", "apply_url": url}


class TestGhCustom(unittest.TestCase):
    def test_rewrites_only_when_the_board_holds_the_job(self):
        seen = []

        def exists(slug, jid):
            seen.append((slug, jid))
            return slug == "stripe"
        rows, n = gh_custom.rewrite([_row("https://stripe.com/jobs/search?gh_jid=4000000001")], exists)
        self.assertEqual(n, 1)
        self.assertEqual(rows[0]["apply_url"], "https://job-boards.greenhouse.io/stripe/jobs/4000000001")
        self.assertEqual(rows[0]["listing_url"], "https://stripe.com/jobs/search?gh_jid=4000000001")
        self.assertEqual(rows[0]["portal"], "greenhouse")
        self.assertIn(("stripe", "4000000001"), seen)

    def test_unconfirmed_job_is_left_alone(self):
        row = _row("https://stripe.com/jobs/search?gh_jid=4000000001")
        rows, n = gh_custom.rewrite([row], lambda s, j: False)
        self.assertEqual((rows, n), ([row], 0))

    def test_no_gh_jid_or_known_portal_makes_no_call(self):
        def boom(slug, jid):
            raise AssertionError("no lookup expected")
        for url in ("https://careers.example.com/1",
                    "https://job-boards.greenhouse.io/stripe/jobs/1?gh_jid=123456",
                    "https://stripe.com/jobs?gh_jid=abc"):
            self.assertEqual(gh_custom.resolve(_row(url), boom), "")

    def test_lookup_errors_never_raise(self):
        def broken(slug, jid):
            raise OSError("dns")
        rows, n = gh_custom.rewrite([_row("https://stripe.com/x?gh_jid=4000000001")], broken)
        self.assertEqual(n, 0)


if __name__ == "__main__":
    unittest.main()
