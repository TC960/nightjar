# How the orchestrator works

`jobbot/orchestrator/` runs a whole night as one local Python process on the
Claude Agent SDK (`claude-agent-sdk`): deterministic phases in Python, and
browser work in agent sessions whose permissions are enforced in code.
Setup and scheduling: `docs/overnight-setup.md`.

```
python -m jobbot.orchestrator run [--mode clean|prepare] [--portals ...] [--limit N] [--skip-discover]
  ├─ lock.py        one run at a time (out/.overnight.lock); a dead holder is reported, never auto-cleared
  ├─ runner.py      phases in order; invariants between them
  ├─ phases/        preflight → responses → discover → apply → verify → notify → brief
  ├─ agents.py      every agent session: allow-list + PreToolUse deny hooks, never bypassPermissions
  ├─ contracts.py   paths, portals, budgets, typed PhaseResult / Claim / Verification
  ├─ claims.py      the only thing a worker may write about an outcome
  ├─ invariants.py  checks agents never see
  └─ manifest.py    out/runs/<run_id>/manifest.json; the brief and `status` read it
```

## Why a local process and not a hosted agent

The pipeline depends on things that live on your machine: a logged-in
browser (BrowserOS neo at `127.0.0.1:9010`), the macOS Keychain for portal
passwords, and the local state (`profile/`, `data/`, `out/`). A hosted agent
platform reaches MCP servers by public URL only, so it would mean exposing a
logged-in browser to the internet and uploading your profile every night. The
Agent SDK is the Claude Code harness as a library (MCP, hooks, subagents) and
runs next to all of it. If the browser and state ever move to hosted,
authenticated services, a hosted agent becomes the simpler option and the
phase contracts carry over.

## Phases

| Phase | Kind | Result is `ok` only if | On failure |
|---|---|---|---|
| preflight | Python | every precondition holds (venv, `.env`, profile, resumes, BrowserOS usable, lock free) | the run aborts |
| responses | agent, Gmail read-only, no Bash/files/browser | replies parsed into `out/applications/responses.jsonl` | `degraded`; costs one night of the old behaviour |
| discover | Python (`deploy/nightly.sh`) | the queue was rewritten with ranked rows | `degraded` when the overwrite guard kept the previous ranked queue, and apply proceeds from it; `failed` only if the queue is missing or empty |
| apply | one agent per portal, in parallel | each worker returns claims | a worker that fails leaves its rows for the next run; the others continue |
| verify | one agent, read-only browser + Gmail read | every claim has evidence that passes code checks | an unverified claim becomes `uncertain`, never `sent` |
| notify | Python (Telegram Bot API) | each verified row delivered with its PDF | rows stay `notified: false` and are retried next run |
| brief | Python | manifest rendered to `out/runs/<run_id>/brief.md` | — |

The outcome of discover is read from the queue file and the log, never from
`nightly.sh`'s exit code: the overwrite guard exits non-zero precisely when it
protected a good queue, and reading that as "no queue" once cost a night.

## Parallel apply: one session per portal

- The queue is split by `portal` into slices (`out/runs/<id>/slices/`),
  already deduped against `sent.jsonl`, the attempts ledger, the company cap
  and the do-not-apply list, and sorted by freshness then score.
- Each worker is a fresh session with its own context, a submission
  **target** and an attempt **ceiling** (`contracts.PORTAL_BUDGETS`), and the
  portal playbook named in `contracts.PORTAL_PLAYBOOK`. Its prompt
  (`worker_prompt.py`) points it at `AGENT-RULES.md`, `overnight-agent.md` and
  that playbook rather than summarising them, so a rule never goes stale in
  two places.
- Each worker uses its own `agentName`, which gives it its own BrowserOS tab
  group.
- Workers never write `sent.jsonl`. They record **claims** (job, URL, outcome,
  and for a submission the page URL and page text captured right after the
  click) to `out/runs/<id>/claims/<portal>.jsonl`. False "submitted" reports
  are structurally impossible rather than forbidden by prompt.
- Hand-off portals (`contracts.HANDOFF_PORTALS`, Lever among them) are filled
  and verified but never submitted; the worker parks them with a `HANDOFF:`
  reason and leaves the tab for you.

## Hooks: rules enforced in code

`agents.run_agent` gives every session an explicit tool allow-list checked by
a PreToolUse hook (a hook, because allow rules in your own
`~/.claude/settings.json` would otherwise auto-approve calls), plus deny hooks
on tool input. Among them:

- any write to `sent.jsonl` or call to `notify.record_sent` from a worker;
- any write under `out/resumes/` (no agent creates or edits a resume);
- any write to the queue during apply, or a BrowserOS call under another
  worker's `agentName`;
- any Gmail tool that sends, drafts, deletes or labels;
- a submit click in prepare mode or on a hand-off portal;
- writes outside the paths a worker may touch (`needs-review/`,
  `docs/playbooks/`, `out/runs/`, `out/logs/`, `out/applications/pdfs/`).

Agent sessions run with `ANTHROPIC_API_KEY` removed from their environment, so
the `claude` CLI authenticates with your claude.ai login and the Gmail
connector stays available. The ranker, in-process, still uses the key.

## Verification

The verifier session proposes a verdict with evidence; **the code decides**.
A claim is promoted only when the evidence passes checks the model cannot
talk its way past: a Gmail message id for a confirmation email, or page text
that matches a success pattern on the portal's own host. Some portals send no
confirmation email, which is why workers must capture `body.innerText` at
click time. A verifier that fails outright records every claim `uncertain`,
which blocks a retry until you check the portal; it never records a
submission.

## Invariants between phases

Checked by `invariants.py` after discover, apply, verify and notify. Agents
never see them, so they cannot game them:

- Each base resume (one per application profile) exists, is a PDF, and is
  byte-for-byte what it was at run start. Each keyword-tailored build matches
  the run's tailoring manifest.
- `sent.jsonl` is append-only: no row lost, and every row added this run was
  verified this run.
- The queue is unchanged during apply.
- No Keychain password appears in any file the run wrote.
- No job is recorded submitted twice.

A violated invariant marks the run `failed`.

## Risks worth knowing

- **One browser, several workers.** Parallel workers share one BrowserOS
  profile. Separate tab groups keep them apart; watch for crossed fields when
  adding portals.
- **Shared ledgers.** Attempts-ledger appends from parallel workers are small
  `O_APPEND` writes and safe, but `notify.mark_notified` rewrites
  `sent.jsonl`, so notify runs only after every worker and the verifier have
  exited.
- **Long runs.** Discover can take hours. Launch detached
  (`docs/playbooks/overnight-agent.md`), and never inside a task with a time
  limit: a killed run leaves the lock behind.
- **Cost.** Parallel sessions use about the same tokens as one serial session,
  but spend them concurrently. Apply workers run on a smaller model than the
  verifier (`contracts.WORKER_MODEL`, `contracts.AGENT_MODEL`).
