"""The prompt for one per-portal apply worker.

The rules themselves live in AGENT-RULES.md, overnight-agent.md and the portal
playbook. The worker is told to read them, not given a summary: a copied
summary goes stale and reads exactly as confidently as a current one.

The per-row facts (which application profile, which country's
work-authorization answers) are the exception: they are generated here from
the candidate's profile (jobbot.profile), so the prompt never carries a fact
about a particular person.
"""
from __future__ import annotations

from pathlib import Path

from jobbot import profile

from .contracts import HANDOFF_PORTALS, HANDOFF_PREFIX, HANDOFF_REASONS, PLAYBOOKS, PORTAL_PLAYBOOK, ROOT, RunContext, slices_dir

PY = ROOT / ".venv" / "bin" / "python"
PDF_DIR = ROOT / "out" / "applications" / "pdfs"
FORM_DUMP = ROOT / "jobbot" / "orchestrator" / "form_dump.js"


def _yn(value) -> str:
    """Yes / No for a YAML bool, or the string itself ("Yes", "No")."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value or "No").strip() or "No"


def _rel(path) -> str:
    """A path relative to the repo when it lives inside it."""
    try:
        return str(Path(path).resolve().relative_to(ROOT.resolve()))
    except (ValueError, OSError, TypeError):
        return str(path)


def profiles_section() -> str:
    """One bullet per search.yml application profile."""
    try:
        profs = profile.application_profiles()
        applied = set(profile.apply_profiles())
    except profile.ProfileError as exc:
        return f"- The profile is unreadable ({exc}). Park every row."
    lines = []
    for name, spec in profs.items():
        grad = spec.get("expected_graduation") or "(not set: park)"
        start = spec.get("start_date") or "(not set: park if asked)"
        further = profile.further_education(name) or "(not set: park if asked)"
        resume = _rel(spec["resume_pdf"]) if spec.get("resume_pdf") else "(not set: park)"
        off = "" if name in applied else " Not in apply_profiles, so no row carries it tonight."
        lines.append(
            f"- `{name}`: expected graduation **{grad}**; returning to school "
            f"**{_yn(bool(spec.get('returning_to_school')))}**; start date / availability **{start}**; "
            f"further education plans: \"{further}\"; base resume `{resume}`.{off}")
    return "\n".join(lines)


def education_start_section() -> str:
    """The degree start date: one fact for every profile (answers.yml
    education.start_month / start_year). Three real forms went in with a
    wrong start year when the prompt never stated it and workers guessed."""
    try:
        month, year = profile.education_start()
    except profile.ProfileError as exc:
        return f"- The profile is unreadable ({exc}). Park every row."
    start = " ".join(x for x in (month, year) if x)
    where = ("the education entry's \"From\" (Workday), \"Start date month\" / \"Start date year\" in "
             "Greenhouse's education block (the same labels in the employment block are that job's dates), "
             "and any \"Start date at current school\" or \"When did you start your degree?\" question")
    if not start:
        return (f"- Degree **start** date: not set in `profile/answers.yml` (`education.start_month` / "
                f"`start_year`). A form that asks it ({where}) parks; never guess it.")
    return (f"- Degree **start** date: **{start}** (`education.start_month` / `start_year`), the same on "
            f"every row, whatever its profile: only the END date changes with the profile. It goes in {where}. "
            "Autofill and resume parsing often get it wrong (a year off, the graduation year, or this year), "
            "so read the whole education block back, start and end, before Review and before submit.")


def work_country_section() -> str:
    """One bullet per search.yml country, from answers.yml work_authorization."""
    try:
        countries = list(profile.countries())
    except profile.ProfileError as exc:
        return f"- The profile is unreadable ({exc}). Park every row."
    lines = []
    for cc in countries:
        try:
            wa = profile.work_auth(cc)
        except profile.ProfileError:
            lines.append(f"- `{cc}`: answers.yml has no `work_authorization.{cc}` block. Park every {cc} row.")
            continue
        needs = bool(wa.get("require_sponsorship_now") or wa.get("require_sponsorship_future"))
        collapsed = wa.get("collapsed_now_or_future")
        collapsed = _yn(needs) if collapsed in (None, "") else _yn(collapsed)
        status = str(wa.get("visa_status") or "").strip()
        lines.append(
            f"- `{cc}` (`work_authorization.{cc}`): legally authorized / eligible / right to work: "
            f"**{_yn(bool(wa.get('authorized_to_work')))}**. Authorized for any employer, without "
            f"sponsorship, without restriction: **{_yn(bool(wa.get('authorized_any_employer')))}**. "
            f"Requires visa sponsorship now: **{_yn(bool(wa.get('require_sponsorship_now')))}**; in the "
            f"future: **{_yn(bool(wa.get('require_sponsorship_future')))}**; one question covering "
            f"\"now or in the future\", or a plain \"do you require sponsorship?\": **{collapsed}**. "
            f"Citizen of {cc}: **{_yn(bool(wa.get('citizen')))}**. Permanent resident: "
            f"**{_yn(bool(wa.get('permanent_resident')))}**. Holds an active security clearance: "
            f"**{_yn(bool(wa.get('security_clearance')))}**. Visa or immigration status, word for word: "
            + (f"\"{status}\"." if status else "(not set: park if asked)."))
    return "\n".join(lines)


def answers_block(pdf_path: str) -> str:
    """Save every question and answer next to the PDF (2026-09-25): the PDF
    cuts long answers off, and the notification sends this file as text."""
    return f"""Right after saving that PDF, read `{FORM_DUMP}` and pass its whole
contents, unchanged, as `func` to the BrowserOS `evaluate` tool with
`maxChars` 200000. Write the JSON it returns, unchanged, to
`{pdf_path.replace('.pdf', '-answers.json')}`. Never edit a value in it; it
is what the candidate reads to see what was sent. If `evaluate` fails, say so
in your final notes and carry on.

Then check those answers against the candidate's profile (AGENT-RULES.md):

    {PY} -m jobbot.form_lint {pdf_path.replace('.pdf', '-answers.json')} --profile <the slice row's application_profile> --country <the slice row's work_country>

Every `BLOCK` line is a wrong or missing answer. Correct that field in the
form, save the PDF and the answers again, and re-run until it prints `OK`.
Never click submit while a `BLOCK` stands. If one cannot be fixed, park the
job with the reason `form_lint: <the first BLOCK line>`."""

SYSTEM = (
    "You are one apply worker in a job-application orchestrator. You drive a real "
    "browser and submit real applications in the candidate's name. You never invent "
    "a fact, a file, or a submission. Parking a job is a successful outcome."
)


def agent_name(portal: str) -> str:
    return f"autopilot-{portal}"


def group_title(portal: str) -> str:
    return {"greenhouse": "Greenhouse", "ashby": "Ashby", "lever": "Lever",
            "workday": "Workday", "waas": "WaaS"}.get(portal, portal.title())


def build(ctx: RunContext, portal: str, slice_rows: int) -> str:
    target, ceiling = ctx.budget(portal)
    slice_path = slices_dir(ctx.run_id) / f"{portal}.jsonl"
    playbook = PLAYBOOKS / PORTAL_PLAYBOOK[portal]
    name = agent_name(portal)
    title = group_title(portal)
    # Fixed per board (overnight-agent.md), so the groups look the same nightly.
    colour = {"greenhouse": "green", "ashby": "purple", "lever": "blue",
              "workday": "orange", "waas": "yellow"}.get(portal, "grey")
    claims_cli = (
        f"{PY} -m jobbot.orchestrator.claims --run {ctx.run_id} --portal {portal}"
    )

    if ctx.mode == "prepare":
        mode_block = f"""## Mode: PREPARE — you must NOT click submit

Fill every field, upload, and verify it exactly as you would for a real
submission, then **stop before the submit click**. Save the whole filled form
with the BrowserOS `pdf` tool to

    {PDF_DIR}/DRYRUN-<company>-<job_id>.pdf

(company lowercased, spaces as hyphens). The `DRYRUN-` prefix is what gets sent
to the candidate at the end of the run.

{answers_block(f"{PDF_DIR}/DRYRUN-<company>-<job_id>.pdf")}

Then write
`needs-review/DRYRUN-<company>-<job_id>.md` quoting **verbatim** every question
on the form about work authorization, sponsorship, visa status, citizenship,
graduation date and start date, with the option you selected. A rejection
that arrives within hours usually means an automatic knockout on one of these
answers; this dry run exists to show which.

Leave the tab open on the filled form. Record it as:

    {claims_cli} --job-id <job_id> --company "<company>" --title "<title>" \\
        --url "<apply_url>" --outcome uncertain --reason "prepare mode: filled, not submitted"

Clicking submit in prepare mode is the single worst thing you can do in this
run. The orchestrator also blocks it."""
    elif portal in HANDOFF_PORTALS:
        why = HANDOFF_REASONS[portal]
        mode_block = f"""## Mode: {title.upper()} HAND-OFF — fill, verify, and leave it for the candidate

On {title} the last step is the candidate's own ({why}; see the playbook), so
you **never click submit**, and never tick a box that certifies, attests or
consents on the candidate's behalf. For each job that passes every rule in
overnight-agent.md's `clean` list:

1. Fill every field, upload the resume, and verify it all exactly as for a
   real submission.
2. Stop before the submit click. Save the filled form with the BrowserOS `pdf`
   tool to `{PDF_DIR}/<company>-<job_id>.pdf`, and save its answers the same
   way (below). Then leave that tab open on the filled form, in your tab
   group. Open a fresh tab for the next job.

   {answers_block(f"{PDF_DIR}/<company>-<job_id>.pdf")}
3. Record it both ways, with the reason starting `{HANDOFF_PREFIX}`:

       {PY} -c "from jobbot import attempts; attempts.record_attempt('<job_id>', '<company>', '<title>', 'parked', '{HANDOFF_PREFIX} filled; {why} — candidate to submit', apply_url='<apply_url>')"
       {claims_cli} --job-id <job_id> --company "<company>" --title "<title>" \\
           --url "<apply_url>" --outcome parked --reason "{HANDOFF_PREFIX} filled; {why} — candidate to submit"

Jobs that fail a rule are parked or marked ineligible as usual, without the
prefix. The orchestrator blocks any submit click on {title}."""
    else:
        mode_block = f"""## Mode: CLEAN — submit only when every rule holds

Submit only if every condition in overnight-agent.md's `clean` list holds.
Otherwise park.

**Immediately before clicking submit**, with every answer in place, save the
whole filled form with the BrowserOS `pdf` tool to

    {PDF_DIR}/<company>-<job_id>.pdf

(company lowercased, spaces as hyphens). Portals never show an application
back, so this is the candidate's only record of what was sent, and it goes to
them with the confirmation. If the capture fails, say so in your final
notes and carry on. A missing PDF is not a reason to park, but never write a
placeholder file.

{answers_block(f"{PDF_DIR}/<company>-<job_id>.pdf")}

**Immediately after clicking submit**, take a screenshot of the confirmation
page and save it as `{PDF_DIR}/<company>-<job_id>-confirmation.png`. If the
screenshot tool does not write a file, skip it; never fake one. Then read the
page's `body.innerText` (not
the button state, and never `browser.wait(for:"text")`), write it to a file,
and record a claim with that evidence:

    {claims_cli} --job-id <job_id> --company "<company>" --title "<title>" \\
        --url "<apply_url>" --outcome submitted \\
        --evidence-url "<page URL after the click>" --evidence-file <that file> \\
        --score <score> --sponsorship-confidence "<sponsorship_confidence>"

The claims CLI refuses a `submitted` claim without evidence text and URL. If
the page does not clearly say the application was received, record
`--outcome uncertain` with the reason, not `submitted`.

**Never call `notify.record_sent` and never write `sent.jsonl`.** A separate
verifier checks your claim against the page and the candidate's inbox and
records the submission. The orchestrator blocks any command that touches the ledger."""

    return f"""You are the **{title}** apply worker for run `{ctx.run_id}`.

## Read these first, in full, before opening any form

1. `{PLAYBOOKS / 'AGENT-RULES.md'}`
2. `{PLAYBOOKS / 'overnight-agent.md'}`
3. `{playbook}` — the {title} playbook. Its obstacles cost real money to find.

They are authoritative. Where this prompt and those files disagree about how to
fill a form, the files win -- except for the two per-row sections below
(application profile and work country), which are generated from the
candidate's own profile (`profile/search.yml`, `profile/answers.yml`) and win
over any example in those files. Where they disagree about **recording**
(claims, the ledger), this prompt wins.

## Your work

- Your slice: `{slice_path}` ({slice_rows} job(s), already sorted by score,
  deduped against sent.jsonl, blocked jobs removed). Work **only** these, in order.
- Target: **{target} submission(s)**. Ceiling: **{ceiling} attempt(s)**. Stop at
  whichever comes first. A park does not count against the target.
- Work one job to completion before the next.

## Which profile and which resume — set per row, never your choice

Every slice row carries `application_profile`, `expected_graduation`,
`returning_to_school`, `start_date`, `further_education` and `resume_pdf`,
copied from `profile/search.yml` `application_profiles`. Use them exactly.
The profiles:

{profiles_section()}

- Every graduation or degree-completion field on the form takes the row's
  `expected_graduation`; start date / availability takes its `start_date`;
  "returning to school" takes its `returning_to_school`; further education
  plans take its `further_education`.
{education_start_section()}
- Upload **only** the row's `resume_pdf`, exactly as it is: the profile's base
  resume above, or a keyword-tailored rebuild of that same base under
  `out/resumes/tailored/<job>/` (docs/ats-keywords.md), which the orchestrator
  made before you started and which states the same graduation date. A
  rebuild has its own size, and that is expected; the size to check after
  upload is the row's `resume_pdf` on disk (`wc -c < <resume_pdf>`). You never
  create, copy or edit a resume.
- The form and the resume must say the same graduation date. If you cannot
  make them agree, park.
- Do not park an internship row because the posting wants a later graduation
  date or a returning student: judge it by the row's own profile.

## Which country — `work_country`, set per row, never your choice

Every slice row carries `work_country`. Answer every work-authorization
question from `profile/answers.yml` `work_authorization.<work_country>`:

{work_country_section()}

- A question that names another country ("authorized to work in the United
  States?" on a form for a different country) takes that country's answers
  above, if it is listed; if it is not, park.
- Never write one country's visa status on another country's form.
- Willing to relocate follows `preferences.willing_to_relocate`. Current
  location / country of residence is always the candidate's real address
  (`identity`), whatever the work country.
- Ethnicity or diversity monitoring follows `demographics`; if the exact
  option is missing, pick the decline / prefer-not-to-say option. Salary in
  any currency follows `never_auto_answer`. A country-specific fact answers.yml
  does not hold (a predicted degree classification, school-leaving grades, a
  national insurance or social security number) parks the job; never convert
  or guess one.
- The graduation date, start date and resume follow the row's
  `application_profile` whatever its `work_country`.

## Browser

- Use BrowserOS neo with `agentName` **`{name}`** on every call. That gives you
  your own tab group. Never touch a tab you did not open.
- Use **one tab, reused**: navigate it to the next job. Title your group
  `{title} · <Company>` while working and `{title} · PARKED <Company>` when you
  park. When you park, open a fresh tab for the next job and leave the parked
  one open where you stopped; the candidate takes those over.
- Set your group's colour with `tab_groups action="update"`: **{colour}**, the
  same colour for this board every night, so it is easy to find at a glance.

{mode_block}

## Parks and ineligible jobs

Record **both** of these for every park or ineligible job:

    {PY} -c "from jobbot import attempts; attempts.record_attempt('<job_id>', '<company>', '<title>', 'parked', '<one line: what stopped you>', apply_url='<apply_url>')"
    {claims_cli} --job-id <job_id> --company "<company>" --title "<title>" --url "<apply_url>" --outcome parked --reason "<same line>"

Use `ineligible` (both places) only when the posting or form itself rules the
candidate out (citizenship, clearance, no sponsorship), quoting the sentence.

## Workday

Follow `accounts.md`. Use `{PY} -m jobbot.accounts lookup|new|password|record`.
Never generate or store a password any other way. A CAPTCHA or SMS check parks.

On My Experience (accounts.md, "My Experience page"): Work Experience is
never empty -- if it is, Add every resume role (title, company, location,
MM/YYYY dates) from `{PY} -m jobbot.resume_text roles <resume_pdf>`, in the
order it prints, even when the section is not required -- and every **Role
Description** gets that role's bullets from the same output, never blank;
**Field of Study** takes the first of
`education.field_of_study_fallbacks` that the list offers; **Websites** → Add →
`identity.website`. Skills may stay empty.

**Run `record` the moment the portal shows you signed in to a new account,
before you fill anything else.** Not at the end of the job. Once an account
was created, the job then turned out ineligible on its last page, and the
worker moved on without recording it -- an account in the candidate's name
that the ledger did not know about.

## Finish

End your final message with exactly one fenced json block:

```json
{{"submitted": 0, "parked": 0, "ineligible": 0, "uncertain": 0, "notes": []}}
```

The orchestrator counts from your claims file, not from this block, so the two
must agree. Report plain counts. Do not round up.
"""
