"""neo recovery in preflight: one bounded attempt, never touches another app.

No test here launches or quits a real app: every shell command goes through a
fake Mac, and `neo_recovery._run` itself refuses real commands under a test
runner (checked below).
"""
import unittest
from unittest import mock

from jobbot.orchestrator import contracts as C
from jobbot.orchestrator import neo_recovery as R
from jobbot.orchestrator.phases import preflight


class FakeMac:
    """Just enough of macOS: one app, port 9010, windows, a clock."""

    def __init__(self, *, running=False, listening=False, windows=0, port_owner=None,
                 boot_polls=2, quit_works=True, create_says="Window 7 created",
                 relaunch_fixes=True, never_listens=False):
        self.running, self.listening, self.windows = running, listening, windows
        self.port_owner = port_owner          # (pid, name) of a foreign app, or None
        self.boot_polls = boot_polls          # polls before a launched neo binds 9010
        self.quit_works = quit_works
        self.create_says = create_says
        self.relaunch_fixes = relaunch_fixes
        self.never_listens = never_listens
        self.commands: list[list[str]] = []
        self.clock = 0.0
        self._booting = None

    # -- the four shell commands neo_recovery uses -------------------------
    def run(self, cmd, timeout=20.0):
        self.commands.append(cmd)
        tool = cmd[0]
        if tool == "lsof":
            if self.port_owner:
                return 0, f"p{self.port_owner[0]}\nc{self.port_owner[1]}\n"
            return (0, "p4242\ncBrowserOS\n") if self.listening else (1, "")
        if tool == "open":
            self.running = True
            self._booting = 0 if not self.never_listens else None
            return 0, ""
        if tool == "osascript" and cmd[-1].endswith("is running"):
            return 0, ("true\n" if self.running else "false\n")
        if tool == "osascript" and cmd[-1].startswith("quit app"):
            if self.quit_works:
                self.running = self.listening = False
                self.windows = 0
            return 0, ""
        raise AssertionError(f"unexpected command {cmd}")

    def sleep(self, sec):
        self.clock += sec
        if self._booting is not None:
            self._booting += 1
            if self._booting >= self.boot_polls:
                self.listening = True
                if self.relaunch_fixes:
                    self.windows = 1
                self._booting = None

    def now(self):
        return self.clock

    # -- what preflight's probes would see ---------------------------------
    def probe(self):
        if self.port_owner:
            return "BrowserOS neo not reachable at http://127.0.0.1:9010/mcp: HTTP Error 426: Upgrade Required"
        if not self.listening:
            return "BrowserOS neo not reachable at http://127.0.0.1:9010/mcp: [Errno 61] Connection refused"
        if not self.windows:
            return "BrowserOS neo is running but has no browser window (No windows found.)"
        return None

    def create_window(self):
        if "profile" not in self.create_says.lower():
            self.windows = 1
        return self.create_says

    def tools(self):
        """Command names, with the AppleScript quit shown as "quit"."""
        out = []
        for c in self.commands:
            if c[0] == "osascript" and c[-1].startswith("quit app"):
                out.append("quit")
            elif c[0] == "osascript":
                out.append("is-running")
            else:
                out.append(c[0])
        return out

    def recover(self):
        log: list[str] = []
        with mock.patch.object(R, "_run", self.run), \
             mock.patch.object(R, "_sleep", self.sleep), \
             mock.patch.object(R, "_now", self.now), \
             mock.patch.object(R.sys, "platform", "darwin"):
            ok = R.recover(self.probe() or "", self.probe, self.create_window, log)
        return ok, log


class TestThreeFailureModes(unittest.TestCase):
    def test_refused_and_not_running_launches_it(self):
        mac = FakeMac(running=False)
        ok, log = mac.recover()
        self.assertTrue(ok, log)
        self.assertIn("open", mac.tools())
        self.assertNotIn("quit", mac.tools())
        self.assertTrue(any("launching" in l for l in log))

    def test_refused_while_running_waits_then_restarts(self):
        mac = FakeMac(running=True, listening=False)
        ok, log = mac.recover()
        self.assertTrue(ok, log)
        self.assertEqual(mac.tools().count("quit"), 1)
        self.assertEqual(mac.tools().count("open"), 1)

    def test_no_window_is_fixed_by_creating_one(self):
        mac = FakeMac(running=True, listening=True, windows=0)
        ok, log = mac.recover()
        self.assertTrue(ok, log)
        self.assertNotIn("open", mac.tools())
        self.assertNotIn("quit", mac.tools())

    def test_no_profile_available_quits_and_relaunches(self):
        mac = FakeMac(running=True, listening=True, windows=0,
                      create_says="CDP error: No profile available")
        ok, log = mac.recover()
        self.assertTrue(ok, log)
        self.assertEqual(mac.tools().count("quit"), 1)
        self.assertEqual(mac.tools().count("open"), 1)
        self.assertLess(mac.tools().index("quit"), mac.tools().index("open"))


class TestForeignPortOwner(unittest.TestCase):
    def test_other_app_on_9010_is_never_touched(self):
        mac = FakeMac(running=True, port_owner=(777, "lghub_agent"))
        ok, log = mac.recover()
        self.assertFalse(ok)
        self.assertNotIn("open", mac.tools())
        self.assertNotIn("quit", mac.tools())
        self.assertTrue(any("lghub_agent" in l and "777" in l for l in log), log)


class TestBounded(unittest.TestCase):
    def test_one_attempt_then_fails(self):
        """Relaunch does not help: exactly one quit, one launch, then give up."""
        mac = FakeMac(running=True, listening=True, windows=0,
                      create_says="CDP error: No profile available", relaunch_fixes=False)
        ok, log = mac.recover()
        self.assertFalse(ok)
        self.assertEqual(mac.tools().count("quit"), 1)
        self.assertEqual(mac.tools().count("open"), 1)
        self.assertTrue(any("still unusable" in l for l in log), log)

    def test_port_never_binds_gives_up_after_the_wait(self):
        mac = FakeMac(running=False, never_listens=True)
        ok, log = mac.recover()
        self.assertFalse(ok)
        self.assertEqual(mac.tools().count("open"), 1)
        self.assertLessEqual(mac.clock, R.LAUNCH_WAIT_SEC + R.POLL_SEC)
        self.assertTrue(any("not ready" in l for l in log), log)

    def test_app_that_will_not_quit_is_not_forced(self):
        mac = FakeMac(running=True, listening=True, windows=0, quit_works=False,
                      create_says="CDP error: No profile available")
        ok, log = mac.recover()
        self.assertFalse(ok)
        self.assertNotIn("open", mac.tools())
        self.assertFalse(any("kill" in " ".join(c) for c in mac.commands))
        self.assertTrue(any("did not exit" in l for l in log), log)

    def test_not_macos_does_nothing(self):
        log = []
        with mock.patch.object(R.sys, "platform", "linux"), \
             mock.patch.object(R, "_run", side_effect=AssertionError("ran a command")):
            self.assertFalse(R.recover("refused", lambda: "x", lambda: "", log))
        self.assertIn("not macOS", log[0])


class TestNoRealCommandsUnderTests(unittest.TestCase):
    def test_run_refuses_without_spawning(self):
        with mock.patch.object(R.subprocess, "run", side_effect=AssertionError("spawned")):
            rc, out = R._run(["open", "-a", "BrowserOS neo"])
        self.assertEqual(rc, 127)
        self.assertIn("refused", out)


class TestNeoRunning(unittest.TestCase):
    def test_asks_applescript_about_the_app_not_pgrep(self):
        seen = []

        def run(cmd, timeout=20.0):
            seen.append(cmd)
            return 0, "true\n"

        with mock.patch.object(R, "_run", run):
            self.assertTrue(R.neo_running())
        self.assertEqual(seen[0][0], "osascript")
        self.assertIn('application "BrowserOS neo" is running', seen[0][-1])

    def test_process_name_list_is_configurable(self):
        self.assertTrue(R.is_neo("BrowserOS"))
        self.assertFalse(R.is_neo("lghub_agent"))
        with mock.patch.object(R, "NEO_PROCESS_NAMES", ("browseros", "neo-mcp")):
            self.assertTrue(R.is_neo("neo-mcp-server"))


class TestClassify(unittest.TestCase):
    def test_modes(self):
        self.assertEqual(R.classify("not reachable ... HTTP Error 426: Upgrade Required"), "foreign")
        self.assertEqual(R.classify("not reachable ... [Errno 61] Connection refused"), "refused")
        self.assertEqual(R.classify("has no browser window (No windows found.)"), "no_window")
        self.assertEqual(R.classify("CDP error: No profile available"), "no_window")


class TestPreflightUsesRecovery(unittest.TestCase):
    def _checks(self, *, holds_lock, probe_results, recover_result=False):
        log: list[str] = []
        with mock.patch.object(preflight, "_browser_probe", side_effect=probe_results), \
             mock.patch.object(preflight.lock, "held_by", return_value=holds_lock), \
             mock.patch.object(R, "recover", return_value=recover_result) as rec:
            problems = preflight.checks(C.RunContext("r"), log)
        return problems, log, rec

    def test_recovery_only_while_this_run_holds_the_lock(self):
        problems, log, rec = self._checks(holds_lock=False, probe_results=["Connection refused"])
        rec.assert_not_called()
        self.assertTrue(any("not attempted" in l for l in log))
        self.assertIn("Connection refused", problems)

    def test_successful_recovery_clears_the_problem(self):
        problems, _, rec = self._checks(holds_lock=True, probe_results=["Connection refused"],
                                        recover_result=True)
        rec.assert_called_once()
        self.assertFalse(any("refused" in p for p in problems), problems)

    def test_failed_recovery_fails_exactly_as_before(self):
        problems, _, rec = self._checks(holds_lock=True, probe_results=["Connection refused"])
        rec.assert_called_once()
        self.assertIn("Connection refused", problems)

    def test_healthy_neo_is_left_alone(self):
        problems, log, rec = self._checks(holds_lock=True, probe_results=[None])
        rec.assert_not_called()
        self.assertEqual(log, [])

    def test_recovery_crash_is_logged_not_raised(self):
        log: list[str] = []
        with mock.patch.object(preflight, "_browser_probe", return_value="Connection refused"), \
             mock.patch.object(preflight.lock, "held_by", return_value=True), \
             mock.patch.object(R, "recover", side_effect=RuntimeError("boom")):
            problems = preflight.checks(C.RunContext("r"), log)
        self.assertIn("Connection refused", problems)
        self.assertTrue(any("crashed" in l for l in log))

    def test_phase_notes_put_the_problem_first_then_the_steps(self):
        import asyncio

        def fake_checks(ctx, log):
            log.append("neo recovery: launching BrowserOS neo")
            return ["BrowserOS neo not reachable"]

        with mock.patch.object(preflight, "checks", side_effect=fake_checks):
            res = asyncio.run(preflight.run(C.RunContext("r")))
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.notes[0], "BrowserOS neo not reachable")
        self.assertIn("neo recovery: launching BrowserOS neo", res.notes)


class TestEveningCheck(unittest.TestCase):
    def test_broken_neo_alerts_on_telegram(self):
        from jobbot import telegram

        with mock.patch.object(preflight, "browseros_reachable", return_value="Connection refused"), \
             mock.patch.object(R.sys, "platform", "linux"), \
             mock.patch.object(telegram, "notify", return_value=True) as send:
            self.assertEqual(R.main(["check", "--telegram"]), 1)
        send.assert_called_once()
        self.assertIn("Connection refused", send.call_args.args[0])

    def test_healthy_neo_sends_nothing(self):
        from jobbot import telegram

        with mock.patch.object(preflight, "browseros_reachable", return_value=None), \
             mock.patch.object(preflight, "browseros_usable", return_value=None), \
             mock.patch.object(telegram, "notify") as send:
            self.assertEqual(R.main(["check", "--telegram"]), 0)
        send.assert_not_called()

    def test_check_never_tries_to_recover(self):
        with mock.patch.object(preflight, "browseros_reachable", return_value="Connection refused"), \
             mock.patch.object(R.sys, "platform", "linux"), \
             mock.patch.object(R, "recover", side_effect=AssertionError("recovered")):
            self.assertEqual(R.main(["check"]), 1)


if __name__ == "__main__":
    unittest.main()
