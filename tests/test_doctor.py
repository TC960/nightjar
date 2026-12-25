"""jobbot.doctor: each check, with everything outside the process mocked.

No test here opens a socket, runs a subprocess, reads ~/.claude.json or a
real profile: sockets, subprocess and `which` are injected, files live in
temporary directories, and the profile is a minimal one written per test.
"""
import io
import os
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from jobbot import doctor, profile


def _tmp(test: unittest.TestCase) -> Path:
    d = tempfile.TemporaryDirectory()
    test.addCleanup(d.cleanup)
    return Path(d.name)


class _Resp:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TestPython(unittest.TestCase):
    def test_too_old_fails(self):
        self.assertEqual(doctor.check_python((3, 9, 18)).status, "FAIL")

    def test_three_ten_is_the_floor(self):
        self.assertEqual(doctor.check_python((3, 10, 14)).status, "PASS")

    def test_current_passes(self):
        c = doctor.check_python((3, 12, 4))
        self.assertEqual(c.status, "PASS")
        self.assertIn("3.12.4", c.detail)


class TestVenv(unittest.TestCase):
    def _root_with_venv(self) -> Path:
        root = _tmp(self)
        py = doctor._venv_python(root)
        py.parent.mkdir(parents=True)
        py.write_text("")
        return root

    def test_no_venv_fails(self):
        c = doctor.check_venv(_tmp(self), prefix="/usr")
        self.assertEqual(c.status, "FAIL")
        self.assertIn("python3 -m venv .venv", c.fix)

    def test_inside_the_repo_venv_passes(self):
        root = self._root_with_venv()
        self.assertEqual(doctor.check_venv(root, prefix=str(root / ".venv")).status, "PASS")

    def test_another_interpreter_warns(self):
        root = self._root_with_venv()
        c = doctor.check_venv(root, prefix="/usr/local")
        self.assertEqual(c.status, "WARN")
        self.assertIn(".venv/bin/python -m jobbot.doctor", c.fix)


class TestRequirements(unittest.TestCase):
    def test_parse_skips_comments_and_keeps_specifiers(self):
        text = ("# header\nrequests>=2.31,<3   # why\n\nclaude-agent-sdk==0.2.158\n"
                "-r other.txt\nPyYAML\n")
        self.assertEqual(doctor.parse_requirements(text), [
            ("requests", [">=2.31", "<3"]), ("claude-agent-sdk", ["==0.2.158"]), ("PyYAML", [])])

    def test_version_ok(self):
        self.assertTrue(doctor.version_ok("2.32.5", [">=2.31", "<3"]))
        self.assertFalse(doctor.version_ok("3.0.0", [">=2.31", "<3"]))
        self.assertTrue(doctor.version_ok("1.6.0", [">=0.68", "<1.7"]))
        self.assertFalse(doctor.version_ok("1.7.0", ["<1.7"]))
        self.assertTrue(doctor.version_ok("0.2.158", ["==0.2.158"]))
        self.assertFalse(doctor.version_ok("0.2.157", ["==0.2.158"]))
        self.assertTrue(doctor.version_ok("1.0.0rc1", [">=1.0"]))

    def test_repo_requirements_all_map_to_a_module(self):
        """Every line of the real requirements.txt parses, and the three whose
        module name differs from the distribution are mapped."""
        dists = [d for d, _ in doctor.parse_requirements(
            (doctor.ROOT / "requirements.txt").read_text())]
        self.assertIn("claude-agent-sdk", dists)
        self.assertIn("anthropic", dists)
        for d in dists:
            module = doctor.IMPORT_NAMES.get(d.lower(), d.lower().replace("-", "_"))
            self.assertRegex(module, r"^[a-z_][a-z0-9_]*$")


class TestPackages(unittest.TestCase):
    def _root(self, text: str) -> Path:
        root = _tmp(self)
        (root / "requirements.txt").write_text(text)
        return root

    def test_missing_module_fails_and_names_it(self):
        root = self._root("python-dotenv>=1.0\nPyYAML>=6\n")
        seen = []

        def importer(name):
            seen.append(name)
            if name == "yaml":
                raise ImportError("no yaml")

        c = doctor.check_packages(root, importer=importer, version_of=lambda d: "6.0")
        self.assertEqual(c.status, "FAIL")
        self.assertIn("PyYAML", c.detail)
        self.assertEqual(seen, ["dotenv", "yaml"])   # mapped import names
        self.assertIn("pip install -r requirements.txt", c.fix)

    def test_wrong_version_warns(self):
        root = self._root("claude-agent-sdk==0.2.158\n")
        c = doctor.check_packages(root, importer=lambda n: None, version_of=lambda d: "0.2.100")
        self.assertEqual(c.status, "WARN")
        self.assertIn("0.2.100", c.detail)

    def test_all_present_passes(self):
        root = self._root("requests>=2.31,<3\nanthropic>=0.68,<1.7\n")
        c = doctor.check_packages(root, importer=lambda n: None,
                                  version_of=lambda d: {"requests": "2.32.0", "anthropic": "1.6.0"}[d])
        self.assertEqual(c.status, "PASS")

    def test_no_requirements_file_fails(self):
        self.assertEqual(doctor.check_packages(_tmp(self)).status, "FAIL")


class TestEnv(unittest.TestCase):
    SECRET = "sk-ant-test-not-a-real-key-123"

    def test_missing_file_fails(self):
        c = doctor.check_env(_tmp(self), environ={})[0]
        self.assertEqual(c.status, "FAIL")
        self.assertIn("cp .env.example .env", c.fix)

    def test_empty_key_fails(self):
        root = _tmp(self)
        (root / ".env").write_text("ANTHROPIC_API_KEY=\n")
        self.assertEqual(doctor.check_env(root, environ={})[0].status, "FAIL")

    def test_key_in_file_passes_and_is_never_printed(self):
        root = _tmp(self)
        (root / ".env").write_text(f"# comment\nANTHROPIC_API_KEY={self.SECRET}\n")
        c = doctor.check_env(root, environ={})[0]
        self.assertEqual(c.status, "PASS")
        self.assertNotIn(self.SECRET, c.detail + c.fix)

    def test_key_only_in_shell_warns(self):
        root = _tmp(self)
        (root / ".env").write_text("ANTHROPIC_API_KEY=\n")
        c = doctor.check_env(root, environ={"ANTHROPIC_API_KEY": self.SECRET})[0]
        self.assertEqual(c.status, "WARN")
        self.assertNotIn(self.SECRET, c.detail + c.fix)

    def test_read_env_file_handles_quotes_export_and_comments(self):
        root = _tmp(self)
        (root / ".env").write_text(
            "# c\nexport A=1\nB=\"two words\"\nC='x'\nD=4   # trailing\nnot a pair\nE=   # no value\n")
        self.assertEqual(doctor.read_env_file(root / ".env"),
                         {"A": "1", "B": "two words", "C": "x", "D": "4", "E": ""})


class TestGitignore(unittest.TestCase):
    def test_both_listed_passes(self):
        root = _tmp(self)
        (root / ".gitignore").write_text("profile/\n.env\nout/\n")
        self.assertEqual(doctor.check_gitignore(root).status, "PASS")

    def test_missing_entry_warns(self):
        root = _tmp(self)
        (root / ".gitignore").write_text("out/\n")
        c = doctor.check_gitignore(root)
        self.assertEqual(c.status, "WARN")
        self.assertIn(".env", c.detail)

    def test_the_repo_gitignore_passes(self):
        self.assertEqual(doctor.check_gitignore(doctor.ROOT).status, "PASS")


ANSWERS = """identity:
  first_name: Test
  last_name: Person
  email: test@example.com
education:
  school: Example University
  degree: BS
  major: Computer Science
  start_month: August
  start_year: "2026"
work_authorization:
  US:
    authorized_to_work: true
    require_sponsorship_now: false
    require_sponsorship_future: false
"""

SEARCH = """countries:
  US:
    job_types: [newgrad]
    role_domains: [SWE]
application_profiles:
  full_time:
    expected_graduation: "December 2030"
    resume_pdf: "resumes/resume.pdf"
apply_profiles: [full_time]
"""


class TestProfileAndResumes(unittest.TestCase):
    """A minimal profile of our own, so edits to profile.example/ cannot move these."""

    def _use(self, pdir: Path) -> None:
        patcher = mock.patch.dict(os.environ, {"PROFILE_DIR": str(pdir)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(profile.reload)
        profile.reload()

    def _profile(self, answers=ANSWERS, search=SEARCH, brief="Wants SWE roles.") -> Path:
        pdir = _tmp(self) / "profile"
        (pdir / "resumes").mkdir(parents=True)
        (pdir / "answers.yml").write_text(answers)
        (pdir / "search.yml").write_text(search)
        (pdir / "candidate_profile.md").write_text(brief)
        self._use(pdir)
        return pdir

    def test_no_profile_warns_and_points_at_onboard(self):
        self._use(_tmp(self) / "profile")
        c = doctor.check_profile()
        self.assertEqual(c.status, "WARN")
        self.assertIn("/onboard", c.fix)
        self.assertEqual(doctor.check_resumes().status, "INFO")

    def test_the_example_profile_warns(self):
        self._use(profile.EXAMPLE_DIR)
        c = doctor.check_profile()
        self.assertEqual(c.status, "WARN")
        self.assertIn("FICTIONAL", c.detail)
        self.assertIn("/onboard", c.fix)

    def test_complete_profile_passes(self):
        self._profile()
        c = doctor.check_profile()
        self.assertEqual(c.status, "PASS", c.detail)

    def test_resume_problems_are_left_to_the_resume_line(self):
        """As in preflight: profile.problems()' resume_pdf lines are not the
        profile line's to report, whatever else problems() learns to check."""
        self._profile()
        resume_only = ["search.yml: application_profiles.full_time.resume_pdf /x.pdf does not exist"]
        with mock.patch.object(profile, "problems", return_value=resume_only):
            self.assertEqual(doctor.check_profile().status, "PASS")
        with mock.patch.object(profile, "problems", return_value=resume_only + ["answers.yml: x is empty"]):
            c = doctor.check_profile()
        self.assertEqual(c.status, "FAIL")
        self.assertIn("1 problem", c.detail)

    def test_missing_required_key_fails(self):
        self._profile(answers=ANSWERS.replace("  email: test@example.com\n", ""))
        c = doctor.check_profile()
        self.assertEqual(c.status, "FAIL")
        self.assertIn("identity.email", c.detail)
        self.assertIn("jobbot.profile check", c.fix)

    def test_empty_brief_fails(self):
        self._profile(brief="")
        self.assertEqual(doctor.check_profile().status, "FAIL")

    def test_yaml_error_fails_without_raising(self):
        self._profile(answers="identity: [unclosed\n")
        self.assertEqual(doctor.check_profile().status, "FAIL")

    def test_missing_resume_is_the_resume_lines_failure(self):
        self._profile()
        c = doctor.check_profile()
        self.assertEqual(c.status, "PASS", c.detail)   # not reported twice
        c = doctor.check_resumes()
        self.assertEqual(c.status, "FAIL")
        self.assertIn("missing", c.detail)

    def test_a_non_pdf_resume_fails(self):
        pdir = self._profile()
        (pdir / "resumes" / "resume.pdf").write_text("not a pdf")
        c = doctor.check_resumes()
        self.assertEqual(c.status, "FAIL")
        self.assertIn("not a PDF", c.detail)

    def test_a_pdf_resume_passes(self):
        pdir = self._profile()
        (pdir / "resumes" / "resume.pdf").write_bytes(b"%PDF-1.7\n")
        c = doctor.check_resumes()
        self.assertEqual(c.status, "PASS")
        self.assertIn("full_time", c.detail)

    def test_tailoring_switch_is_read_from_search_yml(self):
        self._profile(search=SEARCH + "resume_tailoring:\n  enabled: true\n")
        self.assertTrue(doctor._tailoring_enabled())

    def test_tailoring_defaults_off(self):
        self._profile()
        self.assertFalse(doctor._tailoring_enabled())


class TestClaudeCli(unittest.TestCase):
    def test_not_on_path_fails(self):
        run = mock.Mock()
        c = doctor.check_claude_cli(which=lambda n: None, run=run)
        self.assertEqual(c.status, "FAIL")
        run.assert_not_called()

    def test_version_passes(self):
        run = mock.Mock(return_value=subprocess.CompletedProcess(
            ["claude", "--version"], 0, stdout="2.1.0 (Claude Code)\n", stderr=""))
        c = doctor.check_claude_cli(which=lambda n: "/usr/local/bin/claude", run=run)
        self.assertEqual(c.status, "PASS")
        self.assertIn("2.1.0", c.detail)
        self.assertEqual(run.call_args.args[0], ["/usr/local/bin/claude", "--version"])
        self.assertLessEqual(run.call_args.kwargs["timeout"], 3)

    def test_hang_warns(self):
        def run(*a, **k):
            raise subprocess.TimeoutExpired("claude", 3)
        self.assertEqual(doctor.check_claude_cli(which=lambda n: "/x/claude", run=run).status, "WARN")

    def test_nonzero_exit_warns(self):
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="boom"))
        self.assertEqual(doctor.check_claude_cli(which=lambda n: "/x/claude", run=run).status, "WARN")


class TestMcpRegistration(unittest.TestCase):
    def _config(self, text: str) -> Path:
        p = _tmp(self) / ".claude.json"
        p.write_text(text)
        return p

    def test_no_config_warns_with_the_add_command(self):
        c = doctor.check_mcp_registration(_tmp(self) / ".claude.json", root=_tmp(self))
        self.assertEqual(c.status, "WARN")
        self.assertIn(doctor.MCP_ADD, c.fix)

    def test_user_scope_passes(self):
        cfg = self._config('{"mcpServers": {"browseros-neo": {"type": "http", '
                           '"url": "http://127.0.0.1:9010/mcp"}}}')
        self.assertEqual(doctor.check_mcp_registration(cfg, root=_tmp(self)).status, "PASS")

    def test_other_url_warns(self):
        cfg = self._config('{"mcpServers": {"browseros-neo": {"type": "http", '
                           '"url": "http://127.0.0.1:9100/mcp"}}}')
        c = doctor.check_mcp_registration(cfg, root=_tmp(self))
        self.assertEqual(c.status, "WARN")
        self.assertNotIn("9100", c.detail)   # never echoes the file's contents

    def test_project_scope_only_warns(self):
        cfg = self._config('{"projects": {"/some/repo": {"mcpServers": {"browseros-neo": {}}}}}')
        c = doctor.check_mcp_registration(cfg, root=_tmp(self))
        self.assertEqual(c.status, "WARN")
        self.assertIn("user-scope", c.detail)

    def test_project_mcp_json_only_warns(self):
        root = _tmp(self)
        (root / ".mcp.json").write_text('{"mcpServers": {"browseros-neo": {}}}')
        c = doctor.check_mcp_registration(self._config("{}"), root=root)
        self.assertEqual(c.status, "WARN")
        self.assertIn("project", c.detail)

    def test_absent_warns(self):
        c = doctor.check_mcp_registration(self._config('{"mcpServers": {}}'), root=_tmp(self))
        self.assertEqual(c.status, "WARN")
        self.assertIn("--scope user", c.fix)

    def test_unreadable_json_warns(self):
        c = doctor.check_mcp_registration(self._config("{not json"), root=_tmp(self))
        self.assertEqual(c.status, "WARN")


class TestBrowser(unittest.TestCase):
    def _connect_ok(self, *a, **k):
        return mock.Mock()

    def test_refused_warns_and_never_posts(self):
        urlopen = mock.Mock()

        def refuse(*a, **k):
            raise ConnectionRefusedError(61, "refused")

        c = doctor.check_browser(connect=refuse, urlopen=urlopen)
        self.assertEqual(c.status, "WARN")
        self.assertIn("9010", c.detail)
        urlopen.assert_not_called()

    def test_only_localhost_with_a_short_timeout(self):
        connect = mock.Mock(return_value=mock.Mock())
        urlopen = mock.Mock(return_value=_Resp(200))
        c = doctor.check_browser(connect=connect, urlopen=urlopen)
        self.assertEqual(c.status, "PASS")
        self.assertEqual(connect.call_args.args[0], ("127.0.0.1", 9010))
        self.assertLessEqual(connect.call_args.kwargs["timeout"], 1)
        req = urlopen.call_args.args[0]
        self.assertTrue(req.full_url.startswith("http://127.0.0.1:9010/"))
        self.assertLessEqual(urlopen.call_args.kwargs["timeout"], 2)

    def test_426_names_the_port_conflict(self):
        def urlopen(*a, **k):
            raise urllib.error.HTTPError(doctor.BROWSEROS_URL, 426, "Upgrade Required", {}, io.BytesIO())
        c = doctor.check_browser(connect=self._connect_ok, urlopen=urlopen)
        self.assertEqual(c.status, "WARN")
        self.assertIn("426", c.detail)

    def test_silent_port_warns(self):
        def urlopen(*a, **k):
            raise socket.timeout("timed out")
        self.assertEqual(doctor.check_browser(connect=self._connect_ok, urlopen=urlopen).status, "WARN")

    def test_url_matches_preflight(self):
        from jobbot.orchestrator.phases import preflight
        self.assertEqual(doctor.BROWSEROS_URL, preflight.BROWSEROS_URL)
        self.assertEqual(f"http://{doctor.BROWSEROS_HOST}:{doctor.BROWSEROS_PORT}/mcp",
                         preflight.BROWSEROS_URL)


class TestOptional(unittest.TestCase):
    def test_telegram_vars_match_the_module(self):
        from jobbot import telegram
        self.assertEqual(doctor.TELEGRAM_VARS, telegram.TOKEN_VARS + telegram.CHAT_VARS)

    def test_telegram_absent_is_info(self):
        self.assertEqual(doctor.check_telegram(environ={}, env_file={}).status, "INFO")

    def test_telegram_both_set_passes(self):
        c = doctor.check_telegram(environ={"TELEGRAM_BOT_TOKEN": "t"}, env_file={"TELEGRAM_CHAT_ID": "1"})
        self.assertEqual(c.status, "PASS")

    def test_telegram_half_set_warns(self):
        c = doctor.check_telegram(environ={"TELEGRAM_BOT_TOKEN": "secret-token"}, env_file={})
        self.assertEqual(c.status, "WARN")
        self.assertNotIn("secret-token", c.detail + c.fix)

    def test_latex(self):
        self.assertEqual(doctor.check_latex(True, finder=lambda: None).status, "WARN")
        self.assertEqual(doctor.check_latex(True, finder=lambda: "/usr/bin/latexmk").status, "PASS")
        self.assertEqual(doctor.check_latex(False, finder=lambda: None).status, "INFO")
        self.assertEqual(doctor.check_latex(False, finder=lambda: "/usr/bin/latexmk").status, "INFO")

    def test_poppler(self):
        self.assertEqual(doctor.check_poppler(which=lambda n: None).status, "WARN")
        self.assertEqual(doctor.check_poppler(which=lambda n: "/usr/bin/pdftotext").status, "PASS")


class TestMachine(unittest.TestCase):
    def test_platform(self):
        self.assertEqual(doctor.check_platform("darwin").status, "PASS")
        c = doctor.check_platform("linux")
        self.assertEqual(c.status, "WARN")
        self.assertIn("discovery and ranking run here", c.detail)

    def test_location_under_desktop_warns(self):
        home = _tmp(self)
        root = home / "Desktop" / "repo"
        root.mkdir(parents=True)
        c = doctor.check_location(root, platform="darwin", home=home)
        self.assertEqual(c.status, "WARN")
        self.assertIn("Operation not permitted", c.detail)

    def test_location_elsewhere_passes(self):
        home = _tmp(self)
        root = home / "src" / "repo"
        root.mkdir(parents=True)
        self.assertEqual(doctor.check_location(root, platform="darwin", home=home).status, "PASS")

    def test_location_not_checked_off_macos(self):
        self.assertIsNone(doctor.check_location(_tmp(self), platform="linux", home=_tmp(self)))

    def test_lock(self):
        root = _tmp(self)
        self.assertEqual(doctor.check_lock(root).status, "PASS")
        (root / "out" / ".overnight.lock").mkdir(parents=True)
        c = doctor.check_lock(root)
        self.assertEqual(c.status, "WARN")
        self.assertIn("unlock-info", c.fix)
        self.assertTrue((root / "out" / ".overnight.lock").exists())   # never removed


class TestReport(unittest.TestCase):
    def _sections(self, *checks):
        return [("Core", list(checks))]

    def test_any_fail_exits_one(self):
        text, code = doctor.summary(self._sections(
            doctor.Check("PASS", "python", "ok"), doctor.Check("FAIL", ".env", "missing", "cp")))
        self.assertEqual(code, 1)
        self.assertIn("1 fail", text)

    def test_warnings_alone_exit_zero(self):
        _, code = doctor.summary(self._sections(doctor.Check("WARN", "browser", "down", "start it")))
        self.assertEqual(code, 0)

    def test_no_profile_points_at_onboard(self):
        text, _ = doctor.summary(self._sections(doctor.Check("WARN", "profile", "none", "/onboard")))
        self.assertIn("/onboard", text)

    def test_render_shows_fix_only_when_not_passing(self):
        out = doctor.render(self._sections(doctor.Check("PASS", "a", "fine", "unused hint"),
                                           doctor.Check("WARN", "b", "meh", "do this")))
        self.assertIn("PASS  a", out)
        self.assertNotIn("unused hint", out)
        self.assertIn("fix: do this", out)

    def test_main_prints_and_returns_the_exit_code(self):
        sections = self._sections(doctor.Check("FAIL", "venv", "no .venv", "python3 -m venv .venv"))
        with mock.patch.object(doctor, "run_checks", return_value=sections), \
                mock.patch.object(doctor, "_load_dotenv"), \
                mock.patch("sys.stdout") as out:
            code = doctor.main([])
        self.assertEqual(code, 1)
        printed = "".join(str(c.args[0]) for c in out.write.call_args_list if c.args)
        self.assertIn("FAIL  venv", printed)


if __name__ == "__main__":
    unittest.main()
