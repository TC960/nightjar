---
description: Install and check everything this repo needs (venv, .env, browser, connectors, tests), then hand over to /onboard
---
Set this machine up to run the pipeline by following INSTALL.md. Read it in full first, then work through its steps in order.

**The checker.** Run `python3 -m jobbot.doctor` before you start (the venv may not exist yet), then `.venv/bin/python -m jobbot.doctor` after every step. Read every FAIL and WARN line and its `fix:` hint. A step is done when its own success check in INSTALL.md holds and the doctor shows the lines that step owns as PASS (INFO is fine for optional pieces). Show the user the doctor's summary line after each step.

**Do it yourself** when the fix stays inside this repo: create `.venv`, `pip install -r requirements.txt`, `test -f .env || cp .env.example .env`, run the tests, run `jobbot.orchestrator.smoke`.

**Say what you will run and ask once** before changing anything outside the repo: `brew install poppler`, `claude mcp add --scope user ...`, moving the repo out of `~/Desktop`, `~/Documents` or `~/Downloads`, installing a newer Python.

**Stop and hand to the user** what only they can do, with the exact steps from INSTALL.md, then wait for them to say it is done and rerun the doctor:
- pasting the Anthropic API key into `.env` (never ask for it in the chat, never print `.env` or any key);
- installing, opening and signing in to BrowserOS neo;
- signing Claude Code in with a claude.ai account;
- connecting the Gmail connector to that account;
- creating a Telegram bot (optional).
If they want to skip the browser or Gmail for now, note it and carry on: discovery, ranking and onboarding work without them.

**Never:** edit `~/.claude.json` by hand, delete `out/.overnight.lock`, start a `--mode clean` run, commit or push, or edit files in `profile/` (that is /onboard's job).

**Order.** Steps 1 to 8 (through the test suite) come first. If `profile/` does not exist yet, finish by telling the user to type `/onboard` (step 9). If it already exists, continue with the remaining steps the user wants: the doctor, discovery and one `--mode prepare` dry run (step 11), then scheduling (step 12) only if they ask.

**Finish** with: the final doctor output, a short list of what is still the user's to do (each with its INSTALL.md step), and the next command.
