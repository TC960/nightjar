# Application playbooks

One file per application portal. An agent about to fill a form **reads the
playbook for that portal first**, and **appends to it whenever it gets
stuck**.

The point is that a lesson costs tokens exactly once. Every obstacle in these
files was paid for in a real session: a wrong dropdown, a clobbered field, a
form reset, a false "submitted". None of it should be rediscovered.

Read `AGENT-RULES.md` before any of them. It is the do/don't sheet that binds
every portal, and `overnight-agent.md` says how it resolves in an unattended
run.

## Files

| File | Covers |
|---|---|
| `AGENT-RULES.md` | The rules for any applying agent: sources of truth, never fabricate, work authorization per country, accounts, `form_lint`. Read first |
| `overnight-agent.md` | Unattended runs: `prepare` / `clean` / hand-off modes, the clean-submit checklist, recording, tab layout, launching a run |
| `greenhouse.md` | Greenhouse boards (`job-boards.greenhouse.io`, `boards.greenhouse.io`, embedded `gh_jid=` links) |
| `ashby.md` | Ashby (`jobs.ashbyhq.com`) |
| `lever.md` | Lever (`jobs.lever.co`). An invisible hCaptcha means the worker fills and the candidate submits |
| `accounts.md` | Creating applicant accounts (Keychain passwords via `jobbot.accounts`), and Workday (`*.myworkdayjobs.com`, `*.myworkdaysite.com`) |
| `workatastartup.md` | Y Combinator's Work at a Startup (`workatastartup.com`, portal `waas`) |
| `amazon.md` | Amazon (`amazon.jobs`, and the A to Z form at `atoz.amazon.work`). Full-time rows only; 10 active applications at a time |
| `google.md` | Google careers (`google.com/about/careers/applications`). A hand-off: the candidate ticks the attestations, makes the 3-per-30-days pick and clicks Apply |
| `meta.md` | Meta careers (`metacareers.com`) |
| `microsoft.md` | Microsoft careers on Eightfold (`apply.careers.microsoft.com`) |
| `tiktok.md` | TikTok (`lifeattiktok.com`) and ByteDance (`jobs.bytedance.com`) |
| `linkedin-jobs.md` | Searching the LinkedIn Jobs tab and unwrapping its Apply links to the real ATS |
| `_template.md` | Starting point for a new portal |

## Protocol for an applying agent

1. Identify the portal. Queue rows carry it as `portal`; otherwise read the
   apply URL host:
   - `*.greenhouse.io`, `job-boards.greenhouse.io`, or a `gh_jid=` parameter → `greenhouse.md`
   - `jobs.ashbyhq.com` → `ashby.md`
   - `jobs.lever.co` → `lever.md`
   - `*.myworkdayjobs.com`, `*.myworkdaysite.com` → `accounts.md` (Workday
     needs a per-employer account; the agent creates it)
   - `workatastartup.com` → `workatastartup.md`
   - a big-name careers site → the file named in `jobbot/big_names.json`
     (`playbook`)
   - anything else → copy `_template.md` to `<portal>.md` and start one
2. Read that file **before touching the form**.
3. Apply, following its recipe.
4. If you hit something the playbook does not cover and you have to work it
   out, **append a new `### Obstacle` block before you finish**. Record what
   broke, the symptom you actually saw, and the fix that worked. If you burned
   more than two tool calls figuring something out, it belongs in the file.
   Re-read the file first: other agents edit it concurrently.
5. If the playbook told you something that turned out to be wrong, correct it
   in place rather than adding a contradicting entry. A stale recipe is worse
   than no recipe.

## What a good entry looks like

Bad: "dropdowns are tricky, be careful."

Good: names the selector, the symptom, and the working fix, so the next agent
can pattern-match without re-deriving. See the entries in `greenhouse.md`.

**Playbooks are meant to be shareable.** Record portal mechanics, never the
candidate: no names, contact details, answers, graduation dates, visa facts,
or which companies were applied to. Where an entry needs an answer, cite the
profile key (`answers.yml` `work_authorization.<CC>.require_sponsorship_future`,
`search.yml` `application_profiles.<profile>.start_date`) instead of the value.

## Documents an agent may upload

| Document | Where | Rule |
|---|---|---|
| Resume | the slice row's `resume_pdf`: the profile's base resume (`search.yml` `application_profiles.<profile>.resume_pdf`) or its keyword-tailored build under `out/resumes/tailored/<job>/` (`docs/ats-keywords.md`) | The attached file must be exactly the size of the row's `resume_pdf` on disk (`stat -f%z`). Anything else means something fabricated a file |
| Transcript | the transcript PDF the candidate provided, if any | Only into a form that explicitly requires a transcript. Never where a resume was asked for, and never into email, chat or anything published |

Nothing else is ever uploaded, and no agent creates, converts or edits a
document.
