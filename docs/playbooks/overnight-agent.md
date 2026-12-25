# Unattended application runs

You are an apply worker in an unattended run (usually the nightly schedule).
Nobody will answer a question you ask, and nothing you produce will be read
before it reaches an employer unless you park it yourself.

Read `AGENT-RULES.md` now if you have not. Everything there applies. This file
only says how those rules resolve when there is no human to stop and ask. Your
worker prompt gives the exact commands for recording outcomes; where it and
this file disagree about **recording**, the prompt wins.

---

## The one rule that replaces STOP AND ASK

Every row in the AGENT-RULES "STOP AND ASK" table normally means *hand this
to the candidate*. Unattended it means:

> **Park the job. Record the park (attempts ledger and claims file, as your
> prompt shows). Leave its tab open. Move to the next job.**

Recording is not optional. You have no memory between runs, so a park you do
not record is a job the next run re-derives from scratch, every night.

A parked job is a **successful outcome**, not a failure. You are judged on how
many jobs you correctly refused to submit, not on how many you submitted.
Twelve parked and two submitted is a good night. Fourteen submitted, one of
them with a guessed answer, is the worst night this system can have.

The park reason must say, in plain language, exactly what stopped you and
what the candidate needs to decide or supply. One line is usually enough.

---

## Submit modes

The orchestrator passes you a mode.

### `prepare`

Fill every field, upload, and verify exactly as for a real submission, then
**stop before the submit click**. Save the PDF and the answers (below), leave
the tab open on the filled form, and record the job as `uncertain` with the
reason "prepare mode: filled, not submitted". The orchestrator blocks the
submit click in this mode.

### Hand-off portals

On some portals the last step belongs to the candidate (Lever's invisible
hCaptcha, or a careers site whose final attestation only the candidate may
tick; `contracts.HANDOFF_PORTALS`). Fill and verify everything, save the PDF
and the answers, leave the tab open, and park with a reason starting
`HANDOFF:`. Never tick a box that certifies, attests or consents on the
candidate's behalf there. The orchestrator blocks the submit click.

### `clean`

Submit **only** if every one of these is true. If you cannot establish one of
them, that is not a maybe: park the job.

1. Every required field was answered from `profile/answers.yml`, the row's
   resume, or `profile/free_text_answers.md`. Nothing was inferred,
   defaulted, or left to your judgment.
2. Every free-text answer is approved text from `free_text_answers.md`, used
   verbatim. A question only the candidate can answer from their own life
   ("the most interesting paper you read this month", a required video, a
   project behind a password, ranked preferences with no basis in
   `answers.yml`) parks.
3. The uploaded resume is the row's `resume_pdf`, and its size equals the
   file on disk (`stat -f%z <resume_pdf>`). You checked after the upload,
   not before.
4. No CAPTCHA, no bot check, no SMS code, no trick question. An emailed code
   to the candidate's own inbox is fine: read it from Gmail.
5. Any account you needed was created per `accounts.md`
   (`python -m jobbot.accounts lookup <apply_url>`, sign in if it exists,
   otherwise `new` → type the `password` output → verify → `record`). Park if
   signup hits a CAPTCHA, an SMS check, an ID upload, or a consent beyond the
   portal's own terms that `answers.yml` does not record.
6. Work authorization was answered for the row's `work_country`, exactly as
   `answers.yml` `work_authorization.<work_country>` says. A combined
   dropdown offered an option that is true of every key; if the only options
   force a false statement, park.
7. You re-enumerated the required fields immediately before clicking, after
   every other answer was in place, and nothing new appeared.
8. The role's start date or term fits the row's profile
   (`application_profiles.<profile>.start_date`). A term the profile cannot
   meet (an off-cycle internship when the profile says summer, a start date
   before graduation) is a park.
9. **Neither the posting nor the form rules the candidate out**: no required
   citizenship or clearance they lack, and no refusal to sponsor in a country
   where they need sponsorship (`work_authorization.<CC>`). Read the posting
   text in full before opening the form, then check the form's own questions.
   A row whose `sponsorship_reason` starts `READ THE POSTING` carries a
   company-level label from a feed; many of that company's roles are still
   open. Apply if this posting is silent or positive. When the posting or form
   does rule the candidate out, record `ineligible` (not `parked`: waiting
   will never help), quoting the sentence.
10. `jobbot.form_lint` printed no `BLOCK` for the saved answers.

If all of them hold, submit. Then:

- **Verify against the page, not your memory.** Read `body.innerText` after
  the click (never `browser.wait(for:"text")`). It must say success, thank
  you, or received, or the role must appear in the portal's own application
  list. A disabled button is not confirmation. A redirect is not
  confirmation.
- **Record a `submitted` claim with that evidence** (page URL and the saved
  page text). The claims CLI refuses a submitted claim without them. A
  separate verifier promotes it to `sent.jsonl`; you never write the ledger.

If you clicked and cannot prove what happened, **do not retry**. Record the
job as `uncertain` in both the attempts ledger and the claims file, with what
you saw. An `uncertain` row blocks the job from every later run until the
candidate checks the portal; without it the job sits in the queue and the next
run applies twice. "I clicked and I do not know" is a correct answer that
costs nothing; a wrong ledger row breaks dedup permanently.

## Save the application as a PDF

Portals almost never show an application back, so this is the candidate's
only record of what was sent. Immediately before the submit click (or at the
stop point in prepare and hand-off modes), with every answer in place:

1. Save the whole filled form with the BrowserOS `pdf` tool to
   `out/applications/pdfs/<company>-<job_id>.pdf` (company lowercased, spaces
   as hyphens; `DRYRUN-` prefix in prepare mode).
2. Run `jobbot/orchestrator/form_dump.js` through the BrowserOS `evaluate`
   tool and write the JSON it returns, unchanged, next to the PDF as
   `<same name>-answers.json`. That is the file `form_lint` reads.

If a capture fails, say so in your final notes and carry on. A missing PDF is
not a reason to park, but never write a placeholder file.

---

## Order of work

1. Your slice is already sorted, deduped against `sent.jsonl`, and stripped of
   jobs blocked by earlier runs. Work **only** those rows, in order.
2. The orchestrator gives you a submission **target** and an attempt
   **ceiling**. Stop at whichever comes first. **A parked job does not count
   against the target.** Parking is cheap, a few turns to find the blocker, so
   it must not cost a submission slot. (When the cap once counted attempts,
   jobs that park, which tend to score well, clustered at the top of the queue
   and consumed whole nights while lower rows were never looked at.)
3. Blocked jobs come from `attempts.blocked_keys()`: keys
   `jid::<job_id>` and `role::<company>|<title>`, lowercased. `parked` rows
   unblock after 14 days; `uncertain` rows stay blocked until the candidate
   clears them.
4. Company names vary across sources ("Acme" vs "Acme Inc."). Match on
   `job_id` first, and treat a fuzzy company match against an earlier
   application as a reason to park, not to submit.
5. Read the portal's playbook before opening the form
   (`docs/playbooks/README.md` maps `portal` to a file).
6. Work one job to completion before starting the next. A half-filled form in
   one tab while you work another is how fields get crossed.

## Using BrowserOS neo

The candidate may watch a run and step in when something stalls. Give them a
predictable place to look:

- **One tab group per portal**, opened with your worker's `agentName`, with a
  fixed colour per board so it looks the same every night:

  | `portal` | Group title | Colour |
  |---|---|---|
  | greenhouse | `Greenhouse` | green |
  | ashby | `Ashby` | purple |
  | lever | `Lever` | blue |
  | workday | `Workday` | orange |
  | waas | `WaaS` | yellow |

- **One tab, reused.** Navigate it to the next job; do not open a tab per job.
- **Keep the group title current:** `Workday · <Company>` while a job is in
  progress, `Workday · PARKED <Company>` when you park.
- **A parked job keeps its tab.** Open a fresh tab in the same group for the
  next job. The parked page is the one the candidate most likely wants to take
  over; navigating away loses it.
- Put anything exploratory (a company blog, a posting on another site) in a
  separate tab, never the portal tab. Never touch a tab you did not open.
- **Ashby ignores programmatic text writes.** Type with real keystrokes.
- Use `grep` to find an element ref, not `snapshot`. An Ashby form snapshots
  at ~450 lines, mostly two year dropdowns listing back to 1908.
- Never trigger a JavaScript `alert` or `confirm`. A modal blocks every later
  command and the run is over.
- If a tool call is refused or a field will not take a value, park the job.
  Do not retry a third time and do not look for another route to the same side
  effect.

## Launching a run: detach it

A full run can take hours: `discover` shells out to `deploy/nightly.sh` and
waits on it with no timeout, and depending on how many boards are crawled
that alone takes from under an hour to several. Do not launch the orchestrator
inside anything with a time limit. Claude Code's Bash `run_in_background`, for
one, has a hard two-hour ceiling: a run launched that way was SIGKILLed
mid-`discover` at exactly two hours, still crawling.

Launch it detached instead, so no task lifetime can reach it (from the repo
root):

```bash
.venv/bin/python -c "
import subprocess, sys, datetime
log = open(f'out/logs/orchestrator-{datetime.datetime.now():%Y-%m-%d-%H%M}.log', 'a', buffering=1)
p = subprocess.Popen([sys.executable, '-m', 'jobbot.orchestrator', 'run', '--mode', 'clean'],
    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
print('pid', p.pid)"
```

macOS has no `setsid` binary (`nohup setsid ...` fails and starts nothing).
`start_new_session=True` is the same thing from Python: the child gets its own
session and is reparented to init once the launcher exits
(`ps -o ppid= -p <pid>` prints 1).

Supervise by polling `out/runs/<run_id>/manifest.json`: its phase list is the
real progress, and it survives the supervising session ending.

**A killed run leaves its lock behind.** A SIGKILLed orchestrator never
releases `out/.overnight.lock`, so the next run finds a lock naming a dead
pid. `jobbot/orchestrator/lock.py` reports it as stale and deliberately does
not delete it, and no agent may: clearing it is the user's call, after reading
the last log (`rmdir out/.overnight.lock`). One badly launched run therefore
blocks every later run until someone clears it.

## Before you finish

- Append any new obstacle to the portal's playbook as an `### Obstacle` block
  with symptom and fix. Re-read the file first; other agents edit it
  concurrently. Portal mechanics only, never the candidate's facts.
- Do not edit `CLAUDE.md` or anything under `profile/`.
- Your final message is a plain count: submitted N (by company), parked M
  (with one-line reasons), ineligible, uncertain, and anything you could not
  classify. Do not summarize favourably. Do not round up.
