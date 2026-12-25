"""preflight must prove neo is DRIVABLE, not merely reachable.

On 2026-10-04 `browseros_reachable` passed (the MCP server answered an
initialize) while neo had no browser window: `tabs action="new"` returned
"No browser window available" and `windows action="create"` returned
"No profile available". Preflight said "all preconditions hold", apply span
up five workers, and every one of them did nothing. Five agent sessions, zero
applications.
"""
import unittest
from unittest import mock

from jobbot.orchestrator.phases import preflight


class TestBrowserosUsable(unittest.TestCase):
    def _usable(self, windows_text, sid="s1", why=""):
        with mock.patch.object(preflight, "_mcp_session",
                               return_value=(sid, why) if sid else (None, why)), \
             mock.patch.object(preflight, "_mcp_call", return_value=windows_text):
            return preflight.browseros_usable()

    def test_a_listed_window_passes(self):
        self.assertIsNone(self._usable("Window 1: 2 tabs"))

    def test_no_windows_found_fails(self):
        self.assertIsNotNone(self._usable("No windows found."))

    def test_no_browser_window_available_fails(self):
        self.assertIsNotNone(self._usable("CDP error: No browser window available"))

    def test_no_profile_available_fails(self):
        self.assertIsNotNone(self._usable("CDP error: No profile available"))

    def test_the_message_says_what_to_do(self):
        why = self._usable("No windows found.")
        self.assertIn("open a neo window", why)

    def test_the_message_quotes_what_neo_said(self):
        self.assertIn("No windows found.", self._usable("No windows found."))

    def test_silent_call_fails_rather_than_passing(self):
        """An empty answer is not evidence of a usable browser."""
        self.assertIsNotNone(self._usable(""))

    def test_unreachable_server_reports_its_own_reason(self):
        why = self._usable("", sid=None, why="not reachable at http://x")
        self.assertIn("not reachable", why)

    def test_match_is_case_insensitive(self):
        self.assertIsNotNone(self._usable("NO WINDOWS FOUND."))


class TestChecksUsesBothProbes(unittest.TestCase):
    def test_unusable_browser_is_a_preflight_problem(self):
        from jobbot.orchestrator import contracts as C

        with mock.patch.object(preflight, "browseros_reachable", return_value=None), \
             mock.patch.object(preflight, "browseros_usable",
                               return_value="neo has no browser window"), \
             mock.patch.object(preflight.lock, "held_by", return_value=True), \
             mock.patch("jobbot.orchestrator.neo_recovery.recover", return_value=False):
            problems = preflight.checks(C.RunContext("r"))
        self.assertTrue(any("no browser window" in p for p in problems), problems)

    def test_reachable_failure_short_circuits(self):
        """If the server is down there is no point asking it for windows."""
        from jobbot.orchestrator import contracts as C

        with mock.patch.object(preflight, "browseros_reachable", return_value="down"), \
             mock.patch.object(preflight, "browseros_usable") as usable, \
             mock.patch.object(preflight.lock, "held_by", return_value=True), \
             mock.patch("jobbot.orchestrator.neo_recovery.recover", return_value=False):
            preflight.checks(C.RunContext("r"))
        usable.assert_not_called()


if __name__ == "__main__":
    unittest.main()
