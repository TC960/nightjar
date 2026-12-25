"""Board fetching: per-host concurrency, retries, dead-slug tracking.

Mocked HTTP only. `ats_client._http_get` refuses the network under a test
runner, so a test that forgets to mock cannot reach the boards.
"""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

from jobbot import ats_client as A
from jobbot import board_health as H


def resp(status=200, body=None, headers=None):
    r = requests.Response()
    r.status_code = status
    r._content = (__import__("json").dumps(body if body is not None else {})).encode()
    r.headers.update(headers or {})
    r.url = "https://x"
    return r


class _Base(unittest.TestCase):
    def setUp(self):
        A._host_state.clear()
        self.sleeps: list[float] = []
        p = patch.object(A, "_sleep", side_effect=lambda s: self.sleeps.append(s))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(A._host_state.clear)


class TestGuard(_Base):
    def test_real_network_is_refused_under_tests(self):
        with self.assertRaises(RuntimeError):
            A._http_get("https://boards-api.greenhouse.io/v1/boards/stripe/jobs")

    def test_session_pools_and_takes_no_cookies(self):
        s = A._get_session()
        self.assertIs(s, A._get_session())
        self.assertEqual(tuple(s.cookies._policy.allowed_domains()), ())
        self.assertEqual(s.adapters["https://"]._pool_maxsize, max(A._HOST_LIMITS.values()) + 2)


class TestSponsorshipFeedGuard(unittest.TestCase):
    def test_simplify_feeds_are_not_downloaded_under_tests(self):
        from jobbot import sponsorship as S

        with tempfile.TemporaryDirectory() as d, patch.object(S, "_CACHE_DIR", Path(d)):
            self.assertEqual(S._fetch_json("https://example.invalid/x.json", "x.json"), [])
            self.assertFalse((Path(d) / "x.json").exists())


class TestRetries(_Base):
    URL = "https://boards-api.greenhouse.io/v1/boards/stripe/jobs"

    def test_connection_reset_is_retried_with_backoff(self):
        calls = [requests.ConnectionError("Connection reset by peer"),
                 requests.ConnectionError("Connection aborted"), resp(200, {"jobs": []})]
        with patch.object(A, "_http_get", side_effect=calls) as g:
            r = A._get(self.URL)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(g.call_count, 3)
        backoffs = [s for s in self.sleeps if s >= A._BACKOFF_BASE / 2]
        self.assertEqual(len(backoffs), 2)

    def test_timeouts_and_5xx_are_retried(self):
        calls = [requests.Timeout("read timed out"), resp(503), resp(200, {"jobs": []})]
        with patch.object(A, "_http_get", side_effect=calls) as g:
            self.assertEqual(A._get(self.URL).status_code, 200)
        self.assertEqual(g.call_count, 3)

    def test_retry_after_is_honoured(self):
        calls = [resp(429, headers={"Retry-After": "17"}), resp(200, {"jobs": []})]
        with patch.object(A, "_http_get", side_effect=calls):
            A._get(self.URL)
        self.assertTrue(any(17 <= s <= 18 for s in self.sleeps), self.sleeps)

    def test_retry_after_is_capped(self):
        self.assertLessEqual(A._backoff(0, resp(429, headers={"Retry-After": "100000"})),
                             A._BACKOFF_CAP + 1)

    def test_backoff_grows(self):
        with patch.object(A.random, "uniform", side_effect=lambda a, b: b):
            waits = [A._backoff(n) for n in range(4)]
        self.assertEqual(waits, sorted(waits))
        self.assertGreater(waits[3], waits[0] * 4)

    def test_gives_up_after_retries(self):
        with patch.object(A, "_http_get", side_effect=requests.ConnectionError("reset")) as g:
            with self.assertRaises(A.TransientError):
                A._get(self.URL)
        self.assertEqual(g.call_count, A._RETRIES + 1)

    def test_404_is_not_retried(self):
        with patch.object(A, "_http_get", return_value=resp(404)) as g:
            r = A._get(self.URL)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(g.call_count, 1)


class TestConcurrency(_Base):
    def test_in_flight_requests_per_host_are_bounded(self):
        A._sleep.side_effect = None  # spacing sleeps are fine to skip here
        live = {"now": 0, "max": 0}
        lock = threading.Lock()

        def slow(url, params=None):
            with lock:
                live["now"] += 1
                live["max"] = max(live["max"], live["now"])
            time.sleep(0.02)
            with lock:
                live["now"] -= 1
            return resp(200, {"jobs": []})

        tasks = [("gh", f"b{i}") for i in range(20)]
        with patch.object(A, "_http_get", side_effect=slow):
            # max_workers above the host limit: the semaphore still holds.
            A.fetch_boards(tasks, None, max_workers=10)
        self.assertLessEqual(live["max"], A._HOST_LIMITS["boards-api.greenhouse.io"])
        self.assertGreater(live["max"], 0)

    def test_request_starts_are_spaced(self):
        g = A._HostGate(3, (0.5, 0.5))
        for _ in range(3):
            g.wait_turn()
        # first starts now, then 0.5s and 1.0s later
        self.assertEqual(len(self.sleeps), 2)
        self.assertAlmostEqual(self.sleeps[1], 1.0, delta=0.05)


class TestFetchBoards(_Base):
    def health(self, d, today="2026-09-27"):
        return H.Health(Path(d) / "board_health.json", today=today)

    def fake(self, outcomes):
        """outcomes: slug -> 'ok' | 404 | 'reset' | 'boom'"""
        def http(url, params=None):
            slug = url.rstrip("/").split("/")[-2 if url.endswith("/jobs") else -1]
            o = outcomes[slug]
            if o == "reset":
                raise requests.ConnectionError("Connection reset by peer")
            if o == 404:
                return resp(404)
            if o == "boom":
                return resp(200, ["not", "a", "dict"])
            if url.endswith("/jobs"):
                return resp(200, {"jobs": [{"id": 1, "title": "SWE", "absolute_url": "https://x/1",
                                            "location": {"name": "Remote"}, "content": ""}]})
            return resp(200, {"name": slug.title() + " Inc"})
        return http

    def test_counts_and_summary_line(self):
        with tempfile.TemporaryDirectory() as d:
            h = self.health(d)
            tasks = [("gh", "good"), ("gh", "gone"), ("gh", "flaky"), ("gh", "weird")]
            with patch.object(A, "_http_get", side_effect=self.fake(
                    {"good": "ok", "gone": 404, "flaky": "reset", "weird": "boom"})):
                jobs, counts = A.fetch_boards(tasks, h)
        c = counts["gh"]
        self.assertEqual((c["boards"], c["fetched"], c["failed_404"], c["failed_transient"],
                          c["failed_other"], c["skipped_dead"]), (4, 1, 1, 1, 1, 0))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["company"], "Good Inc")
        line = A.summary_lines(counts, 12.3)
        self.assertIn("[ats] summary greenhouse: boards=4 fetched=1 failed-transient=1 "
                      "failed-404=1 failed-other=1 skipped-dead=0", line)
        self.assertIn("[ats] board fetch took 12s", line)

    def test_dead_after_n_nights_then_skipped_then_rechecked(self):
        with tempfile.TemporaryDirectory() as d:
            nights = ["2026-09-25", "2026-09-25", "2026-09-26", "2026-09-27"]
            for i, day in enumerate(nights):
                h = self.health(d, day)
                with patch.object(A, "_http_get", side_effect=self.fake({"gone": 404})):
                    _, counts = A.fetch_boards([("gh", "gone")], h)
                h.save()
                self.assertEqual(counts["gh"]["failed_404"], 1)
            # two runs on 09-25 count as one night: dead only on the third night
            self.assertEqual(h.newly_dead, ["gh:gone"])
            h = self.health(d, "2026-09-28")
            with patch.object(A, "_http_get", side_effect=AssertionError("must not fetch")):
                _, counts = A.fetch_boards([("gh", "gone")], h)
            self.assertEqual(counts["gh"]["skipped_dead"], 1)
            # due for its recheck a week later; it came back
            h = self.health(d, "2026-10-04")
            self.assertFalse(h.should_skip("gh", "gone"))
            with patch.object(A, "_http_get", side_effect=self.fake({"gone": "ok"})):
                _, counts = A.fetch_boards([("gh", "gone")], h)
            self.assertEqual(counts["gh"]["fetched"], 1)
            self.assertEqual(h.revived, ["gh:gone"])
            self.assertFalse(h.is_dead("gh", "gone"))

    def test_transient_failure_neither_extends_nor_resets_a_streak(self):
        with tempfile.TemporaryDirectory() as d:
            for day, o in (("2026-09-25", 404), ("2026-09-26", "reset"), ("2026-09-27", 404)):
                h = self.health(d, day)
                with patch.object(A, "_http_get", side_effect=self.fake({"x": o})):
                    A.fetch_boards([("gh", "x")], h)
                h.save()
            self.assertEqual(h.data["gh:x"]["streak_404"], 2)
            self.assertFalse(h.is_dead("gh", "x"))

    def test_success_clears_the_streak(self):
        with tempfile.TemporaryDirectory() as d:
            h = self.health(d, "2026-09-25")
            h.record_404("gh", "x")
            h.record_404("gh", "x")
            h.today = "2026-09-26"
            h.record_404("gh", "x")
            h.record_ok("gh", "x")
            self.assertEqual(h.data["gh:x"]["streak_404"], 0)

    def test_greenhouse_name_is_cached(self):
        with tempfile.TemporaryDirectory() as d:
            h = self.health(d)
            h.set_name("gh", "good", "Good Company")
            urls = []

            def http(url, params=None):
                urls.append(url)
                return self.fake({"good": "ok"})(url, params)

            with patch.object(A, "_http_get", side_effect=http):
                jobs, _ = A.fetch_boards([("gh", "good")], h)
        self.assertEqual(jobs[0]["company"], "Good Company")
        self.assertEqual(len(urls), 1)  # no meta request

    def test_unreadable_health_file_skips_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "board_health.json"
            p.write_text("{not json", encoding="utf-8")
            h = H.Health(p)
            self.assertFalse(h.should_skip("gh", "x"))

    def test_fetch_jobs_prints_the_summary(self):
        with tempfile.TemporaryDirectory() as d:
            with patch.object(A.board_discovery, "greenhouse_boards", return_value=["good"]), \
                    patch.object(A.board_discovery, "lever_boards", return_value=[]), \
                    patch.object(A.board_discovery, "ashby_boards", return_value=[]), \
                    patch.object(H, "PATH", Path(d) / "bh.json"), \
                    patch.object(A, "_http_get", side_effect=self.fake({"good": "ok"})), \
                    patch("sys.stderr") as err:
                jobs = A.fetch_jobs()
            self.assertTrue((Path(d) / "bh.json").exists())
        text = "".join(str(c.args[0]) for c in err.write.call_args_list)
        self.assertIn("[ats] summary greenhouse: boards=1 fetched=1", text)
        self.assertEqual(len(jobs), 1)


class TestBoardMoves(unittest.TestCase):
    def test_moved_board_is_crawled_at_its_new_home(self):
        from jobbot import board_discovery as B

        mv = {"gh:fireworksai": ("as", "fireworks")}
        with patch.object(B, "moves", return_value=mv), \
                patch.object(B, "dead_boards", return_value=set()), \
                patch.object(B, "_portfolio", return_value=[]), \
                patch.object(B, "_universe", return_value=[]), \
                patch.object(B, "_discover", side_effect=lambda k: {"gh": ["stripe", "fireworksai"],
                                                                     "as": ["notion"], "lv": []}[k]), \
                patch.object(B.config, "GREENHOUSE_DISCOVER_BOARDS", True), \
                patch.object(B.config, "ASHBY_DISCOVER_BOARDS", True), \
                patch.object(B.config, "ATS_GREENHOUSE_BOARDS", []), \
                patch.object(B.config, "ATS_ASHBY_BOARDS", []):
            self.assertEqual(B.greenhouse_boards(), ["stripe"])
            self.assertEqual(B.ashby_boards(), ["notion", "fireworks"])

    def test_the_committed_moves_file_parses(self):
        from jobbot import board_discovery as B

        B._moves_cache = None
        mv = B.moves()
        self.assertIn("gh:maintainx", mv)
        for k, (kind, slug) in mv.items():
            self.assertIn(k.split(":")[0], ("gh", "lv", "as"))
            self.assertIn(kind, ("gh", "lv", "as"))
            self.assertTrue(slug)


if __name__ == "__main__":
    unittest.main()
