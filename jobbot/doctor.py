"""Is this machine ready to run the pipeline? One line per requirement.

    .venv/bin/python -m jobbot.doctor

Prints PASS / INFO / WARN / FAIL with a one-line fix under anything that is
not a PASS, and exits 1 if any line is a FAIL. INSTALL.md runs it after every
stage, and the /setup command (.claude/commands/setup.md) is built on it.

What counts as a FAIL is what breaks discovery and ranking or makes the
orchestrator's preflight refuse a run: Python, the repo's .venv, the packages
in requirements.txt, ANTHROPIC_API_KEY, a profile that does not pass
`python -m jobbot.profile check`, a missing resume, no Claude Code CLI.
The browser, the Gmail connector, Telegram, LaTeX and poppler are WARN or
INFO: discovery and ranking run without them, and the doctor says what
each one is for.

Each check names the code it mirrors, so a change there can be followed here:

| Check | Source of the requirement |
|---|---|
| python | `claude-agent-sdk` and `anthropic` declare Requires-Python >=3.10 (CI tests 3.12) |
| venv | `deploy/nightly.sh` and the launchd templates run `<repo>/.venv/bin/python` |
| packages | `requirements.txt` |
| env | `.env.example`; `orchestrator/phases/preflight.py` refuses a run with discovery but no ANTHROPIC_API_KEY |
| profile, resumes | `jobbot.profile.problems()` and `orchestrator/invariants.base_resume_violations()` |
| claude | the Agent SDK sessions (`orchestrator/agents.py`) run under your Claude Code login |
| mcp | `agents.py` loads user-scope MCP servers (`setting_sources=["user"]`); workers call `mcp__browseros-neo__*` |
| browser | `preflight.BROWSEROS_URL` (an MCP `initialize`, as preflight sends) |
| gmail | `orchestrator/smoke.py` is the only real check (it needs a live session) |
| telegram | `jobbot.telegram.TOKEN_VARS` / `CHAT_VARS` |
| latex | `tailor._find_latexmk`, used only when search.yml `resume_tailoring.enabled` |
| poppler | `resume_text.py`, `resume_gates.py`, `ats_keywords.py` shell out to `pdftotext` |
| platform, location | Keychain (`accounts.py`), launchd, `neo_recovery.py`, `runner._keep_awake`; docs/overnight-setup.md |
| lock | `contracts.LOCK` (`out/.overnight.lock`) |

Never prints a secret: for a key it says only whether it is set. Makes no
network call except to 127.0.0.1 (the browser's MCP port), and finishes in a
few seconds.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

ROOT = Path(__file__).resolve().parent.parent

#: Where BrowserOS neo serves MCP. Must equal preflight.BROWSEROS_URL (a test
#: holds them together); not imported, so the doctor still runs when a package
#: preflight needs is missing.
BROWSEROS_URL = "http://127.0.0.1:9010/mcp"
BROWSEROS_HOST, BROWSEROS_PORT = "127.0.0.1", 9010
#: The MCP server name every worker's tool names use (mcp__browseros-neo__*).
BROWSEROS_SERVER = "browseros-neo"
MCP_ADD = (f"claude mcp add --scope user --transport http {BROWSEROS_SERVER} {BROWSEROS_URL}")

#: Keys the pipeline cannot run without. Everything else in .env.example is optional.
REQUIRED_ENV = ("ANTHROPIC_API_KEY",)
#: Must equal jobbot.telegram.TOKEN_VARS + CHAT_VARS (a test holds them together).
TELEGRAM_VARS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")

#: requirements.txt distribution name -> the module it installs, where they differ.
IMPORT_NAMES = {"python-dotenv": "dotenv", "pyyaml": "yaml", "claude-agent-sdk": "claude_agent_sdk"}

#: macOS folders launchd may not touch (TCC): "Operation not permitted".
PROTECTED_DIRS = ("Desktop", "Documents", "Downloads")

PY = ".venv/bin/python"
STATUSES = ("PASS", "INFO", "WARN", "FAIL")


@dataclass
class Check:
    status: str          # PASS / INFO / WARN / FAIL
    name: str
    detail: str
    fix: str = ""


# ------------------------------------------------------------------- core


def check_python(version_info=None) -> Check:
    v = version_info or sys.version_info
    shown = f"Python {v[0]}.{v[1]}.{v[2]}"
    if (v[0], v[1]) < (3, 10):
        return Check("FAIL", "python", f"{shown}: claude-agent-sdk and anthropic need 3.10 or newer",
                     "install Python 3.12 (what CI tests; macOS: brew install python@3.12), "
                     "then: python3.12 -m venv .venv")
    return Check("PASS", "python", shown)


def _venv_python(root: Path) -> Path:
    return root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def check_venv(root: Path = ROOT, prefix: str | None = None) -> Check:
    venv = root / ".venv"
    if not _venv_python(root).exists():
        return Check("FAIL", "venv", "no .venv in the repo (deploy/nightly.sh and the launchd "
                     "templates run .venv/bin/python)",
                     "python3 -m venv .venv && .venv/bin/pip install -r requirements.txt")
    here = Path(prefix if prefix is not None else sys.prefix)
    try:
        same = here.resolve() == venv.resolve()
    except OSError:
        same = False
    if not same:
        return Check("WARN", "venv", f".venv exists, but this interpreter is "
                     f"{sys.executable if prefix is None else here}, not the repo's .venv",
                     f"run the doctor (and everything else) as {PY} -m jobbot.doctor")
    return Check("PASS", "venv", "running in the repo's .venv")


_REQ_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*([^#;]*)")


def parse_requirements(text: str) -> list[tuple[str, list[str]]]:
    """[(distribution, ["op version", ...])] from requirements.txt text."""
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = _REQ_LINE.match(line)
        if not m:
            continue
        specs = [s.strip() for s in m.group(2).split(",") if s.strip()]
        out.append((m.group(1), specs))
    return out


def _vtuple(v: str) -> tuple[int, ...]:
    parts = []
    for p in v.strip().split("."):
        m = re.match(r"\d+", p)
        parts.append(int(m.group()) if m else 0)
    return tuple(parts)


def version_ok(installed: str, specs: Iterable[str]) -> bool:
    """A small stand-in for `packaging`: >=, <=, >, <, ==, != on dotted numbers."""
    have = _vtuple(installed)
    for spec in specs:
        m = re.match(r"(>=|<=|==|!=|~=|>|<)\s*(\S+)", spec)
        if not m:
            continue
        op, want = m.group(1), _vtuple(m.group(2))
        n = max(len(have), len(want))
        a, b = have + (0,) * (n - len(have)), want + (0,) * (n - len(want))
        ok = {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b,
              "==": a == b, "!=": a != b, "~=": a >= b}[op]
        if not ok:
            return False
    return True


def check_packages(root: Path = ROOT,
                   importer: Callable[[str], object] = importlib.import_module,
                   version_of: Callable[[str], str] = importlib.metadata.version) -> Check:
    req = root / "requirements.txt"
    if not req.exists():
        return Check("FAIL", "packages", "requirements.txt is missing", "restore it from git")
    wanted = parse_requirements(req.read_text())
    missing, mismatched = [], []
    for dist, specs in wanted:
        module = IMPORT_NAMES.get(dist.lower(), dist.lower().replace("-", "_"))
        try:
            importer(module)
        except ModuleNotFoundError:
            missing.append(dist)
            continue
        except Exception as exc:  # a broken install can raise anything on import
            missing.append(f"{dist} ({type(exc).__name__}: {str(exc)[:80]})")
            continue
        try:
            have = version_of(dist)
        except Exception:
            continue
        if specs and not version_ok(have, specs):
            mismatched.append(f"{dist} {have} (wants {','.join(specs)})")
    fix = f"{PY} -m pip install -r requirements.txt"
    if missing:
        return Check("FAIL", "packages", "cannot import: " + ", ".join(missing), fix)
    if mismatched:
        return Check("WARN", "packages", "installed, wrong version: " + "; ".join(mismatched), fix)
    return Check("PASS", "packages", f"all {len(wanted)} in requirements.txt import")


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE pairs from a .env file (comments, `export` and quotes handled)."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if value[:1] in ("'", '"') and value[-1:] == value[:1] and len(value) >= 2:
            value = value[1:-1]
        elif value.startswith("#"):      # KEY=   # a comment, no value
            value = ""
        else:
            value = value.split(" #", 1)[0].strip()
        out[key] = value
    return out


def check_env(root: Path = ROOT, environ: dict | None = None) -> list[Check]:
    environ = os.environ if environ is None else environ
    path = root / ".env"
    if not path.exists():
        return [Check("FAIL", ".env", ".env is missing",
                      "cp .env.example .env, then paste your Anthropic API key after ANTHROPIC_API_KEY=")]
    values = read_env_file(path)
    out = []
    for key in REQUIRED_ENV:
        in_file = bool(values.get(key, "").strip())
        in_env = bool(str(environ.get(key, "")).strip())
        if in_file:
            out.append(Check("PASS", ".env", f"{key} is set in .env"))
        elif in_env:
            out.append(Check("WARN", ".env", f"{key} is set in your shell, not in .env; scheduled "
                             "runs never read your shell profile",
                             f"put {key}=... in .env (and remove the shell export)"))
        else:
            out.append(Check("FAIL", ".env", f"{key} is empty: ranking cannot run",
                             f"add {key}=... to .env (create a key at console.anthropic.com)"))
    return out


def check_gitignore(root: Path = ROOT) -> Check:
    gi = root / ".gitignore"
    lines = {l.strip().rstrip("/") for l in gi.read_text().splitlines()} if gi.exists() else set()
    missing = [p for p in (".env", "profile") if p not in lines]
    if missing:
        return Check("WARN", "gitignore", f".gitignore does not list {', '.join(missing)}: "
                     "your key or profile could be committed",
                     "restore .gitignore from git (it lists .env and profile/)")
    return Check("PASS", "gitignore", ".env and profile/ are gitignored")


def _profile_module():
    from jobbot import profile  # needs PyYAML; the packages line reports that
    return profile


def check_profile(root: Path = ROOT) -> Check:
    try:
        profile = _profile_module()
    except Exception as exc:  # the packages line already FAILs for a missing PyYAML
        return Check("INFO", "profile", f"skipped: jobbot.profile does not import ({exc})",
                     f"{PY} -m pip install -r requirements.txt")
    profile.reload()
    pdir = profile.profile_dir()
    onboard = "type /onboard in Claude Code (or: cp -R profile.example profile, then edit every file)"
    if profile.is_example():
        return Check("WARN", "profile", f"PROFILE_DIR is the FICTIONAL {pdir.name}/: discovery works, "
                     "apply runs refuse it", onboard)
    if not pdir.exists():
        has_example = (root / "profile.example").exists()
        return Check("WARN", "profile", f"no profile yet ({pdir})"
                     + (" -- only profile.example/ exists" if has_example else ""), onboard)
    # Resume files are check_resumes' to report, as in preflight.profile_checks.
    try:
        found = [p for p in profile.problems() if ".resume_pdf " not in p]
    except Exception as exc:  # e.g. a YAML syntax error
        return Check("FAIL", "profile", f"{pdir.name}/ does not load ({type(exc).__name__}: {exc})",
                     f"fix the file it names, then: {PY} -m jobbot.profile check")
    if found:
        more = f" (+{len(found) - 2} more)" if len(found) > 2 else ""
        return Check("FAIL", "profile", f"{len(found)} problem(s): " + "; ".join(found[:2]) + more,
                     f"{PY} -m jobbot.profile check lists them all; fix each in {pdir.name}/")
    return Check("PASS", "profile", f"{pdir} passes jobbot.profile check")


def check_resumes() -> Check:
    try:
        profile = _profile_module()
        profile.reload()
        if profile.is_example() or not profile.profile_dir().exists():
            return Check("INFO", "resumes", "skipped until you have a profile")
        profs, names = profile.application_profiles(), profile.apply_profiles()
    except Exception as exc:
        return Check("INFO", "resumes", f"skipped: the profile does not load ({exc})")
    bad, good = [], []
    for name in names:
        resume = (profs.get(name) or {}).get("resume_pdf")
        if not resume:
            bad.append(f"application_profiles.{name} has no resume_pdf")
            continue
        p = Path(resume)
        try:
            with p.open("rb") as fh:
                head = fh.read(5)
        except OSError:
            bad.append(f"{name}: {p} is missing")
            continue
        if head != b"%PDF-":
            bad.append(f"{name}: {p} is not a PDF")
            continue
        good.append(name)
    if bad:
        return Check("FAIL", "resumes", "; ".join(bad),
                     "copy your resume PDF to the path search.yml names (code never creates one)")
    detail = f"{len(good)} resume PDF(s) present ({', '.join(good)})"
    try:
        transcript = profile.document("transcript_pdf")
    except Exception:
        transcript = None
    if transcript is not None and not transcript.exists():
        return Check("WARN", "resumes", detail + f"; transcript {transcript} is missing",
                     "put the file there or clear documents.transcript_pdf in search.yml")
    return Check("PASS", "resumes", detail)


# ------------------------------------------------- Claude and the browser


def check_claude_cli(which: Callable[[str], str | None] = shutil.which,
                     run: Callable = subprocess.run) -> Check:
    exe = which("claude")
    fix = "install Claude Code (https://claude.com/claude-code), run `claude` once and sign in"
    if not exe:
        return Check("FAIL", "claude", "the Claude Code CLI is not on PATH", fix)
    try:
        p = run([exe, "--version"], capture_output=True, text=True, timeout=3)
    except Exception as exc:
        return Check("WARN", "claude", f"`claude --version` did not finish ({type(exc).__name__})", fix)
    if p.returncode != 0:
        return Check("WARN", "claude", f"`claude --version` exited {p.returncode}", fix)
    version = ((p.stdout or "").strip().splitlines() or ["?"])[0]
    version = version.replace("(Claude Code)", "").strip()[:60]
    return Check("PASS", "claude", f"Claude Code {version}")


def claude_config_path() -> Path:
    return Path.home() / ".claude.json"


def check_mcp_registration(config: Path | None = None, root: Path = ROOT) -> Check:
    """Is browseros-neo registered at user scope in ~/.claude.json?

    Agent sessions load user settings only (agents.py, setting_sources=["user"]),
    and every worker's tool names start mcp__browseros-neo__, so both the scope
    and the name matter. Reads the one key; prints nothing from the file.
    """
    config = config or claude_config_path()
    fix = MCP_ADD
    if not config.exists():
        return Check("WARN", "mcp", f"no {config.name}: Claude Code has not been set up on this account",
                     "run `claude` once and sign in, then: " + fix)
    try:
        data = json.loads(config.read_text())
    except Exception as exc:
        return Check("WARN", "mcp", f"could not read {config.name} ({type(exc).__name__})", fix)
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    entry = (servers or {}).get(BROWSEROS_SERVER) if isinstance(servers, dict) else None
    if isinstance(entry, dict):
        url = str(entry.get("url") or "").rstrip("/")
        if url and url != BROWSEROS_URL:
            return Check("WARN", "mcp", f"{BROWSEROS_SERVER} is registered with a different URL "
                         f"than the {BROWSEROS_URL} preflight probes",
                         f"claude mcp remove --scope user {BROWSEROS_SERVER}, then: {fix}")
        return Check("PASS", "mcp", f"{BROWSEROS_SERVER} is registered at user scope")
    projects = data.get("projects") if isinstance(data, dict) else None
    other = [proj for proj, spec in (projects.items() if isinstance(projects, dict) else ())
             if isinstance(spec, dict) and BROWSEROS_SERVER in (spec.get("mcpServers") or {})]
    project_file = root / ".mcp.json"
    if project_file.exists() and BROWSEROS_SERVER in project_file.read_text(errors="replace"):
        other.append(str(project_file))
    if other:
        return Check("WARN", "mcp", f"{BROWSEROS_SERVER} is registered for a project only; agent "
                     "sessions load user-scope MCP servers", fix)
    return Check("WARN", "mcp", f"no MCP server named {BROWSEROS_SERVER} in Claude Code's user config "
                 "(apply workers drive the browser through it)", fix)


def check_browser(connect: Callable = socket.create_connection,
                  urlopen: Callable = urllib.request.urlopen) -> Check:
    """Does BrowserOS neo answer an MCP initialize on 127.0.0.1:9010?

    Preflight also asks it for a window (preflight.browseros_usable); the
    doctor only proves the server is up. WARN, not FAIL: discovery and
    ranking do not use the browser.
    """
    start = "start BrowserOS neo (and keep a normal window open); discovery and ranking work without it"
    try:
        connect((BROWSEROS_HOST, BROWSEROS_PORT), timeout=0.5).close()
    except OSError:
        return Check("WARN", "browser", f"nothing is listening on {BROWSEROS_HOST}:{BROWSEROS_PORT}", start)
    payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                          "clientInfo": {"name": "jobbot-doctor", "version": "1"}}}
    req = urllib.request.Request(
        BROWSEROS_URL, data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"})
    try:
        with urlopen(req, timeout=2) as r:
            status = getattr(r, "status", 200)
    except urllib.error.HTTPError as e:
        status = e.code
        e.close()
    except Exception as exc:
        return Check("WARN", "browser", f"port {BROWSEROS_PORT} is open but did not answer MCP "
                     f"({type(exc).__name__})", "quit and relaunch BrowserOS neo")
    if status == 200:
        return Check("PASS", "browser", f"BrowserOS neo answers at {BROWSEROS_URL}")
    if status == 426:
        return Check("WARN", "browser", f"port {BROWSEROS_PORT} answered HTTP 426: another app owns it "
                     "(Logitech G HUB is a known one)", "quit that app, then relaunch BrowserOS neo")
    return Check("WARN", "browser", f"{BROWSEROS_URL} answered HTTP {status}", "quit and relaunch BrowserOS neo")


def check_gmail() -> Check:
    return Check("INFO", "gmail", "the claude.ai Gmail connector cannot be checked without a live session",
                 f"connect Gmail in your claude.ai account, then: {PY} -m jobbot.orchestrator.smoke")


# --------------------------------------------------------------- optional


def check_telegram(environ: dict | None = None, env_file: dict | None = None) -> Check:
    environ = os.environ if environ is None else environ
    env_file = env_file or {}
    have = [k for k in TELEGRAM_VARS
            if str(environ.get(k, "")).strip() or str(env_file.get(k, "")).strip()]
    if len(have) == len(TELEGRAM_VARS):
        return Check("PASS", "telegram", "configured (optional)",
                     f"delivery test: {PY} -m jobbot.telegram test")
    if have:
        missing = [k for k in TELEGRAM_VARS if k not in have]
        return Check("WARN", "telegram", f"{have[0]} is set but {', '.join(missing)} is not: "
                     "nothing will be sent", f"{PY} -m jobbot.telegram setup prints your chat id")
    return Check("INFO", "telegram", "not configured (optional phone notifications)",
                 "see the setup steps at the top of jobbot/telegram.py")


def _find_latexmk() -> str | None:
    try:
        from jobbot.tailor import _find_latexmk as find
        return find()
    except Exception:
        return shutil.which("latexmk")


def _tailoring_enabled() -> bool:
    try:
        profile = _profile_module()
        if profile.is_example() or not profile.profile_dir().exists():
            return False
        raw = profile.search().get("resume_tailoring") or {}
        return isinstance(raw, dict) and raw.get("enabled") is True
    except Exception:
        return False


def check_latex(enabled: bool | None = None, finder: Callable[[], str | None] = _find_latexmk) -> Check:
    enabled = _tailoring_enabled() if enabled is None else enabled
    exe = finder()
    if enabled and not exe:
        return Check("WARN", "latex", "resume tailoring is on, but latexmk was not found: every "
                     "application will upload the base resume",
                     "install a TeX distribution (e.g. MacTeX) or set PERSONAL_LATEXMK_PATH in .env")
    if enabled:
        return Check("PASS", "latex", f"latexmk found ({exe}); resume tailoring is on")
    return Check("INFO", "latex", "resume tailoring is off (optional; docs/ats-keywords.md)"
                 + (f"; latexmk found ({exe})" if exe else "; it needs latexmk"))


def check_poppler(which: Callable[[str], str | None] = shutil.which) -> Check:
    exe = which("pdftotext")
    if exe:
        return Check("PASS", "poppler", f"pdftotext found ({exe})")
    return Check("WARN", "poppler", "pdftotext not found: onboarding cannot read your resume, and "
                 "Workday experience entries and resume tailoring need it",
                 "brew install poppler (Linux: your distro's poppler package, e.g. poppler-utils)")


# ----------------------------------------------------------- this machine


def check_platform(platform: str | None = None) -> Check:
    platform = platform or sys.platform
    if platform == "darwin":
        return Check("PASS", "platform", "macOS")
    return Check("WARN", "platform", f"{platform}: discovery and ranking run here; portal accounts "
                 "(Keychain), launchd, neo auto-restart and keep-awake are macOS-only",
                 "use a Mac for the apply runs and the schedule")


def check_location(root: Path = ROOT, platform: str | None = None, home: Path | None = None) -> Check | None:
    if (platform or sys.platform) != "darwin":
        return None
    home = home or Path.home()
    for name in PROTECTED_DIRS:
        try:
            root.resolve().relative_to((home / name).resolve())
        except ValueError:
            continue
        return Check("WARN", "location", f"the repo is under ~/{name}: launchd jobs get "
                     "\"Operation not permitted\" there",
                     "move the repo to a folder such as ~/src/, then recreate .venv there")
    return Check("PASS", "location", "outside ~/Desktop, ~/Documents and ~/Downloads")


def check_lock(root: Path = ROOT) -> Check:
    lock = root / "out" / ".overnight.lock"
    if lock.exists():
        return Check("WARN", "lock", "out/.overnight.lock exists: a run is live, or one died without "
                     "releasing it, and the next run will refuse to start",
                     f"{PY} -m jobbot.orchestrator unlock-info; rmdir it only after reading that "
                     "run's log, never during a live run")
    return Check("PASS", "lock", "no run holds the lock")


# -------------------------------------------------------------------- run


def run_checks(root: Path = ROOT) -> list[tuple[str, list[Check]]]:
    env_file = read_env_file(root / ".env")
    sections: list[tuple[str, list[Check]]] = [
        ("Core: discovery and ranking", [
            check_python(), check_venv(root), check_packages(root), *check_env(root),
            check_profile(root), check_resumes(),
        ]),
        ("Claude Code and the browser: applying", [
            check_claude_cli(), check_mcp_registration(root=root), check_browser(), check_gmail(),
        ]),
        ("Optional", [check_telegram(env_file=env_file), check_latex(), check_poppler()]),
        ("This machine", [c for c in (check_platform(), check_location(root),
                                      check_gitignore(root), check_lock(root)) if c is not None]),
    ]
    return sections


def render(sections: list[tuple[str, list[Check]]]) -> str:
    lines = []
    for title, checks in sections:
        lines.append(f"\n{title}")
        for c in checks:
            lines.append(f"  {c.status:4}  {c.name:10} {c.detail}")
            if c.fix and c.status != "PASS":
                lines.append(f"  {'':4}  {'':10} fix: {c.fix}")
    return "\n".join(lines)


def summary(sections: list[tuple[str, list[Check]]]) -> tuple[str, int]:
    every = [c for _, cs in sections for c in cs]
    counts = {s: sum(1 for c in every if c.status == s) for s in STATUSES}
    head = ", ".join(f"{counts[s]} {s.lower()}" for s in ("FAIL", "WARN", "PASS", "INFO"))
    if counts["FAIL"]:
        nxt = f"fix each FAIL, then rerun {PY} -m jobbot.doctor"
    elif any(c.name == "profile" and c.status == "WARN" for c in every):
        nxt = "next: type /onboard in Claude Code"
    else:
        nxt = (f"next: {PY} -m jobbot.orchestrator.smoke, then a dry run that never submits "
               "(INSTALL.md)")
    return f"\n{head}. {nxt}", (1 if counts["FAIL"] else 0)


def _load_dotenv(root: Path) -> None:
    """Load <repo>/.env the way the pipeline does (never overriding the
    environment), so PROFILE_DIR set there is honoured."""
    try:
        from dotenv import load_dotenv
    except Exception:
        return
    load_dotenv(root / ".env", override=False)


def main(argv: list[str] | None = None) -> int:
    import argparse

    argparse.ArgumentParser(prog="python -m jobbot.doctor",
                            description="Check every requirement; exit 1 on any FAIL.").parse_args(argv)
    _load_dotenv(ROOT)
    print(f"jobbot.doctor: {ROOT}")
    sections = run_checks(ROOT)
    print(render(sections))
    text, code = summary(sections)
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
