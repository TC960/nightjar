# Running it every night: setup

One command runs the whole night: discover jobs, rank them, apply through a
real browser, verify every claimed submission, and leave a morning brief.

```bash
.venv/bin/python -m jobbot.orchestrator run --mode clean
```

This page covers what that needs on your machine (a Mac: the browser, the
Keychain and the schedule are macOS-specific), how to schedule it, and how to
roll it out without an unwatched first submission. How the orchestrator works
inside: `docs/orchestrator.md`.

---

## What runs

| Phase | What |
|---|---|
| preflight | venv and imports, `.env`, `profile/` present and valid, resumes on disk, BrowserOS neo reachable with a usable window, no other run holding the lock. Any miss aborts the run |
| responses | reads employer replies from Gmail (read-only) so a company that rejected you drops out of tonight's slices |
| discover | `deploy/nightly.sh`: crawl the boards, classify, sponsorship screen, rank with Claude, tailor resumes, refresh the tracker. Submits nothing |
| apply | one worker session per portal (Greenhouse, Ashby, Lever, Workday, ...), in parallel, each in its own BrowserOS tab group |
| verify | a separate session checks every claimed submission against page text or a confirmation email; only verified claims reach `out/applications/sent.jsonl` |
| notify | optional Telegram message per verified submission, with the saved PDF of the form |
| brief | `out/runs/<run_id>/brief.md`, rendered from the run's manifest, not from any agent's own summary |

Every run writes `out/runs/<run_id>/` (manifest, slices, claims, verified,
brief). `python -m jobbot.orchestrator status` prints the last manifest.

## Prerequisites

1. **The repo is not under `~/Desktop`, `~/Documents` or `~/Downloads`.**
   Those are privacy-protected on macOS, and launchd jobs get "Operation not
   permitted" there. Keep it somewhere like `~/nightjar`.
2. **The venv**, always: `.venv/bin/python`, never system `python3`. Without
   `anthropic` installed, ranking fails soft and emits an unranked queue
   (a guard now refuses to overwrite a good queue with one).
3. **`.env` inside the repo** with `ANTHROPIC_API_KEY` (ranking uses the
   Message Batches API). Copy `.env.example`.
4. **Your profile** in `profile/`, passing `python -m jobbot.profile check`
   (`ONBOARDING.md`).
5. **Claude Code, signed in.** The agent sessions run on the Claude Agent SDK,
   which drives the `claude` CLI. They run without `ANTHROPIC_API_KEY` in
   their environment so the claude.ai connectors (Gmail) stay available.
   Connect the **Gmail** connector to the inbox your applications use
   (`identity.email`): workers read emailed verification codes from it, and
   the verifier and responses phase read confirmations and replies. Every
   Gmail tool they get is read-only.
6. **BrowserOS neo** (below).
7. **LaTeX** (`latexmk`), only if you use resume keyword tailoring
   (`docs/ats-keywords.md`).

Then check that agent sessions can reach their tools:

```bash
.venv/bin/python -m jobbot.orchestrator.smoke
```

It runs two tiny read-only sessions and prints PASS/FAIL for BrowserOS and
Gmail (and checks Telegram if configured).

## BrowserOS neo

The apply workers drive a real, logged-in browser through the BrowserOS neo
MCP server at `http://127.0.0.1:9010/mcp`. Preflight checks it answers and has
a window it can drive.

### Must be true every night

1. **neo is running.** Add it to System Settings → General → Login Items and
   do not quit it. If it is closed, every apply job parks on a dead browser.
2. **It has its normal profile and a window**, not a guest or private window:
   cookies in a private window die and take every session with them. If
   preflight says there is no browser window or no profile, quit and relaunch
   neo.
3. **The Mac stays awake for the whole run** (below). Display sleep is fine;
   system sleep is not.

### Sign in to

| Site | Why |
|---|---|
| Your email provider (in the browser too) | some portals send you to a verification link |
| Greenhouse / Ashby / Lever | usually no account needed; nothing to do |
| Workday tenants and other signup portals | the agent creates these accounts itself, one per employer, password in your Keychain as `jobbot.<tenant>.<portal>` (`docs/playbooks/accounts.md`). `python -m jobbot.accounts list` shows what exists |
| Work at a Startup (YC), TikTok, other sites whose signup has a CAPTCHA | create the account by hand once and stay signed in; see each playbook |

### Settings that prevent a dead night

- **Block notifications and popups.** A JavaScript `alert()` or `confirm()`
  blocks every later MCP command, silently. It is the most expensive failure
  available.
- **Turn off "Continue where you left off"** if it shows a session-restore
  prompt at launch.
- Do not leave half-filled applications open in the agents' tab groups.
- If preflight gets HTTP 426 or a strange reply from port 9010, another app
  may own the port (Logitech G HUB is a known one). Quit it or move neo.

## Keeping the Mac awake

launchd cannot wake a sleeping Mac: a `StartCalendarInterval` job just fires
late on the next wake. Schedule a wake a few minutes before the run, and keep
the machine from sleeping until it ends (a run with a full queue takes hours):

```bash
sudo pmset repeat wakeorpoweron MTWRFSU 03:25:00    # wake daily at 03:25
```

then keep it awake with a tool such as Amphetamine, or run on power with
sleep disabled. If a morning shows hours of silent workers, check
`pmset -g log | grep -i sleep` before blaming the code: a battery sleep stalls
every browser session.

## Scheduling

Use **exactly one** scheduler. The run lock (`out/.overnight.lock`) stops two
runs overlapping, but two schedulers firing at once still waste a night.

### Option A: launchd (templates in `deploy/launchd/`)

| Template | Runs |
|---|---|
| `com.example.nightjar.orchestrator.plist` | the full orchestrator run (ships with `--mode prepare`; switch to `clean` once you trust it) |
| `com.example.nightjar.nightly.plist` | discovery and ranking only (`deploy/nightly.sh`); submits nothing. Use it if you apply by hand from the queue |

Install one:

```bash
REPO="$(pwd)"                       # run from the repo root
LABEL=com.example.nightjar.orchestrator
mkdir -p out/logs                   # launchd does not create the log folder
sed "s#REPLACE_ME_REPO#$REPO#g" deploy/launchd/$LABEL.plist > ~/Library/LaunchAgents/$LABEL.plist
launchctl load ~/Library/LaunchAgents/$LABEL.plist
launchctl list | grep nightjar          # check it is loaded
launchctl start $LABEL                       # run it now, once
```

Edit the installed copy in `~/Library/LaunchAgents/` to change the time or
the mode, then `launchctl unload` and `load` it again. Logs go to
`out/logs/`.

### Option B: a Claude Code scheduled task, or any other scheduler

Anything that runs a shell command on a schedule works, as long as the run is
**detached** from the scheduler's own process: a full night outlives most
task time limits (Claude Code's background Bash tasks stop at two hours). The
launch snippet is in `docs/playbooks/overnight-agent.md`, "Launching a run".

## Roll it out in stages

The apply phase runs unattended and cannot ask you anything. Earn the
autonomy:

1. **Discovery only.** `bash deploy/nightly.sh`, then look at the top of
   `data/personal_applications.jsonl`. If the ranking looks wrong, sharpen
   `profile/candidate_profile.md` before anything else.
2. **One prepared form.**
   `.venv/bin/python -m jobbot.orchestrator run --mode prepare --skip-discover --limit 1`
   fills one real application and stops before the submit click. Open
   `out/applications/pdfs/DRYRUN-*-answers.json` and check every answer. The
   question is: *would I have been happy if it had clicked?*
3. **A prepared night.** Schedule `--mode prepare` for a night or two and read
   every dry run.
4. **Clean.** Switch to `--mode clean`. Consider lowering the per-portal
   budgets (`PORTAL_BUDGETS` in `jobbot/orchestrator/contracts.py`) for the
   first live night.

## Your morning

```bash
.venv/bin/python -m jobbot.orchestrator status   # last run's phases and counts
cat out/runs/<run_id>/brief.md                   # what was submitted, parked, and why
open out/applications/applications.xlsx          # the tracker
```

Parked jobs are the system working: each says what it needs from you. Their
tabs are left open in neo so you can take over. Jobs recorded `uncertain`
(a click nobody could confirm) stay blocked until you check the portal
yourself.

## What it will not do

- **Send a message in your name.** No LinkedIn messages, no emails to
  recruiters.
- **Solve a CAPTCHA or an SMS check.** It parks.
- **Answer what your profile does not.** A missing fact, an essay with no
  approved answer in `free_text_answers.md`, a salary, a consent you have not
  recorded: all park.
- **Submit on Lever.** An invisible hCaptcha means it fills the form and
  leaves the tab for you (`docs/playbooks/lever.md`).

## If it does not run

| Symptom | Cause |
|---|---|
| Nothing in `out/logs/` at all | The Mac was asleep, or the plist is not loaded (`launchctl list \| grep nightjar`) |
| Preflight: lock held / stale | A previous run died hard. Read its log, then `rmdir out/.overnight.lock`. Agents never clear it |
| Preflight: cannot import `anthropic` | Wrong interpreter. Use `.venv/bin/python` |
| Preflight: BrowserOS not reachable / no window | neo is closed, has no window or profile, or something else owns port 9010 |
| "Operation not permitted" in the launchd log | The repo is under a protected folder (`~/Desktop` etc.) |
| Everything parked on login walls | neo was signed out of a site, or is in a private window |
| `claude: command not found` | The `PATH` in the plist does not include where the Claude Code CLI lives |
| Workers silent for hours | The Mac slept (`pmset -g log`) |
