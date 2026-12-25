# Nightjar

An overnight job-application pipeline for new grads and interns, built on
Claude. While you sleep it finds fresh postings, ranks them against your
profile, drops the ones you are not eligible for, fills the applications in a
real browser, and only counts a submission it can prove.

```
discover ─► rank ─► filter ─► apply ─► verify ─► brief
 ATS APIs    Claude   visa,     browser   page text   what went in,
 Workday     Haiku    caps,     agents    + inbox     what parked
 Simplify             freshness (one per  confirmations and why
                                portal)
```

**Set up:** open the repo in Claude Code and type `/setup`, then `/onboard`
(see [Quick start](#quick-start)).

## Requirements

**Required**

| What | Why |
|---|---|
| **macOS** for the full pipeline | Portal accounts keep their passwords in the macOS Keychain (`security`); the schedule templates are launchd; preflight restarts the browser with `open -a` / `osascript`; runs hold off sleep with `caffeinate`. On Linux, discovery and ranking run (CI tests on Ubuntu); applying is untested there and loses those pieces. |
| **Python 3.10+** (CI tests 3.12) in a `.venv` inside the repo | `claude-agent-sdk` and `anthropic` require 3.10. `deploy/nightly.sh` and the launchd templates run `.venv/bin/python`. |
| **An Anthropic API key** in `.env` | Ranking, the second look at dropped jobs and resume tailoring call `claude-haiku-5-5` through the Message Batches API. |
| **[Claude Code](https://claude.com/claude-code)**, signed in with a claude.ai account | Apply workers (`claude-sonnet-5-5`) and the verifier and inbox scan (`claude-opus-5-5`) run on the Claude Agent SDK under that login. The API key is removed from their environment so the claude.ai connectors stay available. |
| **BrowserOS neo**, running, registered in Claude Code as the user-scope MCP server `browseros-neo` (`http://127.0.0.1:9010/mcp`) | The real, signed-in browser the apply workers drive. Not needed for discovery and ranking. |
| **The Gmail connector** on that claude.ai account | Read-only: emailed verification codes, confirmation emails (the verifier's evidence), employer replies. |
| **Your resume as a PDF** | Agents upload exactly the file your profile names, and never create or edit one. |

**Optional**

| What | For |
|---|---|
| poppler (`pdftotext`; `brew install poppler`) | Recommended. Reading your resume during onboarding, Workday experience entries, checking tailored resumes. |
| LaTeX (`latexmk`) and a LaTeX resume | Resume Skills-section keyword tailoring, off by default ([docs/ats-keywords.md](docs/ats-keywords.md)). |
| A Telegram bot (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) | A phone message per verified submission and the run brief. |
| `APIFY_TOKEN` (paid) | Extra LinkedIn / Workday sources via Apify. |
| `FUNDING_RADAR_DIR` | Just-funded companies from a separate SEC Form D export tool. |
| A scheduler | A local Claude Code scheduled task or launchd ([INSTALL.md](INSTALL.md#12-scheduling-optional-macos)). |

**Costs**, from the code's own notes:

- **Ranking** (API key): Haiku 5.5 on the Batch API (half the price of direct
  calls), the candidate brief prompt-cached across a run, and a result memo so
  a posting already scored is not sent again. `jobbot/ranker.py` puts it at
  about $0.25 per 2,000 jobs; the setup docs say on the order of a dollar for
  a night of a few thousand. The nightly script sends at most 3,000 jobs to
  ranking (`PERSONAL_MAX_APPLICATIONS_PER_RUN` in `deploy/nightly.sh`).
- **Applying** (your Claude Code login, not the API key): not estimable from
  the code. Each agent session's cost, as the SDK reports it, is written to
  `out/logs/agents/`. Per-portal attempt ceilings
  (`PORTAL_BUDGETS` in `jobbot/orchestrator/contracts.py`) bound a night.
- **Time:** a full discovery crawl takes from under an hour to several.

`python -m jobbot.doctor` checks all of this and prints a fix for anything
missing.

## Quick start

1. **Clone it** somewhere outside `~/Desktop`, `~/Documents` and `~/Downloads`
   (macOS blocks scheduled jobs there):
   `git clone https://github.com/TC960/nightjar.git ~/src/nightjar && cd ~/src/nightjar`
2. **Have ready:** an Anthropic API key, Claude Code signed in, BrowserOS neo
   installed, and your resume PDF.
3. **Open it in Claude Code:** `claude`
4. **Type `/setup`.** Claude follows [INSTALL.md](INSTALL.md): venv, packages,
   `.env`, browser registration, connectors, tests, running
   `python -m jobbot.doctor` after each stage. It stops and tells you what only
   you can do (paste the key, sign in, connect Gmail).
5. **Type `/onboard`.** Claude walks you through a questionnaire (mostly multiple choice), writes `profile/`, and fills one
   real application without submitting it ([ONBOARDING.md](ONBOARDING.md)).

By hand instead: [INSTALL.md](INSTALL.md), then `cp -R profile.example profile`,
edit every file, and

```bash
.venv/bin/python -m jobbot.doctor                        # every requirement, with fixes
.venv/bin/python -m jobbot.profile check                 # is the profile complete?
.venv/bin/python -m jobbot.run_personal                  # discover + rank -> data/personal_applications.jsonl
.venv/bin/python -m jobbot.orchestrator run --mode prepare --skip-discover --limit 1 --portals greenhouse   # fill one, never submit
.venv/bin/python -m jobbot.orchestrator run --mode clean  # the real thing
```

## What it does

- **Discovery.** Public job-board APIs (Greenhouse, Lever, Ashby), direct
  Workday crawls, and community new-grad/intern lists, all deduplicated.
  Thousands of postings a night, filtered to new-grad and internship roles in
  the areas you pick (software, AI/ML, data, quant).
- **Countries.** US and UK, with **separate work-authorization answers per
  country**. A U.S. citizen who would need a visa in the UK gets
  "requires sponsorship: No" on US forms and "Yes" on UK forms, and someone
  who needs a US visa has US postings that refuse sponsorship dropped before
  ranking.
  See [docs/countries.md](docs/countries.md).
- **Ranking.** Claude scores every job 0-100 against your own brief
  (`profile/candidate_profile.md`), then a second pass reviews the drops. A
  job already scored is never paid for twice. Fresh postings go first, at most
  N applications per company per month.
- **Applying.** One Claude agent per portal (Greenhouse, Ashby, Lever, Workday
  and more) fills forms in a real browser, using only your `answers.yml` and
  your approved free-text answers. Anything it cannot answer from those
  **parks** for you, with the tab left open where it stopped.
- **Checks before submit.** Every filled form is dumped and linted
  (`jobbot/form_lint.py`): wrong graduation date, wrong sponsorship answer for
  that country, a past job called current, a misspelled name. Any BLOCK
  stops the submit.
- **Verification.** Workers cannot write the ledger. They file claims; a
  separate verifier promotes a claim only with independent evidence (the
  confirmation page's text, or a confirmation email).
- **Tracker.** Every verified application lands in
  `out/applications/applications.xlsx`; each run writes a brief.

## Safety rails

These exist because early versions got them wrong. They are enforced in code,
not left to the model's judgment:

- No fabrication: agents never create or edit a resume, invent an answer, or
  report a submission they did not see. See
  [docs/playbooks/AGENT-RULES.md](docs/playbooks/AGENT-RULES.md).
- Salary, offer deadlines and anything on your `never_auto_answer` list are
  never typed by an agent.
- CAPTCHAs and SMS checks park. Nothing is bypassed.
- Portal passwords are generated and stored in the macOS Keychain, never in
  files.
- `--mode prepare` fills applications without submitting. Start there.

You are responsible for every application sent in your name. Read the
playbooks, watch the first runs, and check the answers the dry run produces.

## Your data stays yours

Everything personal lives in `profile/` (gitignored): `answers.yml`,
`search.yml`, `candidate_profile.md`, `free_text_answers.md`, `resumes/`.
`profile.example/` is a fictional new grad with the same layout: a U.S. citizen applying in the US. The test suite only ever runs against it, or against the small fixture profiles in `tests/fixtures/profiles/` (an F-1 student, a candidate applying in two countries, two graduation dates).

Before you push anything from a fork:

```bash
.venv/bin/python -m jobbot.pii_scan --extra ~/my-private-terms.txt
```

It builds a term list from your real `profile/answers.yml` (plus any extra
terms you keep outside the repo: employers, schools, people) and fails if any
of them appears in a file git would commit.

## Layout

| Path | What |
|---|---|
| `jobbot/profile.py` | The only place code learns who it is applying for |
| `jobbot/run_personal.py` | Discovery, eligibility, ranking, queue |
| `jobbot/orchestrator/` | The overnight run: preflight, apply workers, verify, notify, brief |
| `jobbot/doctor.py` | Checks every requirement on this machine (`python -m jobbot.doctor`) |
| `jobbot/form_lint.py` | Pre-submit answer checks, generated from your profile |
| `jobbot/ats_keywords.py` | Optional: resume Skills tailoring under strict format gates |
| `docs/playbooks/` | Per-portal know-how the agents read before each form |
| `profile.example/` | A fictional profile to copy |

## Contributing

Portal playbooks are the most valuable thing to improve: when a form does
something new, add an `### Obstacle` to its playbook. Run the tests
(`PROFILE_DIR=profile.example .venv/bin/python -m unittest discover -s tests -q`) and `jobbot.pii_scan` before
opening a pull request.

## License

MIT. See [LICENSE](LICENSE).
