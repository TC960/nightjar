# Nightjar

An overnight job-application pipeline: discover → rank → filter → apply →
verify → brief. See README.md for the overview.

## First run

- If `profile/` does not exist, or `.venv/bin/python -m jobbot.doctor` exits
  non-zero (use `python3 -m jobbot.doctor` while `.venv` does not exist yet),
  run `/setup` first (INSTALL.md), then `/onboard` (ONBOARDING.md).
- `jobbot.doctor` checks every requirement and prints a fix for each miss. It
  is this repo's checker, not Claude Code's built-in `/doctor`.
- The user pastes API keys into `.env` and does sign-ins (Claude Code, the
  Gmail connector, BrowserOS neo) themselves. Never ask for a key in the
  chat or print `.env`.

## First thing, every session

- If `profile/answers.yml` does not exist, the user has not onboarded. Offer
  to run `/onboard` (ONBOARDING.md) before anything else.
- Read `docs/playbooks/AGENT-RULES.md` before doing anything that touches a
  real application. Never fabricate a file, an answer or a submission.

## Rules for working in this repo

- **No personal facts in code.** Everything about the applicant is read
  through `jobbot/profile.py` from `profile/` (gitignored). Never hard-code a
  name, date, school, employer, visa status or address in `jobbot/`, `tests/`
  or `docs/`.
- Tests run only on the fictional `profile.example/` (`jobbot.profile` forces
  it under a test runner). Use its values, or read them through
  `jobbot.profile`, in fixtures.
- Before committing, run `python -m jobbot.pii_scan` (add `--extra <file>`
  with private terms kept outside the repo).
- Use the venv: `.venv/bin/python`. System python may lack `anthropic`, and
  ranking then fails soft into an unranked queue.

## Commands

```bash
.venv/bin/python -m jobbot.doctor                   # every requirement on this machine; exit 1 = a FAIL
.venv/bin/python -m jobbot.orchestrator.smoke       # can agent sessions reach BrowserOS and Gmail?
.venv/bin/python -m jobbot.profile check            # is profile/ complete and consistent?
.venv/bin/python -m jobbot.run_personal             # discover + rank into data/personal_applications.jsonl
.venv/bin/python -m jobbot.orchestrator run --mode prepare --skip-discover --limit 1   # fill one form, never submit
.venv/bin/python -m jobbot.orchestrator run --mode clean   # the full night: submits only clean applications
.venv/bin/python -m jobbot.orchestrator status      # last run's manifest
.venv/bin/python -m jobbot.form_lint <answers.json> --profile full_time --country US   # exit 1 = BLOCK
.venv/bin/python -m jobbot.tracker                  # rebuild out/applications/applications.xlsx
PROFILE_DIR=profile.example .venv/bin/python -m unittest discover -s tests -q   # full suite (~1000 tests)
.venv/bin/python -m jobbot.pii_scan                 # leak check before any push
```

## State on disk (all gitignored)

| Path | What |
|---|---|
| `profile/` | The applicant's facts: answers.yml, search.yml, candidate_profile.md, free_text_answers.md, resumes/ |
| `out/applications/sent.jsonl` | Source of truth: every verified submission. Only the verifier writes it. |
| `out/applications/applications.xlsx` | Human view of the same rows |
| `out/runs/<run_id>/` | Each run: manifest, slices, claims, verified, brief |
| `data/personal_applications.jsonl` | The current ranked queue |
| `data/llm_result_cache.jsonl` | Ranker answers by request fingerprint; delete to force a re-score |

## Playbooks

Read the portal's playbook in `docs/playbooks/` before filling its form, and
append an `### Obstacle` block when you hit something new.
