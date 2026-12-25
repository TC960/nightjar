# Install

Step-by-step setup, written so Claude Code can follow it literally (type
`/setup` in Claude Code and it will). Every step has the command, what
success looks like, and what to do when it fails. Steps marked **(you)** need
the person at the keyboard: an API key, an app install, a sign-in. Claude
stops at those and says exactly what to do.

The checker for every step:

```bash
.venv/bin/python -m jobbot.doctor      # before step 2 creates .venv: python3 -m jobbot.doctor
```

It prints one `PASS` / `INFO` / `WARN` / `FAIL` line per requirement with a
fix under each non-pass, and exits 1 on any `FAIL`. It never prints a secret
and only talks to `127.0.0.1`. (It is this repo's own checker, not Claude
Code's built-in `/doctor`.)

What is required and what is optional, with costs: [README.md, Requirements](README.md#requirements).

---

## 1. Put the repo in the right place

```bash
pwd && test -f jobbot/doctor.py && echo "repo root OK"
```

- **Success:** prints the folder and `repo root OK`. On macOS the folder is
  **not** under `~/Desktop`, `~/Documents` or `~/Downloads`.
- **Failure:** no `repo root OK` means you are not at the repo root: `cd`
  into the folder that holds `jobbot/`. If the repo is under one of those
  three folders and you will ever schedule runs, move it first (for example
  to `~/src/`): macOS blocks launchd there ("Operation not permitted"), and a
  `.venv` does not survive a move. Moving it is the user's call; ask.

Not cloned yet? **(you)**: `git clone https://github.com/TC960/nightjar.git ~/src/nightjar && cd ~/src/nightjar && claude`

## 2. Python and the venv

```bash
python3 --version
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m jobbot.doctor
```

- **Success:** Python is 3.10 or newer; pip ends with `Successfully installed`;
  the doctor shows `PASS python`, `PASS venv`, `PASS packages`.
- **Failure:**
  - Python older than 3.10: pip stops with `No matching distribution found
    for claude-agent-sdk==0.2.158` (it and `anthropic` require 3.10+).
    Install a newer Python (macOS: `brew install python@3.12`),
    `rm -rf .venv`, and repeat with `python3.12 -m venv .venv`. CI tests 3.12.
  - `WARN venv`: you ran the doctor with another interpreter. Always use
    `.venv/bin/python`. The scheduled scripts hard-code it, and a Python
    without `anthropic` makes ranking fail soft into an unranked queue.

## 3. `.env` and the Anthropic API key

```bash
test -f .env || cp .env.example .env
git check-ignore .env        # must print: .env
```

**(you)** Open `.env` in an editor and paste an Anthropic API key after
`ANTHROPIC_API_KEY=` (create one in the Anthropic Console,
console.anthropic.com). Claude: do not ask for the key in the chat and never
print `.env`.

- Keep the key in `.env`, not in a shell `export`: scheduled runs never read
  your shell profile, and `jobbot/orchestrator/agents.py` notes that a key in
  the CLI's environment makes it authenticate with the key instead of your
  claude.ai login, which hides the Gmail connector. (Agent sessions remove the
  key from their environment for that reason; ranking, in-process, uses it.)
- **Never commit `.env`.** `.gitignore` lists it.
- Every other key in `.env.example` is optional: Telegram (step 10), `APIFY_TOKEN`
  (paid extra sources), `PROFILE_DIR`, `FUNDING_RADAR_DIR`, discovery knobs.
- **Success:** `git check-ignore` prints `.env`; the doctor shows `PASS .env`
  and `PASS gitignore`.
- **Failure:** `FAIL .env ... is empty`: the key is not saved in the file.
  `WARN .env ... set in your shell`: move it into `.env`.

## 4. Poppler (recommended)

```bash
command -v pdftotext || brew install poppler
```

`pdftotext` reads your resume during onboarding (`jobbot/resume_text.py`),
fills Workday experience entries, and checks tailored resumes. On Linux use
your distribution's poppler package (e.g. `poppler-utils`).

- **Success:** `PASS poppler`.
- **Failure:** without Homebrew, ask the user how they install packages. It is
  a WARN, not a blocker.

LaTeX (`latexmk`, e.g. MacTeX) is needed **only** for resume keyword tailoring,
which is off by default (`docs/ats-keywords.md`). Skip it now.

## 5. Claude Code, signed in **(you)**

```bash
claude --version
```

- **Success:** prints a version; `PASS claude`. You are already in Claude
  Code if you typed `/setup`.
- **(you)** Claude Code must be signed in with a **claude.ai account** (run
  `claude`, then `/login` if asked). The orchestrator's agent sessions run on
  the Claude Agent SDK under that login, not under the API key: apply workers
  use `claude-sonnet-5-5`; the verifier, the Gmail responses scan and the smoke
  test use `claude-opus-5-5` (`jobbot/orchestrator/contracts.py`). The SDK
  ships its own copy of the CLI, but it uses the login you make here.
- **Failure:** `FAIL claude`: install Claude Code (https://claude.com/claude-code)
  and make sure `claude` is on `PATH`.

## 6. The browser: BrowserOS neo

Apply workers fill forms in a real, signed-in browser, BrowserOS neo, through
its MCP server at `http://127.0.0.1:9010/mcp`. Discovery and ranking do not
need it; you can finish setup and onboarding without it and come back.

**(you)**
1. Install the BrowserOS neo app and open it. (This repo does not pin a
   version or a download location.) Use its normal profile in a normal
   window, never a guest or private window.
2. Add it to System Settings → General → Login Items, and leave it running.
3. In it, sign in to the email account your applications use, block
   notifications and popups (a JavaScript `alert()` silently blocks every
   later browser command), and turn off any "continue where you left off"
   restore prompt.

Then register it with Claude Code, **at user scope and under exactly this
name** (agent sessions load only user-scope MCP servers, and every worker's
tools are named `mcp__browseros-neo__*`):

```bash
claude mcp add --scope user --transport http browseros-neo http://127.0.0.1:9010/mcp
claude mcp list
.venv/bin/python -m jobbot.doctor
```

- **Success:** `claude mcp list` shows `browseros-neo`; the doctor shows
  `PASS mcp` and `PASS browser`.
- **Failure:**
  - `WARN mcp ... registered for a project only` or a different URL:
    `claude mcp remove browseros-neo` (with the scope it was added at),
    then the `add` command above.
  - `WARN browser ... nothing is listening on 127.0.0.1:9010`: neo is not
    running. Open it.
  - `WARN browser ... HTTP 426`: another app owns port 9010 (Logitech G HUB
    is a known one). Quit it, then relaunch neo.
  - Later, preflight says "no browser window" or "No profile available":
    quit and relaunch neo.

## 7. The Gmail connector **(you)**, then the smoke test

**(you)** Connect the **Gmail** connector to the same claude.ai account
Claude Code is signed into (claude.ai connector settings), for the inbox your
applications use (`identity.email` in your profile). Agent sessions use it
read-only: workers read emailed verification codes, the verifier reads
confirmation emails, the responses phase reads employer replies. Every Gmail
tool that sends, drafts, labels or deletes is denied in code.

```bash
.venv/bin/python -m jobbot.orchestrator.smoke
```

It starts two tiny real agent sessions (read-only: they list browser tabs and
search the inbox) and prints a line each.

- **Success:** `PASS  browseros`, `PASS  gmail`, and `SKIP  telegram` (or
  `PASS` once step 10 is done). Exit code 0.
- **Failure:**
  - `FAIL browseros`: redo step 6 (neo running, registered as above).
  - `FAIL gmail`: the connector is not connected to the claude.ai account
    Claude Code uses, or Claude Code is not signed in with a claude.ai
    account.
  - Both fail with a session error: Claude Code is not signed in (step 5).

## 8. Run the tests

```bash
PROFILE_DIR=profile.example .venv/bin/python -m unittest discover -s tests -q
```

About a thousand tests; under a minute on a laptop. They run only on the
fictional `profile.example/` and never touch the network.

- **Success:** the last line is `OK`.
- **Failure:** report the failing test names and the first traceback to the
  user. Do not edit tests to make them pass.

## 9. Your profile: `/onboard`

Type **`/onboard`** in Claude Code. Claude interviews you (about 30 minutes)
and writes `profile/` (gitignored): `answers.yml`, `search.yml`,
`candidate_profile.md`, `free_text_answers.md`, and your resume PDFs in
`profile/resumes/`. See [ONBOARDING.md](ONBOARDING.md).

```bash
.venv/bin/python -m jobbot.profile check
.venv/bin/python -m jobbot.doctor
```

- **Success:** `ready`; the doctor shows `PASS profile` and `PASS resumes`,
  and no `FAIL`.
- **Failure:** fix each problem `jobbot.profile check` lists, in `profile/`.
  `FAIL resumes`: copy your PDF to the path `search.yml` names; code never
  creates a resume.

## 10. Optional extras

- **Telegram notifications** (one message per verified submission, plus the
  run brief). **(you)** create a bot with @BotFather and put
  `TELEGRAM_BOT_TOKEN=` in `.env`; message the bot once; then
  `.venv/bin/python -m jobbot.telegram setup` prints the chat id for
  `TELEGRAM_CHAT_ID=`; `.venv/bin/python -m jobbot.telegram test` should reach
  your phone. Doctor: `PASS telegram`.
- **Resume keyword tailoring**: LaTeX resume source plus `latexmk`;
  `docs/ats-keywords.md`. Doctor: `PASS latex` once it is enabled.

## 11. Discovery, then one dry run that never submits

Discovery and ranking (what the nightly run does first). A full crawl takes
from under an hour to several, so start it detached and check on it; do not
run it inside a time-limited task (Claude Code's background Bash stops at two
hours):

```bash
mkdir -p out/logs
.venv/bin/python -c "import subprocess; p = subprocess.Popen(['bash', 'deploy/nightly.sh'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True); print('pid', p.pid)"
tail -3 out/logs/nightly-$(date +%Y-%m-%d).log
```

- **Success:** the log ends with `=== done HH:MM:SS ===` and a `--- queue
  summary ---` listing scored jobs; `data/personal_applications.jsonl`
  exists. A quiet log for a while is not a hang (output is buffered).
- **Failure:** `FATAL: ... cannot import anthropic`: step 2. `run_personal
  exited 1`: the overwrite guard kept the previous queue because no job was
  scored; check the key (step 3). Ranking looks wrong: sharpen
  `profile/candidate_profile.md` and rerun.

Then fill **one** real application and stop before the submit click:

```bash
.venv/bin/python -m jobbot.orchestrator run --mode prepare --skip-discover --limit 1 --portals greenhouse
```

`--limit 1` caps each portal at one attempt; `--portals greenhouse` keeps it
to one worker (use `ashby` if the queue has no Greenhouse rows). Preflight
refuses to run on the fictional example profile, without neo, or while
another run holds `out/.overnight.lock`. Run it in the background and wait.

- **Success:** the last line is `[orchestrator] run <id> finished: ok` (or
  `degraded`), and `out/applications/pdfs/DRYRUN-*-answers.json` exists.
  Check it, then read every answer with the user:
  `.venv/bin/python -m jobbot.form_lint out/applications/pdfs/DRYRUN-<file>-answers.json --profile full_time --country US`
  (exit 1 = a BLOCK). The question is: would you have been happy if it had
  clicked submit?
- **Failure:** `.venv/bin/python -m jobbot.orchestrator status` shows the
  failing phase and why; `out/runs/<id>/brief.md` has the details. A
  preflight failure names its fix.

`--mode clean` (the real thing: submits only applications that pass every
check, parks the rest) is the user's decision, after reading dry runs.
Claude does not start a clean run during setup.

## 12. Scheduling (optional, macOS)

One run per night: `.venv/bin/python -m jobbot.orchestrator run --mode clean`
(discover, rank, apply, verify, notify, brief). Use **exactly one** scheduler
for it. Roll out in stages (`docs/overnight-setup.md`): a night or two of
`--mode prepare`, read every dry run, then `clean`.

### Option A: a Claude Code scheduled task (what this project was built on)

A **local** scheduled task in the Claude desktop app whose prompt launches the
run detached and then supervises it. It must be local: a cloud task cannot
reach the browser at `127.0.0.1:9010`, the Keychain or `profile/` and `out/`
(`docs/orchestrator.md`). The launch snippet, from
`docs/playbooks/overnight-agent.md` ("Launching a run"), run from the repo
root; it ships in `prepare` here, so change it to `clean` once you trust the
dry runs:

```bash
mkdir -p out/logs
.venv/bin/python -c "
import subprocess, sys, datetime
log = open(f'out/logs/orchestrator-{datetime.datetime.now():%Y-%m-%d-%H%M}.log', 'a', buffering=1)
p = subprocess.Popen([sys.executable, '-m', 'jobbot.orchestrator', 'run', '--mode', 'prepare'],
    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
print('pid', p.pid)"
```

The task then polls `out/runs/<run_id>/manifest.json`. Gotchas:
- **The Claude app must be open** for the task to fire.
- Detach the run (as above). A run started inside a time-limited task is
  killed mid-crawl and leaves `out/.overnight.lock` behind, which blocks every
  later run until the user removes it (`rmdir out/.overnight.lock`, after
  reading the log). Agents never remove it.

### Option B: launchd (templates in `deploy/launchd/`)

The labels below are the template file names; use whatever `ls deploy/launchd` shows.

| Template | Runs |
|---|---|
| `com.example.nightjar.orchestrator.plist` | the full run at 03:30; ships in `--mode prepare` |
| `com.example.nightjar.nightly.plist` | discovery and ranking only (`deploy/nightly.sh`) at 06:00; submits nothing; for applying by hand from the queue |

Install **one** of them (from the repo root):

```bash
mkdir -p out/logs
LABEL=com.example.nightjar.orchestrator     # or ...nightly
sed "s#REPLACE_ME_REPO#$(pwd)#g" deploy/launchd/$LABEL.plist > ~/Library/LaunchAgents/$LABEL.plist
launchctl load ~/Library/LaunchAgents/$LABEL.plist
launchctl list | grep "$LABEL"                   # success: one line
```

- The orchestrator plist's `PATH` must include the folder `which claude`
  prints. Edit the installed copy, then `launchctl unload` and `load` it.
- Do not install the nightly plist next to a scheduled orchestrator: it
  rewrites the queue, the orchestrator already runs the same discovery, and a
  queue that changes during apply fails that run's invariants.
- Uninstall: `launchctl unload ~/Library/LaunchAgents/$LABEL.plist`.

### Either way

- **Keep the Mac awake for the whole run.** Neither scheduler can wake a
  sleeping Mac. Schedule a wake a few minutes before
  (`sudo pmset repeat wakeorpoweron MTWRFSU 03:25:00`). While it runs, the
  orchestrator holds off idle sleep itself (`caffeinate`), but that cannot
  stop a closed lid on battery. Hours of silent workers usually mean the Mac
  slept: `pmset -g log | grep -i sleep`.
- **The repo is not under `~/Desktop`, `~/Documents` or `~/Downloads`**
  (step 1).
- **neo is running with a window**, and signed in to the sites listed in
  `docs/overnight-setup.md`.

Every morning: `.venv/bin/python -m jobbot.orchestrator status`, then
`out/runs/<run_id>/brief.md`. Troubleshooting table: `docs/overnight-setup.md`,
"If it does not run".
