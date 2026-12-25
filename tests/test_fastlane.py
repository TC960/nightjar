"""The watcher (jobbot/fastlane.py): a select few fresh jobs, applied on the spot.

No network and no real runs: feeds, scoring, applying and Telegram are fakes.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from jobbot import fastlane


def job(n, score=None):
    j = {"job_id": f"gh-{n}", "company": f"Co{n}", "title": "Software Engineer, New Grad",
         "apply_url": f"https://job-boards.greenhouse.io/co{n}/jobs/{1000000 + n}", "portal": "greenhouse"}
    if score is not None:
        j["score"] = score
    return j


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        for name, val in (("DIR", self.tmp), ("SEEN", self.tmp / "seen.json"), ("QUEUE", self.tmp / "q.jsonl"),
                          ("EVENTS", self.tmp / "events.jsonl"), ("PIDFILE", self.tmp / "pid"),
                          ("BOARDS", self.tmp / "boards.json")):
            p = mock.patch.object(fastlane, name, val)
            p.start()
            self.addCleanup(p.stop)
        self.feed = [job(1), job(2)]
        self.applied: list = []
        self.status = "ok"
        self.sent: set = set()
        self.tg: list = []
        for target, fake in (
            ("fetch_candidates", lambda: list(self.feed)),
            ("prefilter", lambda rows: list(rows)),
            ("apply_now", self._apply),
            ("_sent_ids", lambda: set(self.sent)),
            ("_last_attempt", lambda jid: {"outcome": "parked", "reason": "a question had no answer"}),
            ("_telegram", self.tg.append),
            ("board_tasks", lambda: list(self.boards)),
            ("priority_boards", lambda tasks, health=None: {fastlane._bkey(*t) for t in tasks} & self.priority),
        ):
            p = mock.patch.object(fastlane, target, side_effect=fake)
            p.start()
            self.addCleanup(p.stop)
        # Company boards (none unless a test adds some): what each board lists
        # right now, which ones 404, and every slice fetch_boards was asked for.
        self.boards: list = []
        self.priority: set = set()
        self.board_jobs: dict = {}
        self.board_404: set = set()
        self.board_down: set = set()          # reset / timeout: no answer at all
        self.fetched: list = []
        p = mock.patch("jobbot.ats_client.fetch_boards", side_effect=self._fetch_boards)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("jobbot.board_health.PATH", self.tmp / "board_health.json")
        p.start()
        self.addCleanup(p.stop)
        self.scores = {}
        p = mock.patch("jobbot.ranker.score_now",
                       side_effect=lambda rows: [dict(r, score=self.scores.get(r["job_id"], 50)) for r in rows])
        p.start()
        self.addCleanup(p.stop)

    def _fetch_boards(self, tasks, health=None, max_workers=None, results=None):
        self.fetched.append(list(tasks))
        out = []
        for t in tasks:
            if t in self.board_down:
                continue
            if t in self.board_404:
                results[t] = None
            else:
                results[t] = [dict(j) for j in self.board_jobs.get(t, [])]
                out += results[t]
        return out, {}

    def _apply(self, rows):
        self.applied.append([r["job_id"] for r in rows])
        if self.status == "ok":
            self.sent |= {r["job_id"] for r in rows}
        return self.status


class TestCycle(_Base):
    def test_first_run_only_learns_what_exists(self):
        self.assertEqual(fastlane.cycle(), {"learned": 2})
        self.assertEqual(self.applied, [])

    def test_only_strong_new_jobs_are_applied_and_announced(self):
        fastlane.cycle()
        self.feed += [job(3), job(4)]
        self.scores = {"gh-3": 85, "gh-4": 60}
        c = fastlane.cycle()
        self.assertEqual(self.applied, [["gh-3"]])
        self.assertEqual((c["new"], c["strong"]), (2, 1))
        self.assertTrue(self.tg and self.tg[0].startswith("⚡ Applied: Co3"))
        self.assertEqual(fastlane.cycle()["new"], 0)        # never looked at twice

    def test_hourly_cap_holds_the_rest_for_the_nightly_run(self):
        fastlane.cycle()
        self.feed += [job(n) for n in range(3, 8)]
        self.scores = {f"gh-{n}": 90 for n in range(3, 8)}
        with mock.patch.object(fastlane, "PER_HOUR", 2):
            c = fastlane.cycle()
        self.assertEqual(len(self.applied[0]), 2)
        self.assertEqual(c["over_budget"], 3)

    def test_locked_by_the_nightly_run_retries_next_poll(self):
        fastlane.cycle()
        self.feed.append(job(3))
        self.scores = {"gh-3": 90}
        self.status = "locked"
        fastlane.cycle()
        self.assertEqual(self.tg, [])                       # no message while locked out
        self.status = "ok"
        # The cap counts the attempt; lift it for the retry.
        with mock.patch.object(fastlane, "PER_HOUR", 5):
            fastlane.cycle()
        self.assertEqual(self.applied, [["gh-3"], ["gh-3"]])

    def test_a_failed_attempt_says_so_and_points_to_the_nightly_run(self):
        fastlane.cycle()
        self.feed.append(job(3))
        self.scores = {"gh-3": 90}
        self.status = "failed"
        fastlane.cycle()
        self.assertIn("Tried Co3", self.tg[0])
        self.assertIn("nightly run will retry", self.tg[0])


class TestSelect(unittest.TestCase):
    def test_threshold_and_order(self):
        with mock.patch.object(fastlane, "MIN_SCORE", 78):
            picks = fastlane.select([job(1, 80), job(2, 95), job(3, 77), job(4)])
        self.assertEqual([p["job_id"] for p in picks], ["gh-2", "gh-1"])


def posting(board, n, kind="gh"):
    if kind == "as":
        return {"job_id": f"as-{board}-{n}", "company": board.title(), "title": "Software Engineer, New Grad",
                "apply_url": f"https://jobs.ashbyhq.com/{board}/00000000-0000-0000-0000-{n:012d}/application"}
    return {"job_id": f"gh-{n}", "company": board.title(), "title": "Software Engineer, New Grad",
            "apply_url": f"https://job-boards.greenhouse.io/{board}/jobs/{n}"}


class TestRotation(unittest.TestCase):
    def setUp(self):
        self.tasks = [("gh", f"g{n}") for n in range(300)] + [("as", f"a{n}") for n in range(200)]
        self.priority = {fastlane._bkey(*t) for t in self.tasks[::10]}   # 50 priority boards

    def _appearances(self, slices):
        seen: dict = {}
        for pos in range(slices):
            for t in fastlane.slice_of(self.tasks, self.priority, pos, slices):
                seen[t] = seen.get(t, 0) + 1
        return seen

    def test_one_rotation_covers_every_board(self):
        with mock.patch.object(fastlane, "BOARD_SLICES", 12), mock.patch.object(fastlane, "PRIORITY_EVERY", 3):
            seen = self._appearances(12)
        self.assertEqual(set(seen), set(self.tasks))

    def test_priority_boards_are_polled_more_often(self):
        with mock.patch.object(fastlane, "BOARD_SLICES", 12), mock.patch.object(fastlane, "PRIORITY_EVERY", 3):
            seen = self._appearances(12)
        for t, n in seen.items():
            self.assertEqual(n, 4 if fastlane._bkey(*t) in self.priority else 1, t)   # 15 min vs 60 min

    def test_slices_are_roughly_even(self):
        with mock.patch.object(fastlane, "BOARD_SLICES", 12):
            sizes = [len(fastlane.slice_of(self.tasks, set(), pos, 12)) for pos in range(12)]
        self.assertEqual(sum(sizes), len(self.tasks))
        self.assertLess(max(sizes), 2 * len(self.tasks) / 12)

    def test_a_shrunk_rotation_still_covers_every_board(self):
        with mock.patch.object(fastlane, "BOARD_SLICES", 12), mock.patch.object(fastlane, "PRIORITY_EVERY", 3):
            self.assertEqual(fastlane.priority_every(30), 8)          # both cadences stretch together
            self.assertEqual(set(self._appearances(30)), set(self.tasks))


class TestAccountSlice(unittest.TestCase):
    def setUp(self):
        for name, val in (("POLL_MINUTES", 5), ("SLICE_BUDGET_FRACTION", 0.5), ("BOARD_SLICES", 12),
                          ("MAX_SLICES", 96)):
            p = mock.patch.object(fastlane, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_overrun_shrinks_slices_and_restarts_the_rotation(self):
        state = {"slices": 12, "pos": 5, "rotation_started": "2026-11-14T10:00:00"}
        note = fastlane.account_slice(state, 300.0)                   # 2x the 150 s budget
        self.assertEqual((state["slices"], state["pos"]), (24, 0))
        self.assertIsNone(state["rotation_started"])
        self.assertIn("12 -> 24", note)

    def test_slight_overrun_still_adds_a_slice(self):
        state = {"slices": 12, "pos": 0}
        fastlane.account_slice(state, 151.0)
        self.assertEqual(state["slices"], 13)

    def test_within_budget_advances_and_records_a_full_rotation(self):
        state = {"slices": 12, "pos": 10, "rotation_started": "2026-11-14T10:00:00"}
        fastlane.account_slice(state, 40.0, now=datetime(2026, 11, 14, 10, 55))
        self.assertEqual(state["pos"], 11)
        fastlane.account_slice(state, 40.0, now=datetime(2026, 11, 14, 11, 0))
        self.assertEqual((state["pos"], state["rotations"]), (0, 1))
        self.assertEqual(state["last_full_rotation"], "2026-11-14T11:00:00")
        self.assertEqual(state["last_rotation_minutes"], 60.0)

    def test_a_fast_rotation_steps_back_toward_the_default(self):
        state = {"slices": 24, "pos": 23, "rotation_seconds": [20.0] * 23}
        fastlane.account_slice(state, 20.0)
        self.assertEqual(state["slices"], 18)
        state = {"slices": 13, "pos": 12, "rotation_seconds": [20.0] * 12}
        fastlane.account_slice(state, 20.0)
        self.assertEqual(state["slices"], 12)                         # never below the default


class TestBoards(_Base):
    def setUp(self):
        super().setUp()
        for name, val in (("BOARD_SLICES", 1), ("PRIORITY_EVERY", 1), ("BOARDS_ON", True)):
            p = mock.patch.object(fastlane, name, val)
            p.start()
            self.addCleanup(p.stop)

    def test_first_sight_of_a_board_learns_its_postings_and_applies_nothing(self):
        fastlane.cycle()                                              # feeds learned
        self.boards = [("gh", "acme")]
        self.board_jobs = {("gh", "acme"): [posting("acme", n) for n in range(10, 15)]}
        self.scores = {f"gh-{n}": 95 for n in range(10, 20)}
        c = fastlane.cycle()
        self.assertEqual(self.applied, [])
        self.assertEqual(c["new"], 0)
        self.assertEqual(c["boards"]["new_boards"], 1)
        self.assertTrue({"gh:10", "gh:14"} <= fastlane.load_seen())
        # A posting that goes up afterwards is new, and strong, so it is applied to.
        self.board_jobs[("gh", "acme")].append(posting("acme", 15))
        c = fastlane.cycle()
        self.assertEqual(self.applied, [["gh-15"]])
        self.assertEqual(c["new"], 1)
        self.assertEqual(fastlane.cycle()["new"], 0)                  # never looked at twice

    def test_very_first_run_learns_feeds_and_boards(self):
        self.boards = [("gh", "acme")]
        self.board_jobs = {("gh", "acme"): [posting("acme", 10)]}
        self.assertEqual(fastlane.cycle(), {"learned": 3})
        self.assertEqual(self.applied, [])
        self.board_jobs[("gh", "acme")].append(posting("acme", 11))
        self.scores = {"gh-11": 90}
        fastlane.cycle()
        self.assertEqual(self.applied, [["gh-11"]])

    def test_a_board_that_failed_is_learned_when_it_first_answers(self):
        fastlane.cycle()
        self.boards = [("gh", "acme")]
        self.board_jobs = {("gh", "acme"): [posting("acme", 10)]}
        self.scores = {"gh-10": 95}
        self.board_down = {("gh", "acme")}
        fastlane.cycle()                                              # no answer: not learned
        self.board_down = set()
        fastlane.cycle()
        self.assertEqual(self.applied, [])                            # gh-10 was already up: learned

    def test_board_and_feed_copies_of_one_posting_are_one_posting(self):
        fastlane.cycle()
        self.boards = [("gh", "acme")]
        fastlane.cycle()                                              # board learned (empty)
        p = posting("acme", 20)
        self.board_jobs = {("gh", "acme"): [p]}
        self.feed.append(dict(p, job_id="simplify::x", apply_url=p["apply_url"] + "?gh_src=simplify"))
        self.scores = {"gh-20": 90, "simplify::x": 90}
        c = fastlane.cycle()
        self.assertEqual(c["new"], 1)
        self.assertEqual(len(self.applied[0]), 1)

    def test_dead_boards_are_skipped(self):
        from jobbot import board_health
        h = board_health.Health()
        for _ in range(board_health.DEAD_AFTER_NIGHTS):
            h.today = (datetime.now().date() - timedelta(days=_ + 1)).isoformat()
            h.record_404("gh", "gone")
        h.today = datetime.now().date().isoformat()
        h.save()
        self.boards = [("gh", "acme"), ("gh", "gone")]
        fastlane._commit_boards(fastlane.poll_boards())
        self.assertEqual(self.fetched, [[("gh", "acme")]])
        self.assertEqual(fastlane.load_boards_state()["dead_skipped"], 1)

    def test_a_404_today_is_not_asked_again_today(self):
        self.boards = [("gh", "acme"), ("as", "moved")]
        self.board_404 = {("as", "moved")}
        fastlane._commit_boards(fastlane.poll_boards())
        fastlane._commit_boards(fastlane.poll_boards())
        self.assertEqual(self.fetched, [[("gh", "acme"), ("as", "moved")], [("gh", "acme")]])
        self.assertEqual(fastlane.load_boards_state()["dead_skipped"], 1)

    def test_the_watcher_never_writes_board_health(self):
        self.boards = [("gh", "acme")]
        fastlane._commit_boards(fastlane.poll_boards())
        self.assertFalse((self.tmp / "board_health.json").exists())

    def test_overrun_shrinks_the_next_slice(self):
        import types
        self.boards = [("gh", f"b{n}") for n in range(60)]
        clock = iter([0.0, 400.0, 1000.0, 1010.0])
        fake_time = types.SimpleNamespace(monotonic=lambda: next(clock), time=__import__("time").time)
        with mock.patch.object(fastlane, "BOARD_SLICES", 4), mock.patch.object(fastlane, "time", fake_time):
            fastlane._commit_boards(fastlane.poll_boards())           # 400 s against a 150 s budget
            self.assertEqual(fastlane.load_boards_state()["slices"], 11)
            fastlane._commit_boards(fastlane.poll_boards())
        self.assertLess(len(self.fetched[1]), len(self.fetched[0]))

    def test_custom_domain_greenhouse_postings_get_the_public_form(self):
        row = fastlane._board_row("gh", "stripe", {"job_id": "gh-4000000001",
                                                     "apply_url": "https://stripe.com/jobs/search?gh_jid=4000000001"})
        self.assertEqual(row["apply_url"], "https://job-boards.greenhouse.io/stripe/jobs/4000000001")
        self.assertEqual(row["listing_url"], "https://stripe.com/jobs/search?gh_jid=4000000001")
        self.assertEqual(fastlane.job_key(row), "gh:4000000001")

    def test_status_shows_board_coverage(self):
        self.boards = [("gh", "acme"), ("as", "beta")]
        self.priority = {"gh:acme"}
        fastlane._commit_boards(fastlane.poll_boards())
        text = "\n".join(fastlane.board_status_lines())
        self.assertIn("boards: 2 in rotation", text)
        self.assertIn("1 priority", text)
        self.assertIn("next slice: 1/1", text)
        self.assertIn("last full rotation: ", text)

    def test_boards_off_changes_nothing(self):
        self.boards = [("gh", "acme")]
        with mock.patch.object(fastlane, "BOARDS_ON", False):
            fastlane.cycle()
        self.assertEqual(self.fetched, [])


class TestBoardList(unittest.TestCase):
    def test_board_tasks_is_the_nightly_list_for_the_kinds_asked(self):
        from jobbot import ats_client
        with mock.patch.object(ats_client.board_discovery, "greenhouse_boards", return_value=["g1"]), \
                mock.patch.object(ats_client.board_discovery, "lever_boards", return_value=["l1"]), \
                mock.patch.object(ats_client.board_discovery, "ashby_boards", return_value=["a1"]), \
                mock.patch.object(ats_client.board_discovery, "smartrecruiters_boards", return_value=[]), \
                mock.patch.object(ats_client.board_discovery, "workable_boards", return_value=[]):
            self.assertEqual(ats_client.board_tasks(), [("gh", "g1"), ("lv", "l1"), ("as", "a1")])
            self.assertEqual(ats_client.board_tasks(("gh", "as")), [("gh", "g1"), ("as", "a1")])

    def test_lever_waits_while_it_is_a_handoff_portal(self):
        from jobbot.orchestrator import contracts as C
        with mock.patch.dict("os.environ", {"FASTLANE_BOARD_KINDS": ""}):
            kinds = fastlane.board_kinds()
        self.assertIn("gh", kinds)
        self.assertEqual("lv" in kinds, "lever" not in C.HANDOFF_PORTALS)
        with mock.patch.dict("os.environ", {"FASTLANE_BOARD_KINDS": "gh,as,lv"}):
            self.assertEqual(fastlane.board_kinds(), ("gh", "as", "lv"))

    def test_fetch_boards_reports_each_board(self):
        from jobbot import ats_client
        def gh(slug, health=None):
            if slug == "gone":
                raise _http404()
            return [{"job_id": f"gh-{slug}"}]

        with mock.patch.object(ats_client, "_FETCHERS", {
                "gh": gh, "lv": None, "as": lambda slug, health=None: [], "sr": None, "wk": None}):
            res: dict = {}
            jobs, _ = ats_client.fetch_boards([("gh", "a"), ("gh", "gone"), ("as", "e")], results=res)
        self.assertEqual(res, {("gh", "a"): [{"job_id": "gh-a"}], ("gh", "gone"): None, ("as", "e"): []})


def _http404():
    import requests
    resp = requests.Response()
    resp.status_code = 404
    return requests.HTTPError("404", response=resp)


if __name__ == "__main__":
    unittest.main()
