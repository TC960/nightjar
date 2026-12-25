# Lever

## URLs and ids

- Posting: `https://jobs.lever.co/<company>/<posting-uuid>`. Form: the same URL
  plus `/apply`. A slice row's `apply_url` sometimes lacks `/apply`; the form is
  then `<apply_url>/apply`.
- The company slug is **case-sensitive**: a mixed-case slug such as `AcmeCo`
  typed in lowercase 404s ("Sorry, we couldn't find anything here"). Use
  the row's `apply_url` exactly; never retype the slug.
- A posting whose `/apply` returns 404 is closed: park it as closed.
- Rows from aggregators carry a `job_id` that is not the Lever UUID (for example
  `speedyapply::<hash>`). Use the slice row's `job_id` in every ledger row,
  claim and file name; run artifacts are matched by `*<job_id>*`. Look rows up
  by `job_id` or `apply_url`, never by line position (Python counts from 0,
  eyes from 1) and never from the tab URL. A `::` in a file name is fine on macOS.

## Lever is a hand-off portal: the agent never clicks submit

Every Lever form carries an invisible hCaptcha (Obstacle 8), and the clean-mode
rules in `overnight-agent.md` allow no CAPTCHA. So the Lever worker fills and
verifies the form, and **the candidate submits it**. The orchestrator blocks any
submit click on Lever. For each job that passes every rule:

1. Fill every field, upload the resume, and verify it all exactly as for a real
   submission.
2. Never tick a box that certifies, attests or consents for the candidate
   (Obstacle 10).
3. Stop before the submit click. Save the form with `pdf` to
   `out/applications/pdfs/<company>-<job_id>.pdf` (Obstacle 23), then run
   `form_dump.js` and write its JSON to `<company>-<job_id>-answers.json`, then
   run `form_lint` on it (Recipe, step 10).
4. Leave the tab open on the filled form, inside the Lever tab group, and open a
   fresh tab for the next job.
5. Record the job `parked` with a reason that starts `HANDOFF:`, in both the
   attempts log and the claims file (the worker prompt gives both commands).
   Append `Check: <what>` to that reason for anything the candidate should look
   at before submitting (see "Posting and form disagree" below).

A HANDOFF park has the same 14-day cooldown as any park. After it the row can
come back, sometimes under another source's `job_id`. Before filling, look the
posting up in `attempts.attempts()` by `job_id` **and** by the posting UUID in
`apply_url`. Never refill a job that was already handed off: the candidate would
be asked to submit the same application twice.

Because the worker never submits, this playbook has no success-page text.

## Recipe

1. **Pre-screen first** (Obstacle 31). Read the posting and the form's required
   questions with `fetch` before opening anything.
2. Open the `/apply` URL in your own tab. The form renders at once, no spinner.
   If a `cookieconsent` dialog overlays it, click its deny/dismiss button
   (Obstacle 11). Never touch the `Apply with LinkedIn` iframe.
3. **Attach the resume first** (Obstacle 1). The attach parses the PDF and
   overwrites the contact fields (Obstacle 4). Wait for the parse to land
   (Obstacle 15) before filling anything.
4. Text inputs: unlike Ashby, Lever accepts programmatic writes. Use `act fill`
   with `clear: true` (Obstacle 9), or the native value setter plus
   `input`/`change`/`blur` in `evaluate`. Only Current location (Obstacle 5) and
   select2 widgets (Obstacle 22) need real clicks.
5. Radios and checkboxes: `act click` the option's `LabelText` ref, one at a
   time, then read `input:checked` back (Obstacles 10, 17, 19). Native selects:
   `act select` (Obstacle 3).
6. Custom questions ("cards"): read their labels from the DOM, not the snapshot
   (Obstacles 28, 36).
7. If the form has a survey `What is your location?` select, set it first: it
   reveals the country's survey questions. Then answer the EEO selects, then
   re-sweep for required fields, since answering Disability adds two more
   (Obstacle 6).
8. Final read-back of every contact field, as the last step before the PDF. The
   parse can revert values late; re-set anything that reverted and clear `org`
   last if it should be empty.
9. Confirm the hCaptcha is there (Obstacle 8) and stop.
10. `pdf`, then `form_dump.js`, then
    `python -m jobbot.form_lint <answers.json> --profile <row's application_profile> --country <row's work_country>`.
    Fix every `BLOCK` in the form, dump again, re-run until `OK`. A `BLOCK` that
    cannot be fixed parks the job with reason `form_lint: <first BLOCK line>`.
    Then record the HANDOFF.

## Where each answer comes from

Values come from `profile/answers.yml`, the row's application profile in
`profile/search.yml` (`application_profiles.<profile>`: `expected_graduation`,
`returning_to_school`, `start_date`, `resume_pdf`), and
`profile/free_text_answers.md`. Work-authorization answers use
`work_authorization.<work_country>` from the slice row (US or UK; see
`docs/countries.md`). A question nothing here answers parks the job.

| Lever field | Source |
|---|---|
| Full name (`name`) | `identity.full_name`, never the resume parse's version (Obstacle 4) |
| Email (`email`) | `identity.email` |
| Phone (`phone`) | `identity.phone` (optional on most forms, required on some) |
| Current location (`location`, hidden `selectedLocation`) | `identity.location_city` / `location_state`, via Obstacle 5 |
| Current company (`org`) | `preferences.current_company`; empty means leave it empty and clear the parse's value. Required: Obstacle 12 |
| LinkedIn / GitHub / Portfolio / Other (`urls[...]`) | `identity.linkedin`, `identity.github`, `identity.website`. A `urls[Other]` box labelled with the employer's name stays empty; clear it if the parse filled it |
| Preferred name | `identity.preferred_name` |
| Pronouns (checkbox grid, sometimes a text box too) | `demographics.pronouns`; empty means tick nothing |
| How did you hear | `preferences.how_did_you_hear`. Not offered: pick `Other`, and type the value only if `Other` reveals a text box. No text box: `Other` alone, noted |
| "Which location are you applying for?" (`opportunityLocationId` or a card select) | the option matching the slice row's `location` (a remote posting gets the remote option). If the row does not settle it, pick the posting's own location and add a `Check:` |
| Work authorization, sponsorship, visa details | `work_authorization.<work_country>.*`, per Obstacle 13 |
| "Previously employed by <company>?" | `background.previously_employed_here` (often a checkbox group, not radios) |
| Over 18 | `background.over_18` |
| EEO selects (`eeo[gender]`, `eeo[race]`, `eeo[veteran]`, `eeo[disability]`) and voluntary surveys | `demographics.*`. Option wording varies ("I am not a veteran" vs "I am not a protected veteran"); race is sometimes a radio group. Age range or date of birth: no key, leave blank |
| CC-305 signature (`eeo[disabilitySignature]`, `eeo[disabilitySignatureDate]`) | `identity.full_name` and today's date, MM/DD/YYYY (Obstacle 6) |
| SMS consent | `preferences.sms_opt_in` |
| Relocation, in-office days, commute | `preferences.willing_to_relocate`, `preferences.onsite_five_days_per_week`, `preferences.work_arrangement`. A "check all cities that apply" list sourced only by `willing_to_relocate`: tick them and add a `Check:` |
| Salary / compensation | `preferences.salary_policy` and `never_auto_answer` (see "Salary" below) |
| School, degree, major, GPA | `education.*`; a single field-of-study dropdown takes the first of `education.field_of_study_fallbacks` it offers |
| Graduation date | the row's `expected_graduation`. If a checkbox/select list does not offer that month, pick `Other` (and the specify box if there is one) |
| Start date / availability | the row's `start_date` |
| Languages | `extended.languages`. It lists languages, not levels, so a "Native / Fluent / Intermediate" radio is unsourced |
| "Contact me about future jobs" / `consent[marketing]` | leave unticked |
| Privacy consent (`consent[store]`), "I certify", "Confirmation of information provided" | the candidate ticks these (Obstacle 10) |
| "If yes, who referred you?" (required even after answering No) | `Not referred` |
| Transcript upload | `out/documents/transcript.pdf`, only where the form explicitly requires a transcript |
| Required cover-letter **file** | no such file: park. Never generate one |
| Free-text and motivation questions | `profile/free_text_answers.md`, verbatim. Required with no approved answer: park (Obstacle 2) |

---

## Obstacles

### Obstacle 1 — attaching the resume: the file input is hidden

**Symptom:** the resume file input is not in the accessibility tree, so
`upload` has no ref; clicking the button does not open a picker.

**Fix:** first try `upload` with the ref of the `ATTACH RESUME/CV` **button**
(the `button`, not the `link`). That usually works with no other step.

If it does not, expose the input. Never build a `File` object in JS, and never
write inline styles on the input's **ancestors**: forcing `display`/`position`
on them collapses the layout so the location and Portfolio boxes overlap, and
later clicks and keystrokes land in the wrong field.

```js
// in evaluate:
const inputs = [...document.querySelectorAll('input[type=file]')];
const resume = inputs[0];            // confirm which one by its nearest label text
for (let p = resume.parentElement, d = 0; p && d < 6; p = p.parentElement, d++) {
  p.classList.remove('hidden');
  p.removeAttribute('hidden');
}
resume.style.cssText += ';display:block;visibility:visible;opacity:1;position:fixed;top:12px;left:12px;width:250px;height:38px;z-index:2147483647';
resume.setAttribute('aria-label', 'REAL RESUME INPUT');
```

Then `grep pattern:"REAL RESUME INPUT"` for the ref, and `upload` to it. If the
layout is already broken, `removeAttribute('style')` on the ancestors restores
it without losing the attached file (re-check `files[0].size`).

A form with several file inputs (resume, a required transcript, optional
"supporting documentation"): label each one, upload each, leave optional ones
empty. Remove every `aria-label` you added before running `form_dump.js`, or it
becomes the field's label in the answers JSON.

**Verify:** `input.files[0].size` must equal the on-disk size of the row's
`resume_pdf` (or the tailored build the row names): `stat -f%z <path>`, in a
command of its own (Obstacle 26). A mismatch means a wrong or fabricated file:
stop (AGENT-RULES.md: never fabricate a file).

### Obstacle 2 — free-text and custom questions with no source park

Free-text questions ("In one sentence, tell us why you are interested in this
position") are answered only from `profile/free_text_answers.md`, verbatim.
Workers never compose one. A required free-text question with no approved
answer parks the job.

Lever employers add custom required questions that the profile has no key for.
Each of these has parked jobs; none may be guessed:

- degree or school start date (MM/YYYY); year in school (Junior / Senior)
- high school name and graduation year
- "highest **completed** level of education": a degree in progress is not
  completed, and "No degree" is not sourced either
- language proficiency level
- AI-notetaker consent; "share my resume with external partners" consent; an
  acknowledgement of an in-person identity / right-to-work check
- preferred office picks ("select 1-3"), "where are you spending the summer"
- stance questions ("any reason you could not fully support the U.S. military?")
- export control: "countries of which you are a citizen or permanent resident,
  and **when you obtained such status**" (the date is not in the profile)
- "Have you ever been terminated or asked to resign?"
- three professional references with contact details; prior employers with
  years worked
- "years of experience with <tool>", "describe a <specific> bug you fixed",
  "something you built with <tool>" stories, "have you worked in a remote team"
- a required salary box with no posted range; a required cover-letter file

When the candidate adds the answer to their profile, the job fills on a later run.

### Obstacle 3 — a combobox option is covered by the header

**Symptom:** clicking an option in a dropdown (e.g. Previous employment) fails
with "Element is covered by `<div.main-header>`".

**Fix:** `act select` on the combobox ref with the option value ("No", "Yes")
instead of clicking the option.

### Obstacle 4 — attaching the resume autofills and overwrites the contact fields

**Symptom:** after the attach, `Full name`, `Email`, `Current company`,
LinkedIn, GitHub and `Other website`/Portfolio hold values nobody typed: the
name as the resume prints it (middle initial), the resume's email address, a
past employer, the candidate's website copied into a URL box.

**Cause:** Lever parses the attached PDF and fills the contact fields from it.
There is no separate "Autofill from resume" widget; the ordinary attach does it.

**Fix:** attach first, wait for the parse (Obstacle 15), then overwrite: name
`identity.full_name`, email `identity.email`, URLs from `identity.*`.
`Current company` from the parse turns an optional field into a false claim:
clear it unless `preferences.current_company` names that employer. Re-read
every field before the PDF.

### Obstacle 5 — Current location: an autocomplete with a hidden `selectedLocation`

**Symptom:** the visible `input[name="location"]` shows the right city, but
`input#selected-location` (`name="selectedLocation"`) still holds
`{"name":""}`, so Lever treats the location as unset.

**Cause:** setting `.value` never fires Lever's place lookup, so no id is bound.

**Fix:** real keystrokes and a real click on a result:

1. `act click` the location box (or `click_at` its centre). In `evaluate`,
   confirm `document.activeElement.name === 'location'`. If not, check
   `document.elementFromPoint(x, y)` at the box centre; something else on top
   means the layout broke (Obstacle 1). An element called
   `BROWSEROS-AGENT-OVERLAY` there is harmless.
2. Clear the box, then `act type` with **no ref**, so the keystrokes go to the
   focused element: a stem of `identity.location_city`, a comma, and the first
   letters of the state. A `type` with a `ref` once reported ok while the text
   landed in `Other website`.
3. Wait about 3 s (a `setTimeout` inside `evaluate`). The rows are
   `.dropdown-results .dropdown-location` and appear only after the "Loading"
   row goes. No rows: type one more character; that fires the search.
4. Rows have no ref. In **one** `evaluate`, `scrollIntoView({block:'center'})`
   the exact row, read its `getBoundingClientRect()`, and return the centre.
   Then `act kind:"click_at"` those coordinates. A `click_at` on a row below the
   viewport empties the box instead of choosing.
5. Assert `#selected-location` holds both a `name` and an `id`, e.g.
   `{"name":"<City>, <ST>, USA","id":"<id>"}`. No id means it did not
   take. Then check `Other website` and Portfolio did not catch the text.

### Obstacle 6 — answering Disability status reveals two more required fields

**Symptom:** the form sweeps clean, you pick a `Disability status`, and two new
required inputs appear: `eeo[disabilitySignature]` ("Enter your full name") and
`eeo[disabilitySignatureDate]` ("MM/DD/YYYY"), the CC-305 signature block. A
PDF or answers JSON taken before this is stale.

**Fix:** answer the EEO selects first, then re-sweep required fields, fill the
signature with `identity.full_name` and today's date, and only then take the
`pdf` and run `form_dump.js`. The date is a **signature date**: add
`Check: CC-305 signature dated <date>; update it if submitting on another day`
to the HANDOFF reason.

A sweep that catches this and anything else still unset:

```js
[...document.querySelectorAll('.application-question')].map(li => {
  const lab = li.querySelector('.application-label');
  if (!lab || !/✱/.test(lab.innerText)) return null;
  const inputs = [...li.querySelectorAll('input,select,textarea')];
  const answered = inputs.some(i =>
    (i.type === 'radio' || i.type === 'checkbox') ? i.checked
    : i.type === 'file' ? (i.files && i.files.length) : !!i.value);
  return answered ? null : lab.innerText.trim();
}).filter(Boolean);
```

### Obstacle 7 — the page shows the uploaded filename in UPPERCASE

**Symptom:** `input.files[0]` is correct, but
`document.body.innerText.includes('<file>.pdf')` is `false`, which looks like a
failed attach.

**Cause:** Lever renders the filename uppercased in the text layer as well as
in CSS, and shows a `Success!` badge.

**Fix:** compare lowercased, or confirm with the `Success!` badge and
`files[0].size`, never a case-sensitive substring test.

### Obstacle 8 — every Lever apply form carries an invisible hCaptcha

**Symptom:** a fully filled form has `div#h-captcha.h-captcha` with a
`data-sitekey` and height 0, two hidden `hcaptcha-enclave.html` iframes, a
script from `js.hcaptcha.com/1/secure-api.js?host=jobs.lever.co`, and a hidden
`h-captcha-response` input posted with the form. It appears on every employer's
form: it is Lever-wide.

**Cause:** Lever runs invisible hCaptcha on submit. It may pass silently or pop
a challenge; nothing on the page says which until the click.

**Rule:** the clean-mode rules allow no CAPTCHA, so Lever is a hand-off portal
(top of this file): fill, verify, leave the tab open, record `HANDOFF:`. Never
click submit and never try to solve or bypass the captcha. Detect it with:
`!!document.querySelector('.h-captcha,[data-sitekey],iframe[src*=hcaptcha]')`.

### Obstacle 9 — `act fill` APPENDS to resume-autofilled values unless `clear: true`

**Symptom:** after the attach (Obstacle 4), `act fill` on Full name produced
the parsed name with the typed name glued on the end; Email likewise held two
addresses run together. Filling a field with `""` did nothing, so the parsed
Current company stayed.

**Fix:** pass `clear: true` on every `act fill` after the attach. To empty a
field (Current company, a duplicate Other website), use the native value setter
in `evaluate` and dispatch `input`, `change` and `blur`. Read every value back.

### Obstacle 10 — consent checkboxes: the click technique, and why hand-off mode leaves them empty

**Symptom:** `act check` on the required privacy checkbox `consent[store]`
returned ok, but it read `checked: false`.

**Technique:** `act click` the checkbox's `LabelText` ref instead, then assert
`document.querySelector('input[name="consent[store]"][type=checkbox]').checked === true`.
The same works for any Lever checkbox that `act check` will not set.

**Rule in hand-off mode:** the worker never ticks a box that consents,
certifies or attests for the candidate: `consent[store]`, a CPRA "I Consent"
card, "I certify and agree", "Confirmation of Information Provided". The
candidate ticks them before submitting. Leave `consent[marketing]` and
"contact me about future opportunities" unticked in every mode.

A **required** consent left empty makes `form_lint` print
`BLOCK ...: required and empty`. The worker prompt says a `BLOCK` that cannot be
fixed parks the job, so such a form ends as a `form_lint:` park, with the form
otherwise complete and the tab left open, not as a HANDOFF. Say in the reason
that the consent is the only gap.

A consent paragraph with no checkbox is plain text; there is nothing to tick.

### Obstacle 11 — banners and the sticky header cover fields; a covered `act fill` silently drops the value

**Symptom:** `act click` on Current location, a survey radio or the CC-305
Date fails with "covered by `<div.message>`" / `<h4.text-white>` (the bottom
"Privacy Notice" banner), "covered by `<div.main-header-content>`" (the sticky
header), or "covered by `<p>`" (a `cookieconsent` dialog). Worse, a multi-field
`act fill` returned ok, filled Name, and left `eeo[disabilitySignatureDate]`
empty with no error.

**Fix:** before acting on a field, `el.scrollIntoView({block:'center'})` in
`evaluate`. That is enough for the bottom banner and the header; leave the
banner's buttons alone. A `cookieconsent` dialog that overlays the form needs
its deny/dismiss button clicked first. After any `act fill`, read every value
back: an ok from `act` is not evidence the value landed.

### Obstacle 12 — some forms make `Current company` required

**Symptom:** on some forms (Spotify's, for one) `org` has `required`.
Obstacle 4 says to clear the parse's employer, which leaves a required field
empty.

**Fix:** never keep a past employer from the parse. If
`preferences.current_company` is set, use it. If it is empty and
`education.currently_enrolled` is true, use `education.school` and add
`Check: Current company is required; used <value>` to the HANDOFF reason.
Otherwise park. Where the field is optional, leave it empty.

### Obstacle 13 — work-authorization wording on Lever forms

Lever employers word these questions their own way, and often render Yes/No as
a **checkbox pair** (a `cards[...]` group with a hidden JSON input) instead of
radios. Click the visible option's `LabelText` and read `input:checked` back;
the `act` diff says "no change" even when it landed.

- "Are you currently authorized to work in the U.S. and for our company **on
  an ongoing indefinite basis**?" is the any-employer question in disguise:
  answer `authorized_any_employer`. Temporary authorization is not indefinite.
  The separate "Will you now or in the future require immigration sponsorship
  (e.g., H-1B, TN, STEM OPT Training Plan)?" gets Yes if
  `require_sponsorship_now` or `require_sponsorship_future` is true.
- Any "any employer(s)", "without needing visa sponsorship or transfer",
  "without restriction" or "unrestricted right to work" wording maps to
  `authorized_any_employer`, including "authorized to work with any employers
  in the US **now**?". Never Yes unless that key is true.
- Plain "legally authorized to work in <country>?" gets `authorized_to_work`.
- One question that collapses "now or in the future" gets
  `collapsed_now_or_future`.
- Compound status questions ("Are you on EAD, OPT or CPT? Or need an H-1B
  transfer?"): answer only if `visa_status` settles every part; otherwise park.
- Some forms use text boxes or textareas instead of radios, sometimes two of
  them (one required, one optional). A free-text sponsorship or visa-details box
  gets `visa_status`. Never invent a visa expiry date. A "type of sponsorship"
  radio gets the option that matches `visa_status`. `form_lint` checks the
  wording against the profile.
- A question about a country with no `work_authorization` block (e.g. "legally
  eligible to work in Canada") has no source: park.
- Some forms have no work-authorization question at all. That is fine; they
  hand off as normal.
- `form_lint` may not recognise "ongoing indefinite basis" as any-employer
  wording and BLOCK a correct No against `authorized_to_work: true`. Do not
  change a correct answer to clear a BLOCK: park with `form_lint: <BLOCK line>`
  and leave the form filled.

### Obstacle 14 — a multi-field `act fill` can silently skip a field

**Symptom:** one `act fill` with Full name, Email and Phone (`clear: true`)
returned ok; Name and Email landed, Phone stayed empty, with nothing covering it.

**Fix:** read every value back after a fill. Fill in small groups, after
centring each group (Obstacle 11). Re-filling the one field alone works.

### Obstacle 15 — the resume parse can land after your fill and overwrite it again

**Symptom:** attach, wait a few seconds, fill name, email, phone and LinkedIn
with `clear: true`. The diff shows the right values, and in the same diff
`Current company` gets the parse's employer and Email and LinkedIn flip back to
the resume's values a moment later. The parse response had not arrived yet.

**Fix:** after the attach, poll (up to about 10 s; 6 to 9 s is typical) until
`input[name=org]` or `input[name=email]` holds a parsed value, or the resume
widget shows `Success!`, **before** filling. The parse can still overwrite after
the first pass, so the final read-back of every contact field is the last step
before the PDF. Re-fill anything that reverted, and clear `org` last.

### Obstacle 16 — `tab_groups` sometimes groups a phantom "user" twin of your tab

**Symptom:** `tabs action="new"` returns page N, but `tab_groups create pages:[N]`
reports page N-1, labelled as the user's tab, on the same URL. Ungrouping and
retrying maps to the twin again.

**What it is:** almost certainly two ids for one physical tab. The tools label
it "user", so do not close or navigate it. Accept the reported id and move on;
do not loop on regrouping.

### Obstacle 17 — `act click` on a radio/checkbox `LabelText` reports "no change" even when it landed

**Symptom:** several `LabelText` clicks in a row each returned
`no change since last snapshot`; reading `input:checked` straight after showed
all of them had landed.

**Fix:** never re-click on a "no change" diff; a second click unticks a
checkbox. Read the state instead:
`[...document.querySelectorAll('input[type=radio]:checked, input[type=checkbox]:checked')].map(i => i.name+' = '+i.value)`.

### Obstacle 18 — BrowserOS drops the connection mid-form

**Symptom:** three radio clicks sent in parallel: the first returned ok, the
second `ECONNRESET`, the third "browser session not connected". A `tabs list`
seconds later worked, same session, every tab in place.

**Fix:** do not re-send failed clicks blindly. Once `tabs list` answers, read
the form state back (`input:checked`, text values, `files[0].size`) and redo
only what is missing. Send clicks one at a time, never in parallel.

### Obstacle 19 — survey checkboxes are covered by Lever's styled `<img>`

**Symptom:** `act click` on a survey checkbox fails with "covered by `<img>`"
(Lever draws its own tick box over the real input). Clicking the `LabelText`
ref instead fails with "covered by `<div.main-header-content>`".

**Fix:** in `evaluate`, `scrollIntoView({block:'center'})` the **input** (find
it by `value`), then `act click` its `LabelText` ref, one question at a time,
reading `input:checked` back after each.

### Obstacle 22 — select2 widgets (school pickers): `act select` and typing do nothing

**Symptom:** a "school" question is a hidden `<select>` behind a select2
combobox. `act select` leaves the visible field empty; `act type` lands on a
`<span>` and types nothing. Some of these have no search box at all and list
thousands of schools, starting on "Other".

**Fix:** `act click` the combobox to open it. In `evaluate`, find the
`.select2-results__option` whose text **equals** the school as the list spells
it (`education.school`), `scrollIntoView({block:'center'})` it, read its rect,
and `act click_at` the centre. Verify with `select.selectedOptions[0].text`. If
the school is not listed, choose `Other` and fill the specify box.
`form_dump.js` reports a select2 field with an empty `value` and the chosen
school as its label; that is expected, not a blank field.

A form with a native university select of thousands of options snapshots at
tens of thousands of tokens. Read labels from the DOM instead (Obstacle 31).

### Obstacle 23 — the `pdf` tool saves under `~/.browseros/tool-output/`

The hand-off PDF must be at `out/applications/pdfs/<company>-<job_id>.pdf`
(company lowercased, spaces as hyphens). `pdf` returns a path under
`~/.browseros/tool-output/`; `cp` it into place and check the size. Write the
`form_dump.js` JSON with the `Write` tool, unchanged; never rebuild or edit it
by hand. If a context reset happens first, re-run `form_dump.js` on the
still-open tab.

The disk is case-insensitive: a file for the same job whose company differs
only in case overwrites the earlier one. `ls | grep -i <company>` first if the
older files matter.

### Obstacle 26 — the `Bash` hook refuses a command that touches the resumes directory

**Symptom:** a `stat -f%z` of the row's tailored resume chained into a larger
command that also ran `cp` was refused ("resumes are built by the orchestrator
before apply ..."), and nothing else in the command ran either.

**Cause:** the hook refuses any command that names `out/resumes` and also
contains a write verb (`cp`, `mv`, `rm`, a redirect, ...).

**Fix:** get the size in a command of its own: `stat -f%z <resume_pdf>` or
`python -c "import os; print(os.path.getsize('<resume_pdf>'))"`. Do the PDF
`cp` and the answers-JSON write separately.

### Obstacle 28 — custom-card textboxes all snapshot as "Type your response"

**Symptom:** a card section (an address block, a payroll-provider block of
First/Middle/Last/Address/City/State/Zip) shows several textboxes, every one
named "Type your response", so a ref's field is unknowable from the snapshot.
On some forms the snapshot shows no question labels at all.

**Fix:** read the labels from the DOM in document order,
`[...document.querySelectorAll('.application-question')].map(q => q.innerText)`,
and map them to refs or inputs by position. The inputs are named
`cards[<uuid>][field0]`, `[field1]`, ... (native selects and textareas too).
Read the values back by name afterwards. One employer's card ids are the same
across its postings, so one `evaluate` can fill all of them. A State box that
is plain text takes the state as the profile spells it.

---

## Later findings, by topic

### Obstacle 31 — pre-screen every posting with `fetch` before opening a form

Most slice rows fail on a sentence in the posting or a required question on the
form. Find that out without spending a tab or an attempt. From any open
`jobs.lever.co` tab, run one async `evaluate` over the next batch of rows (a
batch of 60+ fits in one `Promise.all` under the 30 s cap):

```js
async () => {
  const paths = ['/<company>/<uuid>'];   // each row's apply_url path, minus /apply
  const dp = new DOMParser();
  const get = async u => { const r = await fetch(u); return r.ok ? dp.parseFromString(await r.text(), 'text/html') : null; };
  const RX = /[^.]{0,120}(\d+\+?\s*(?:-|to)?\s*\d*\s*years|citizen|green card|permanent resident|clearance|polygraph|u\.s\. person|itar|export|sponsor|unrestricted|master'?s|ph\.?d)[^.]{0,120}/gi;
  return Promise.all(paths.map(async p => {
    const post = await get(p), form = await get(p + '/apply');
    if (!post || !form) return { p, closed: true };
    const text = post.body.textContent.replace(/\s+/g, ' ');
    const required = [...form.querySelectorAll('.application-question')]
      .filter(q => q.textContent.includes('✱'))          // test ✱ BEFORE slicing
      .map(q => q.textContent.replace(/\s+/g, ' ').trim().slice(0, 160));
    return { p, hits: text.match(RX) || [], pay: text.match(/\$[\d,]+k?(\s*[-–]\s*\$?[\d,]+k?)?/gi) || [], required };
  }));
}
```

- **Test `✱` before slicing a label.** A long required export-control question
  has its `✱` after the cut; a filter that sliced first missed it.
- The context around each hit is what separates a required line ("Must have:
  3+ years") from a preferred one. Read it before deciding.
- The deciding sentence is often at the **bottom** of the posting: in a
  "Compensation / Work Authorization" section, between the salary band and the
  EEO paragraph, or after the requirements list. Read the whole text, past the
  first 5,000 characters.
- Each posting decides for itself: two postings from one employer can differ on
  sponsorship or years. Read each one.
- The slice row is no evidence the posting is clean. `rescued_by_review`,
  `unlabeled_level: true`, `description_source: none`, a thin description, or a
  `sponsorship_reason` of "sponsorship unlabeled" / "READ THE POSTING" have all
  sat on rows that failed on a plain sentence in the posting.
- If the label list is not enough, every custom question's text, type and
  options are in the form's hidden `baseTemplate` inputs (Obstacle 36).
- If fewer rows are genuinely fillable than the target, stop there. Never open
  forms just to use attempts, and never refill an earlier hand-off to reach a
  number.

### Posting-level signals: ineligible vs park

Only a posting's own text can make a row ineligible on sponsorship. Record the
outcome even when no form was opened, quoting the sentence, or the row comes
back in every slice:

- **Ineligible** (`ineligible`, sentence quoted), judged against
  `work_authorization.<work_country>`:
  - a sponsorship refusal ("unable to sponsor", "will not sponsor employment
    authorization", "not eligible for employer-sponsored work authorization,
    either at the time of hire or thereafter", "must not require visa
    sponsorship or have work authorization based on OPT or CPT", "authorization
    to work ... without restriction or need for sponsorship") when the candidate
    needs sponsorship;
  - a citizenship, permanent-residency or "U.S. person" requirement the
    candidate does not meet;
  - a required security clearance or polygraph (not one listed only as a plus)
    when `security_clearance` is false.
- **Not ineligible by itself:** "U.S. person **or otherwise eligible for deemed
  export licensing**". It is not a refusal; the job usually parks on other
  unsourced questions.
- **Park** (`parked`, sentence quoted): a stated minimum of years of experience
  or a required graduate degree the candidate does not have; a required
  screening question whose truthful answer is a knock-out; a campus posting
  whose graduation window disagrees with the row's `expected_graduation` (the
  form and resume would disagree); any required question from Obstacle 2.

### Obstacle 36 — never write into a card's hidden `baseTemplate`; read it to list the questions

Each custom card has a hidden `input[name="cards[<id>][baseTemplate]"]` holding
the card's JSON definition (`{"createdAt":...,"fields":[...]}`). The answers go
in `cards[<id>][field0]`, `[field1]`, ... (an `input`, `textarea` or `select`).

- A selector like `input[name^="cards"]` or `input[name^="cards"][required]`
  matches `baseTemplate` first. The native setter then overwrote the definition
  with "Yes", and the sweep showed `field0` still empty. Target
  `[name$="[field0]"]` (or the `[fieldN]` the sweep reports).
- If a `baseTemplate` is overwritten, restore it exactly from the server copy:
  in `evaluate`, `fetch(location.pathname)`, parse with `DOMParser`, read that
  card's `input[name$="[baseTemplate]"]` value and assign it back. Do not reload
  the form to undo it.
- **Reading it is useful.** A card whose heading looks like a person's name
  (a recruiter's) with one unlabeled required textbox is a real question; its
  text is only in the JSON:
  `JSON.parse(document.querySelector('input[name$="[baseTemplate]"]').value).fields`
  (`fields[].text`, type, options). Iterating every `baseTemplate` is the
  quickest way to list every custom question on a Lever form.

### Form structure worth knowing

- A survey `What is your location?` select (often unnamed, inside "Demographic
  survey") gates that country's survey: gender, race, veteran, sometimes age
  range and ethnicity checkboxes. The radios do not exist until it is set: set
  it first, then re-snapshot for refs.
- A form can carry several voluntary surveys for other locales, hidden.
  Fill the visible one only. `form_dump.js` still lists the hidden groups with
  empty values; that is harmless.
- Some forms are bare: resume, name, email, phone, location, company, URL boxes,
  maybe pronouns and EEO selects, no custom questions. They need only the parse
  fix and the location recipe.
- Plain text, textarea, native select and radio fields can all be set in a
  single `evaluate` (native setter plus `input`/`change` events, `label.click()`
  for radios), which is much faster than one `act` per field. Read them back:
  one salary box set this way read empty a moment later, and `act click` plus
  `act type` on its ref stuck.
- Tick checkbox groups with one `evaluate` loop of `input.click()` calls indexed
  by option, then read `input:checked`.

### Posting and form disagree

When the posting says one thing and the form allows another (the posting wants
the degree complete by a date the row's `expected_graduation` misses, while the
form offers a later option; a contract or part-time role; a posting that
mentions export-compliance programs without a U.S.-person rule), answer the
form truthfully from the profile and append `Check: <the posting's sentence>` to
the HANDOFF reason. The candidate decides before submitting.

### Salary

Follow `preferences.salary_policy`. A required salary or "target compensation"
box with no posted range parks (`no_posted_range`). With a posted range and
`posted_range_single_value: midpoint`, type the midpoint of the range for this
role and location, never above the posted top; with `park`, park. Separate
min/max boxes take the posted range. An optional salary box stays empty.

### Record-keeping

- The recorder is `from jobbot import attempts` (`jobbot/attempts.py`).
  `attempts.attempts()` is a function returning a list of dicts:
  `{job_id, company, title, outcome, reason, apply_url, attempted_at}`.
- When the recording command is chained with `&&` after something that fails
  (an import error), it never runs. Check the claims file's line count after
  each record.
- The attempts log is append-only; a row recorded under the wrong id stays.
  Get the `job_id` right the first time (see "URLs and ids").
- `profile/free_text_answers.md` is read-only for workers. A hook limits writes
  to `needs-review/`, `docs/playbooks/`, `out/runs/`, `out/logs/`,
  `out/applications/pdfs/` and `/tmp`. Do not route around it.
- A helper script run from `/tmp` cannot `import jobbot` unless the repo root is
  on `PYTHONPATH`; `python -c` from the repo root works without it.

### BrowserOS neo quirks seen on Lever runs

- Tool schemas (`act`, `upload`, `evaluate`, `pdf`, `tabs`, `tab_groups`, ...)
  can arrive as deferred tools after a context reset; load them with
  ToolSearch (`select:...`) before the first call.
- Pass the `session` value the tools echo on every call. Omitting it gives a new
  handle, and group and tab ownership no longer line up.
- Parameter names: `tab_groups` takes `pages` (not `tabIds`); `act` takes
  `kind` (not `action`); `click_at` takes `x`, `y`; plain `click` needs a ref.
  `wait` takes `for` / `value` / `timeout` and has no time or `ms` option: for a
  pause, use a `setTimeout` inside `evaluate`.
- On some connections `snapshot` and `grep` return no text. Use `run` with
  `await browser.page(N).snapshot()`; its `.refs` and `.text` work.
- `read format:text` truncates at 5,000 characters and saves the full text
  under `~/.browseros/tool-output/`; search that file for
  `sponsor|citizen|clearance|years`. On some connections it returns only a
  length: use `evaluate` with `document.body.innerText`.
- Tab groups: the Lever group is blue and titled `Lever · <Company>` (or
  `Lever · PARKED <Company>`). `tab_groups create` often returns a grey or red
  group: follow it with `tab_groups update` (`groupId`, `color: blue`, `title`).
  `tabs new` without `groupId` opens an ungrouped tab, and can land in the
  previous company's group: check `tab_groups list` after opening a tab. One
  shared group's title is whatever was set last, so retitle right after each
  record. `tab_groups update` can return `group_out_of_scope` when the group is
  gone; do not loop on it.

---

New problem? Re-read this file first (agents edit it concurrently), then append
a `### Obstacle <next number>` block (63 and up): the symptom you saw, the
cause if known, and the fix that worked. No company outcomes, run tallies or
facts about the candidate.
