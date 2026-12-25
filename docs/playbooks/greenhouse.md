# Greenhouse / MyGreenhouse

URL shapes: `job-boards.greenhouse.io/<board>/jobs/<id>`,
`job-boards.eu.greenhouse.io/<board>/jobs/<id>`,
`boards.greenhouse.io/<board>/jobs/<id>?gh_jid=<id>`, and the embed form
`job-boards.greenhouse.io/embed/job_app?for=<board>&token=<id>`.

**Open the embed URL built from the row's `apply_url`, or the `apply_url`
itself. Never rewrite it to `my.greenhouse.io`** (Obstacle 21).

> **A stale recipe is worse than no recipe.** This file once kept a recipe step
> that rewrote every URL to a route that had stopped rendering forms. The
> obstacle recording the breakage was there, but the recipe still said to
> rewrite, so agents kept turning working URLs into dead ones and parked every
> Greenhouse row in a night. When an obstacle invalidates a step, fix the step;
> do not only append the obstacle.

When you add a finding, append a `### Obstacle N — <topic>` block at the end
with the next free number. Re-read the file first; other workers edit it
concurrently. Write the lesson, not the run: no candidate facts, no company
outcomes, no counts.

## Recipe

1. **Pre-screen over the public API before opening a browser** (Obstacle 46):
   `boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>?questions=true`.
   Read the posting's requirements and every required question. Rows that
   park (a fact the profile lacks, a hard experience minimum, a required essay
   with no approved answer, salary with no posted range) or are ineligible
   (the posting refuses sponsorship the row needs, citizenship, clearance) are
   settled here with no browser time (Obstacle 25). A 404 means the posting
   closed.
2. **Open the form:** `https://job-boards.greenhouse.io/embed/job_app?for=<board>&token=<id>`
   (EU boards: `job-boards.eu.greenhouse.io`), with board and id parsed from
   the row's `apply_url` (Obstacle 46). If the page lands on `?error=true` or a
   careers index, the posting is closed (Obstacle 32).
3. Remove the support-chat iframe if present (Obstacle 4).
4. **Upload the resume first, before typing anything.** The row's
   `resume_pdf` (or the tailored build the row names) goes to the **second**
   `Attach` ref in the Resume/CV group (Obstacle 17). Run
   `stat -f%z <resume_pdf>` as its own command just before; the page never
   shows a size, so confirm the filename inside the Resume/CV group afterwards
   (Obstacle 18).
5. **Fill.** If the browser is signed in to MyGreenhouse, an autofill fires on
   the first interaction (Obstacle 22): let it, then read every value back and
   correct it from the profile. If it does not fire, fill every field by hand.
   Answer from the sources table below. A question no source answers parks;
   never guess.
6. **List the unset required fields** (Obstacle 0), and again after answering:
   conditional fields (race after Hispanic/Latino, "If yes, describe" boxes)
   appear only after other answers.
7. **Save the PDF and the answers JSON** (`form_dump.js`), then run
   `.venv/bin/python -m jobbot.form_lint <pdf>-answers.json --profile <row's application_profile> --country <row's work_country>`.
   Fix every `BLOCK`, save both again, re-run until `OK`. A `BLOCK` that
   cannot be fixed parks the job (`form_lint: <first BLOCK line>`). Do this
   after the last dropdown, so the saved files match what gets sent.
8. Click **Submit application**, once.
9. If an 8-character security code is demanded, read it from Gmail and enter
   it (Obstacle 1). This is the expected cost of the public form, not a failure.
10. **Confirm against `location.href` and `body.innerText`**, read in a
    separate call after the click (Obstacle 62). The URL must reach
    `/confirmation` (embed: `/embed/job_app/confirmation?for=<board>&token=<id>`)
    and the page must say "Thank you for applying" or "Your application has
    been received". Never confirm from the button state, and never with
    `browser.wait(for:"text")`: it reports success for text that is not on
    the page.

## Where the answers come from

Every value comes from the candidate's profile. Each slice row carries its
`application_profile` (`full_time` or `internship`) and its `work_country`
(US or UK); answer work authorization from `work_authorization.<work_country>`
(see `docs/countries.md`).

| Field on the form | Source |
|---|---|
| First / middle / last name | `identity.first_name`, `identity.middle_name`, `identity.last_name` |
| One box for the whole name; legal name | `identity.full_name`; `identity.legal_full_name` where it says legal |
| Preferred name | `identity.preferred_name` |
| Email | `identity.email` |
| Phone | `identity.phone_digits` typed into the tel input, after picking the country in the phone Country combobox (Obstacle 43) |
| Location (City) | `identity.location_city` / `location_state` / `location_country`, picked as the board's "City, State, Country" option (Obstacle 43) |
| Address, zip | `identity.address_line_1`, `address_line_2`, `postal_code` |
| LinkedIn / GitHub / Website | `identity.linkedin`, `identity.github`, `identity.website`. A bare "Website" box is `identity.website`, not GitHub; a required "links to open-source projects" box can take `identity.github` |
| School | `education.school`, spelled the way the board's list spells it (Obstacle 7) |
| Degree | `education.degree`, as the list's matching level (lists name levels, not majors) |
| Discipline | `education.major` / `major_second` if offered, else the first offered entry of `education.field_of_study_fallbacks` (Obstacle 24) |
| Education end date | the row's `expected_graduation` (`profile/search.yml` `application_profiles.<profile>`); "Currently enrolled" unchecked (Obstacle 8) |
| Education start date | the degree's start date on the resume; blank if optional and not stated |
| GPA | `education.gpa`, with the scale where the form asks for it; buckets per Obstacle 31 |
| Still a student | `education.currently_enrolled` |
| Returning to school / further education | the row's `returning_to_school`; `extended.further_education_plans.<profile>` |
| Start date / availability | the row's `start_date` |
| Authorized to work | `work_authorization.<CC>.authorized_to_work` |
| Requires sponsorship | `require_sponsorship_now`, `require_sponsorship_future`; one question covering both: `collapsed_now_or_future` (Obstacle 19) |
| "Any employer", "without sponsorship", "without restriction" | `authorized_any_employer` (WARNING below) |
| Citizen, permanent resident, "U.S. person" | `citizen`, `permanent_resident` |
| Visa / immigration status | `visa_status`, verbatim, or the option naming exactly that status |
| Security clearance | `security_clearance` |
| EEO / voluntary self-identification | `demographics.*` (Obstacle 57) |
| Over 18, felony, worked here before, non-compete, references | `background.*` |
| Current company / occupation | `preferences.current_company` (empty means not currently employed), `preferences.current_occupation` |
| How did you hear | `preferences.how_did_you_hear`; lists that lack it, Obstacle 15 |
| Relocation, onsite, travel | `preferences.willing_to_relocate`, `onsite_five_days_per_week`, `open_to_travel`, `travel_max_percent` |
| SMS recruiting consent | `preferences.sms_opt_in` |
| Salary / compensation | only what `preferences.salary_policy` allows for a posted range; otherwise park |
| Languages, notice period | `extended.languages`, `extended.notice_period` |
| Motivation, narratives, cover letter | `profile/free_text_answers.md`, verbatim, or park (Obstacle 13) |
| Anything on `never_auto_answer` | never answered; a required one parks |
| Resume | the row's `resume_pdf` (or the tailored build the row names) |
| Transcript | `out/documents/transcript.pdf`, only where the form explicitly requires one (Obstacle 11) |

### WARNING — the combined work-authorization dropdown

Some forms replace the two-question pair (authorized? / need sponsorship?)
with **one** dropdown whose options look like:

- "I am authorized to work in the United States for any employer"
- "I am authorized to work but will require sponsorship now or in the future"
- "I am not authorized to work in the United States"

Pick the option that matches `work_authorization.<work_country>`:

- **Never pick "authorized for any employer"** (or "no sponsorship required")
  unless `authorized_any_employer` is true and neither `require_sponsorship_*`
  is. "Any employer, no restriction" reads as citizen or permanent-resident
  status; a false one is a misrepresentation on a document an employer relies
  on.
- If the profile says authorized but requires sponsorship (now or later),
  choose the option that says **authorized AND will require sponsorship**.
  Wording varies: "authorized ... based on a valid work permit which needs to
  be sponsored by the company I work for" says both.
- If no option is accurate, park and quote the options. A common list with no
  accurate option for a candidate who is authorized now but needs sponsorship
  later: "any employer" / "present employer only" / "I require sponsorship to
  work" / "not authorized" / "status unknown". Never pick the nearest one.
- Two separate questions (authorized? and sponsorship?) are not this trap:
  answer each from its own key.
- A status list (US Citizen / Green Card / H-1B / F-1 OPT / TN / Other): pick
  the option that names exactly the status in `visa_status`. An option naming
  a status the candidate does not hold yet (OPT not yet granted, for example)
  is false; take `Other` if offered, otherwise park.

---

## Obstacles

### Obstacle 0 — before debugging a failed submit, LIST THE UNSET REQUIRED FIELDS

**Symptom:** submit does nothing, validation errors appear, every field you
filled looks correct. Easy to burn 90+ tool calls re-filling things that were
already fine.

**Fix:** one `evaluate` that enumerates every combobox still reading
`Select...`, *before* touching anything:

```js
return JSON.stringify([...document.querySelectorAll('[role="combobox"]')].map(c => {
  let n = c, lab = null;
  for (let d = 0; d < 6 && n; d++) { n = n.parentElement; if (!n) break;
    lab = n.querySelector('label'); if (lab && lab.textContent.trim()) break; }
  const ctrl = c.closest('div[class*="control"]');
  return { label: lab ? lab.textContent.trim() : c.id,
           value: ctrl ? ctrl.innerText.replace(/\s+/g,' ').trim() : '' };
}).filter(x => !x.value || x.value === 'Select...'));
```

The label text carries the `*`, so this shows exactly which *required* ones
are blank. On one software job the answer was **SAT Score\*** and **ACT
Score\*** — fields nobody thinks to look for. Also scan the upload groups
(Obstacle 34) and text inputs: the full read-back recipe is in Obstacle 53.

**Do not guess test scores, GPA, or any other fact about the candidate to
clear a required field.** "Did not take" is a factual claim too. With no
profile fact, park.

### Obstacle 1 — Logged-out forms demand an emailed verification code

**Symptom:** after clicking Submit on `job-boards.greenhouse.io` (US or EU
host, embed or not), the button goes `[disabled]`, the URL does not change,
and further down the page: *"A verification code was sent to … enter the
8-character code to confirm you're a human."* The code boxes can render below
the fold while the start of `body.innerText` still shows the job description,
and the page can look as if it reloaded back to the job post. Search the whole
text (or take a screenshot) for "verification code" / "Security code" before
concluding anything.

Not every form asks; many go straight to `/confirmation`. A signed-in
MyGreenhouse session may suppress it, but never rely on that. If Submit goes
disabled and no code boxes appear, read `location.href` first: it is usually
already the confirmation URL.

**Fix: read the code from Gmail and enter it.**

```
mcp__claude_ai_Gmail__search_threads   subject:"Security code for your application to <Company>" newer_than:1d
mcp__claude_ai_Gmail__get_message      <the matching id>     # only if the snippet does not show the code
```

The sender is `no-reply@us.greenhouse-mail.io` or
`no-reply@eu.greenhouse-mail.io`. Take the newest message in the thread; the
code is usually readable in the search snippet.

**Entering it:** the boxes are `#security-input-0` … `#security-input-7` and
auto-advance. `act click` the first "Security code" box, then `act type` the
code with no ref; it fans out across the boxes. If only one character lands,
type the first character, then the remaining seven on the same ref (or with no
ref into the focused box). `clear: true` breaks it, and `fill` on the first
box fails. Read the boxes back in a **separate** call (an `evaluate` batched
next to the `type` read only the first character):

```js
[...document.querySelectorAll('input[id^=security-input]')].map(x => x.value).join('')
```

Check Submit is enabled, click it, then confirm per the recipe.

**Scope, and do not exceed it:** read only the message carrying the code.
Never send, delete, label, or modify mail. If no code arrives within a couple
of minutes, park the job and say so; do not resubmit the form to trigger
another one.

**This is not a licence for CAPTCHAs.** The code proves control of an address
the candidate owns and connected for this purpose. A CAPTCHA, or a "if this
is a bot, say Mona Lisa" question, asks whether you are a person; those stay
forbidden (AGENT-RULES). The invisible reCAPTCHA badge is not a challenge
(Obstacle 39).

The old way around the code was the `my.greenhouse.io/jobs/<board>/<id>`
route, where the email rendered prefilled and no code was requested. That
route no longer renders a form (Obstacle 21), so the code is no longer
avoidable.

### Obstacle 2 — `[role="option"]` is a global query and will hit the wrong list

**Symptom:** picking "Yes" for a work-authorization question silently selects
`Afghanistan +93`.

**Cause:** the phone widget's country list (`#iti-*__country-listbox`, 244
options) is always present in the DOM at **zero size**. A page-wide
`querySelectorAll('[role="option"]')` finds those first.

**Fix:** filter to listboxes with a non-zero bounding rect, and exclude any
id starting with `iti-`:

```js
const visible = [...document.querySelectorAll('[role="listbox"]')]
  .filter(l => { const r = l.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
  .filter(l => !l.id.startsWith('iti-'));
```

### Obstacle 3 — react-select will not open from a synthetic click

**Symptom:** `el.click()` or dispatched `mousedown`/`pointerdown` on the
control leaves `aria-expanded="false"`; no menu, no options.

**Fix:** open it with a **trusted** CDP click — the `act` tool,
`kind: "click"`, targeting the combobox ref. Then read the options from a
fresh `grep` for `option "` (or the snapshot) and `act`-click the exact option
ref. Synthetic events work for plain `<input>`s but not for opening these
menus.

- **One dropdown at a time.** Dependent selects must be done sequentially; a
  parallel click closes the listbox and the next ref goes stale. Option refs
  are valid only right after the `grep` or snapshot that produced them.
- Refs are sequential (Clear = listbox - 1, then the listbox, then the
  options). If the inline diff is truncated, read the option refs from the
  saved diff file: `grep -n "option\|listbox\|Clear" <file> | grep "^[0-9]*:+"`.
- "Element is detached" means a re-render invalidated the ref; re-snapshot.

### Obstacle 4 — the Forethought chat widget covers buttons

**Symptom:** `act failed: Element … is covered by <iframe#forethought-chat>`.

**Fix:** delete it once per page load:

```js
document.querySelectorAll('#forethought-chat, iframe[title="Virtual Assistant Chat"]')
  .forEach(e => e.remove());
```

Sticky `<header.header>` covers things too — if a Save button reports covered,
re-navigate to the page and redo that one section; the dialog is short.

### Obstacle 5 — `act kind:"type"` does not focus its ref

**Symptom:** typing a school name appends it to the **phone** field, lands in
a neighbouring dropdown ("End date month" receiving half of a degree name), or
lands in the GPA box. On some plain textboxes `type` on an unfocused ref
silently drops the text, and the field is empty in `form_dump`.

**Fix:** always `act kind:"click"` the target ref first, then `act kind:"type"`
(with no ref, or the same ref). Refs shift after any DOM mutation; re-snapshot
between a click and the next targeted action rather than reusing stale refs.

- **Never `type` after a click that did not return ok.** The text goes to
  whatever was focused last (a failed School click sent the next `type` into
  Phone). Typing into a combobox you did not click first does the same.
- For plain text inputs the safest route is the React native setter by element
  id (Obstacle 6), then a read-back.

### Obstacle 6 — `fill` with `clear:true` interleaves characters

**Symptom:** setting Last Name over an existing value produced the two strings
shuffled together, character by character.

**Fix:** for plain text inputs, set the value through React's native setter:

```js
Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')
  .set.call(el, '<value>');
el.dispatchEvent(new Event('input',  { bubbles: true }));
el.dispatchEvent(new Event('change', { bubbles: true }));
```

This is also the only reliable way to set the numeric year spinbuttons
(`#startYear`, `#endYear`, `end-year--1`) — `fill` and `type` both no-op on
them. Some legal-name fields are `textarea`s: use
`HTMLTextAreaElement.prototype` for those.

### Obstacle 7 — the school typeahead needs real keystrokes AND the board's spelling

**Symptom:** typing the full school name offers only `Create "<what you
typed>"`.

**Cause:** two separate things. (a) A programmatic `fill` sets the value
without triggering the async search at all. (b) The list may spell the school
differently from the resume: a hyphen where you typed a comma
(`University of X - Campus`), no spaces around the hyphen (`University of
X-Campus`), or a different word order.

**Fix:** `fill` a stem, then **type one more character** to fire the search
(`fill` → `University of Exa`, then `type` → `m`). If the full name finds
nothing, search on the most distinctive word (the campus or city) and pick the
list's spelling of `education.school`.

- **Never retype an autofilled School.** The search is remote and can return
  nothing for typed text, so overwriting it leaves the field empty. If that
  happens, reload and leave School alone.
- **A "school" question can be a plain text input that looks like a
  typeahead.** Typing a stem leaves the partial string there and no list ever
  appears; submit then fails with "This field is required." next to a field
  that has text. Set the full `education.school` with the native setter.
- **The combobox can return no options at all** on some boards. If School is
  optional, leave it blank; do not force a value.

### Obstacle 8 — "Currently enrolled" wipes the graduation date

**Symptom:** checking it disables and clears End date month/year.

**Fix:** leave it **unchecked** and set the row's `expected_graduation`
explicitly. Early-career recruiters filter on graduation date; a blank one
drops the application from the search. Unchecking also clears the month —
re-select it after.

### Obstacle 9 — Escape inside the apply dialog offers to discard everything

**Symptom:** a `press Escape` meant to close a dropdown raises
*"Are you sure you want to lose your progress?"*.

**Fix:** click **Keep editing**. To close a stray dropdown, click a neutral
part of the dialog instead of pressing Escape.

### Obstacle 10 — full snapshots of these forms are very expensive

The country list alone is ~246 accessibility nodes, and it appears in the diff
every time it opens or closes.

**Fix:** use `snapshot` with `mode: "interactive"` — it returns only the
actionable elements, typically 10-20 lines instead of 250. Use `evaluate` for
read-only state checks. Reserve screenshots for a final visual confirmation.
If the granular tools return only counts, see Obstacle 33.

### Obstacle 11 — a required Academic Transcript

**Symptom:** the form marks "Academic Transcript\*" or "Undergraduate
Transcript\*" required and will not submit without it.

**Fix:** a transcript goes in only where the form explicitly requires one.
Upload `out/documents/transcript.pdf` to the second `Attach` ref of the
Transcript group (Obstacle 17); check its size on disk with `stat -f%z` first.
An optional "Graduate Transcript" stays empty. A required *graduate* transcript
the candidate does not have, or no transcript file on disk, parks the job.

### Obstacle 12 — React state errors on the year spinbutton

**Symptom:** filling the "End date year" spinbutton with `fill` throws React
error #185 about controlled component state. The year is duplicated (four
digits typed twice into one box) and later submits fail silently with no
message.

**Fix:** never use `fill` or `type` on year spinbuttons; use the native setter
(Obstacle 6). If React errors still occur, the form state is corrupt:
navigate away and back, then re-enter every field. As a last resort, click the
spinbutton and use arrow keys.

### Obstacle 13 — `never_auto_answer` is binding; free text comes only from `free_text_answers.md`

**Symptom:** a required "write 2-3 sentences on why you want to work here".

**Rules:**

- `profile/answers.yml` `never_auto_answer` lists questions an agent never
  answers, even when it could guess. A required one parks the application.
- Motivational and narrative free text ("why do you want to work here", "what
  excites you", "describe a time", a cover letter) comes **only** from
  `profile/free_text_answers.md`, pasted verbatim. Workers never write to that
  file. A required question with no approved answer parks; quote the question.
  An optional one stays blank.
- A paraphrase of the resume is not an answer to a motivation question; it is
  a generic answer wearing the candidate's name.
- **Reuse:** the same company often repeats a question across reqs. Approved
  text for that exact question is reusable verbatim. A question asked per role
  ("what specifically drew you to this internship") needs an approved answer
  for that role.
- Multi-select "which areas interest you", rankings and other preferences are
  the same category: park unless the profile states the preference.

### Obstacle 14 — absence from answers.yml does NOT mean "No"

**Symptom:** a form asked "have you received an academic scholarship?". The
field was not in `answers.yml`, so the agent reasoned that achievements would
have been documented and answered **No**. The fact was unknown, not No: had
the candidate held one, the application would have gone in with a false answer.

**Cause:** treating a registry gap as evidence of absence. `answers.yml` does
not hold every fact; the resume carries facts the YAML does not.

**Fix:** a missing key means **unknown**, never `false`. Before answering a
factual yes/no that the profile does not hold, check the row's resume
(`.venv/bin/python -m jobbot.resume_text roles <resume_pdf>`) and
`profile/candidate_profile.md`. If it is still not answerable, park and name
the missing fact in the reason so the candidate can add it.

### Obstacle 15 — "do not guess" does not mean "stop on every unmatched dropdown"

**Symptom:** "How did you connect with us?" offered only a conference /
partnership / on-campus event / virtual event / Other. The profile's
`how_did_you_hear` matched none of them. The agent halted the application.

**Cause:** over-applying the no-guessing rule, on a question that had a
correct answer available.

**Fix — know which category a question is in:**

| Category | Example | What to do |
|---|---|---|
| Fact about the candidate you cannot source | test scores, awards, clearance, years of experience | **Park.** Never infer, never treat a registry gap as "No" |
| Motivational free text | "why do you want to work here", "describe a time" | `free_text_answers.md` or **park** (Obstacle 13) |
| Constrained dropdown, one option accurate by elimination | "How did you connect with us?" → Other | **Answer it.** Not a guess |

`Other`, `None of the above`, `N/A`, `Prefer not to say` and `Did not take`
are legitimate selections **when they are true**. Only park when no available
option is accurate. "How did you first hear" with a plain `Other` takes it;
a list with only specific channels (job boards, a named event) and no true
option parks. A list with an `Other` option but no text box: pick `Other`;
free text goes only where there is a box for it.

Same-looking option, opposite behaviour: `Did not take` is false for a test
the candidate took and true for one they did not. Read the fact, not the shape
of the widget.

### Obstacle 16 — "describe a project" is factual; "describe a time" is not

**Symptom:** an agent halted on *"Have you interned previously? Company name,
duration, key responsibilities"*, filing it as forbidden free text. It is
employment history and sits verbatim on the resume.

**Cause:** matching on question SHAPE (long, free-text, starts with
"describe") instead of on what the question ASKS FOR.

**Fix — route on the content:**

| Asks for | Examples | Action |
|---|---|---|
| Motivation or feelings | why do you want to join, what excites you, cover letter | `free_text_answers.md` verbatim, or park |
| A personal narrative / behavioural story | describe a time you failed, disagreed, led | `free_text_answers.md` verbatim, or park |
| Salary, notice period, references | — | `preferences.salary_policy`, `extended.notice_period`, `background.can_provide_references`, or park |
| Verifiable history | internships, companies, durations, responsibilities, graduation date | **Answer from the resume** (`jobbot.resume_text`). Do not stop |
| A technical project and its measured result | what did you build, what was the gain | **Answer from the resume**, unless it requires choosing WHICH project (park unless `free_text_answers.md` covers it) |

"Which programming languages are you comfortable with" is answered from the
resume, never from the posting's keywords.

### Obstacle 17 — attaching to the right file field (resume, transcript, portfolio)

**Symptom:** `upload` returns "Node is not a file input element", or an agent
reports "the file input element is not accepting the upload" for a required
second file field and gives up.

**Cause:** each upload group renders `Attach, LabelText, Attach, Dropbox,
Google Drive, Enter manually`. The **first** `Attach` is a button; the
**second** `Attach` ref is the `input[type=file]`. Several groups also carry
identical surrounding text ("Attach Attach"), so a one-level context check
cannot tell Resume from Portfolio from Transcript.

**Fix:** `upload` (`page`, `ref`, `file`) straight to the second `Attach` ref
inside the right group. To identify the group, walk further up the DOM; at
about 5 ancestors the group label appears:

```js
[...document.querySelectorAll('input[type=file]')].map((i, n) => {
  const chain = []; let node = i;
  for (let d = 0; d < 10 && node; d++) { node = node.parentElement; if (!node) break;
    chain.push((node.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 70)); }
  return { n, chain };
});
// -> chain[4] reads "Portfolio or Cover Letter ..." vs "Academic Transcript* ..."
```

If no ref is exposed, set a distinctive `aria-label` on the input, `grep` for
the ref, `upload`. Then confirm the FILENAME inside the right group in the
page text (or `div[aria-labelledby="upload-label-resume"]` for the resume):
Greenhouse swaps the input for a "Remove file" button on success, and
`input.files` reads empty afterwards (Obstacle 18).

### Obstacle 18 — an attached resume cannot be size-checked on the page

**Symptom:** a MyGreenhouse-prefilled form arrives with Resume/CV already
populated and a plausible filename. Looks done. But a prefilled attachment
renders as a filename plus a `Remove file` button with **no
`input[type=file]` behind it**, no URL, and no byte count anywhere in the DOM.
A forged 402-byte file with the same name would render identically.

The same holds after your own upload: Greenhouse empties the input once it
accepts the file, so `input.files` is `[]` and `form_dump` shows only the
file name.

**Fix:** never trust a prefill. Remove it and re-upload from disk:

```js
const g = document.querySelector('div[aria-labelledby="upload-label-resume"]');
g.querySelector('button[aria-label="Remove file"]')
 .setAttribute('aria-label', 'REMOVE RESUME ATTACHMENT');   // then grep + act click
```

Removing it reveals the real `Attach` controls. Upload the row's `resume_pdf`
to the second `Attach` (Obstacle 17). The size check is `stat -f%z
<resume_pdf>` on the source file, run bare **before** the upload; the
strongest post-upload confirmation the portal offers is the filename inside
the Resume/CV group.

### Obstacle 19 — a sponsorship question labelled "now OR in the future" whose OPTIONS split the two

**Symptom:** the label is the familiar combined one —

> *"Will you now or in the future require company sponsorship to retain or
> extend your work authorization in the country where the job is located?"*

— but the options are:

1. `Yes, I will require immigration sponsorship **now** to legally work...`
2. `Yes, I will require immigration sponsorship **in the future** to legally work...`
3. `No, I do not and will not require immigration sponsorship...`

**Fix:** answer from `work_authorization.<work_country>`, not from the label:
option 1 if `require_sponsorship_now` is true; option 2 if only
`require_sponsorship_future` is true; option 3 only if both are false. A
flat Yes/No that collapses both takes `collapsed_now_or_future`. This is not
the combined authorization-and-sponsorship dropdown (WARNING above); the
authorization question is separate and answered normally.

Variants: "I do not require sponsorship right now, but will at some point in
the future" is option 2 in other words; "I require sponsorship ... at this
time" is option 1. If `form_lint` BLOCKs the accurate option (it once read the
"future" option as No), park with the `form_lint` reason; never pick an
inaccurate option to satisfy the check.

### Obstacle 20 — react-select can be driven by type-then-Enter, with care

Obstacle 3 says a react-select menu needs a trusted `act` click to open. Once
it is open you do not have to snapshot the menu and click an option ref, which
is expensive on lists like a 74-entry Discipline dropdown.

**Fix:** `act click` the combobox (opens the menu), then `act type` enough of
the option label to filter to exactly one row, then `act press` Enter. Read
the control's text back afterwards.

Cautions:
- **If no option is highlighted, Enter SUBMITS THE FORM.** Once, typing a
  degree level then `press Enter` selected nothing and the keypress fell
  through to the `<form>`; client-side validation stopped it only because
  other fields were still empty. On a complete form that Enter sends the
  application unreviewed. **Prefer clicking the option ref** (`grep` for
  `option "` after typing); if you must use Enter, first confirm
  `aria-activedescendant` is set on the combobox.
- **Verify the filter narrowed to one row.** Enter takes whichever option is
  first. "Male" is a substring of "Female", so typing one and pressing Enter
  can select the other; a broad ethnicity label is a substring of the narrower options
  listed with it (the same near-miss as ashby.md's race checkboxes). Click the
  exact ref.
- Type enough to be unique: `Yes` alone works on a two-option list, but
  `Yes, I am currently legally` is needed where both options begin with `Yes`.

### Obstacle 21 — the `my.greenhouse.io/jobs/<board>/<id>` rewrite no longer renders a form

**Symptom:** the rewritten URL loads, keeps its address in the bar, and
renders the generic **"Browse jobs"** listing. No `<dialog>`, no form, no
error. Easy to misread as a slow render and burn calls waiting for a dialog
that never arrives. Every board checked behaved the same, including one that
had accepted an application through this exact route two days earlier.

**It is not a login failure.** `my.greenhouse.io/applications` loads normally
and a deep link to one specific application resolves; only the *jobs* deep
link is broken. MyGreenhouse's own job search indexes only boards that opt
into its marketplace, so queued reqs are generally not findable that way.

**Fix: use the public form, with the URL unchanged.**
`job-boards.greenhouse.io/<board>/jobs/<id>` (or the embed URL, Obstacle 46)
renders the complete form: First Name, Last Name, Email, Resume/CV and a live
"Submit application" button. Its email field is empty and enabled, so submit
may demand the emailed code; read it from Gmail (Obstacle 1). Company career
sites (Roblox, Coinbase and Stripe, for example) embed this same form in an
iframe (`job-boards.greenhouse.io/embed/job_app?for=<board>&...`), so opening
the embed URL directly is the same form without the wrapper.

If a working my.greenhouse.io jobs URL pattern turns up, verify it by hand on
several boards before changing the recipe.

### Obstacle 22 — MyGreenhouse autofill: when it fires, what it writes, what it gets wrong

When the browser is signed in to MyGreenhouse, the first interaction with the
form fills it from the stored MyGreenhouse profile. A flash banner appears (a
`generic [cursor=pointer]` node at the top of the snapshot; it is the banner,
not a dialog). On embed forms in a session that is not signed in, it does not
fire at all: fill everything by hand and do not wait for it.

**Trigger:** the first keystroke into any text field, a bare click on First
Name once a resume is attached, or picking the phone Country. Treat any first
interaction as the trigger.

**What it fills:** name, preferred name, email, phone and phone Country,
LinkedIn (often as a `www.` URL), Location (City), School, Degree (not
always), Discipline, education start and end dates, the standard EEO block
(it also adds a conditional Race combobox, which shifts refs), on some boards
employment history, and it can attach the stored resume. It does not fill
Website, GitHub, address, custom questions, or company-specific demographic
blocks.

**What it gets wrong (read back every value, every time):**
- **Resume:** it can attach the stored resume over, or instead of, the row's
  `resume_pdf`. Upload the row's resume FIRST, before any keystroke; uploaded
  first, the file survived the autofill. If the stored one landed, Remove file
  and re-upload (Obstacle 18).
- **Education end date:** it writes the stored date, which is wrong for any
  row whose `expected_graduation` differs (internship rows especially). Fix
  the year with the native setter on the year spinbutton (Obstacle 6) and the
  month in its combobox; read both back. Left alone, the form and the attached
  resume disagree.
- **Discipline:** it writes whatever the stored profile holds; correct it per
  Obstacle 24.
- **Employment history** (some boards, e.g. Coinbase): it can mark a past job
  as the current role. Correct it from the resume dates and
  `preferences.current_company`.
- **Fields it already filled:** `act fill` or `act type` into them APPENDS
  (doubled first name, doubled email, doubled LinkedIn URL), the same shape as
  lever.md Obstacle 9. Let the autofill do the typing and correct only what is
  wrong, with the native setter or `clear: true`. A contaminated form is
  cheaper to reload than to repair.
- **School:** never retype an autofilled School (Obstacle 7).

**It renumbers the education ids.** Before autofill the inputs are
`school--0`, `discipline--0`, `end-year--0`; afterwards `--1`. A native-setter
call on the old id throws `Illegal invocation` (the element is gone). Query
`[id*="discipline"]` / `[id*="end-year"]` fresh after the autofill, and take a
fresh `snapshot mode=interactive` before using refs (a stale Discipline ref
can report "covered by body").

### Obstacle 23 — `tab_groups` reports a different page id than the one you own

**Symptom:** `tabs new` returns page 94; `tab_groups create pages:[94]`
answers "pages: 68, 93". `tabs list` then shows 94 under "Your tabs" and a
title-less 93 with the pre-redirect URL under "User's tabs". Every agent's
group shows the same off-by-one pattern.

**Fix:** it is an alias of your own tab, not one of the user's. Do not "fix"
it by ungrouping 93 (that ungroups your own tab); pass your own id and trust
the group. Read-only evaluates against the alias hit the same page.

### Obstacle 24 — the Discipline list varies per board

Lists differ by board: 72 to 80 entries, different names (some offer one broad
computing entry instead of several), and many lack common majors entirely.

**Rule:** pick `education.major` (or `education.major_second`) when the list
offers it. Otherwise take the first entry of
`education.field_of_study_fallbacks` that the list offers. `Other` only when
nothing in the fallbacks fits; never a discipline that is not the candidate's.
Leave it blank only where it is optional and nothing fits.

**Mechanics:**
- Some Discipline react-selects list their options only when you click the
  combobox itself; typing into it or using the flyout toggle shows an empty
  listbox.
- Typing a name that is not on the list ("No options") leaves the search text
  in place, and the next typed text appends to it. `Control+a` / `Meta+a` do
  not select the search text, and Backspace removes one character. Clear it
  with `fill` of an empty string (or the native setter with `''` plus an
  `input` event); the full option list renders and you can grep for the
  option ref.
- After an autofill, closing the menu with **Toggle flyout** after a
  non-matching search restores the autofilled value. Click **Clear
  selections** first (trusted click), then close with Toggle flyout. Clicking
  another field fails while the open menu covers it.
- A custom "Undergrad Discipline(s)" checkbox list may carry options the
  standard list lacks; check it before falling back.

### Obstacle 25 — questions that park, and posting text that makes a row ineligible

Read the form's labels and the posting's requirements before filling; most of
these are visible in the API pre-screen (Obstacle 46). Boards often share one
form across reqs, so one park reason covers every req on that board.

**Park** (quote the exact question; a profile key or an approved answer would
unblock it):

| Class | Examples |
|---|---|
| Preferences, rankings, picks | ranked "type of engineering work", "up to 3 engineering orgs", location rankings, team preference, "three factors that matter most when choosing an employer", "which statement best describes you", "top-preference" exclusivity pledges |
| Self-ratings and experience self-reports | 0-5 skill ratings, Likert statements, "years of experience in X", tier picks on "built production-grade APIs" or "production observability", "which AI tools do you use for coding" |
| Knockout Yes/No the profile cannot support | "at least 2 years of production experience in ...", "Do you have a 4-year degree in ..." while still enrolled (Yes is false, No is a knockout) |
| Hard experience minimums in the posting | "3+ years", "2-5 years of professional experience" under Requirements. "or equivalent" and Preferred-only lines are soft. A scorer note of "no experience requirement" often came from a truncated description: read the requirements section and the screening questions yourself |
| Attestations and legal statements with no profile key | conflicts of interest (relatives, outside business, >5% holdings, IP to retain), relationships with government officials or state-owned enterprises, auditor-independence, the deemed-export rule, "Are you a United States worker?", securities licenses and FINRA/SEC history, political contributions, "worked for a client of ours", AI responsible-use attestations that the materials "reflect my own work", arbitration agreements, interview-recording consents, marketing consents |
| Personal history and narratives | behavioural stories, "have you applied / interviewed here in the last N months", career-fair attendance, product-usage questions ("describe your experience with our platform"), trivia, phonetic name pronunciation |
| Compensation | a required salary, pay-rate, bonus or total-comp field, unless `preferences.salary_policy` covers it and the posting states a range (search all of `content`, including its tail) |
| Missing documents | a required cover letter or coding sample with no approved text (Obstacle 34), references, a native-language legal name |
| Timing mismatches | the posting's graduation window or "available within 30-60 days of applying" excludes the row's `expected_graduation` / `start_date`; a term during the school year on an internship row; a graduation dropdown with no option matching the row (Obstacle 31) |
| Logistics with no key | relocation at the candidate's own expense, commutable distance to a named office (answer from `identity`, never from `willing_to_relocate`), driver's license, on-call rotations, "days/times unavailable", eligibility to work in a country `work_authorization` has no block for |
| Degree level | the posting requires a Master's or PhD student |
| Work authorization with no accurate option | combined dropdowns (WARNING above); questions about authorization end dates, EAD details, time remaining |
| Required EEO question with no `demographics` value and no decline option | Obstacle 57 |

**Caps:** Coinbase allows 3 applications per candidate per 6 months; past
that, park the rest as a cap park without opening the form.

**Ineligible** (record `ineligible` in both places and quote the sentence):
- The posting or form refuses sponsorship and `work_authorization.<CC>` needs
  it: "unable to sponsor", "No sponsorship is available for this position",
  "We are not able to facilitate any type of sponsorship at this time",
  "must have work authorization that does not now or in the future require
  sponsorship", "immigration sponsorship is not offered for this specific
  opening", or a form that says a sponsorship Yes is screened out.
- Citizenship, U.S.-person status or a clearance is required and the profile
  does not have it: an ITAR sentence requiring "a U.S. citizen, lawful
  permanent resident ... protected individual", "Active TS/SCI", "Ability to
  obtain a DoD Security Clearance", "U.S. Person who can obtain and maintain a
  Security Clearance".
- A residency requirement the candidate does not meet.

`ineligible` is permanent in `attempts.py` (unparking lifts only a park), so
the sentence must be an unconditional bar. **Not a bar:**
- An ITAR or export-control sentence that ends "or be eligible to obtain the
  required authorizations from the U.S. Department of State" or "otherwise
  eligible for a federally issued export control license". Answer the form's
  own questions truthfully from the profile (the company decides); if the form
  needs a fact the profile lacks, park.
- Export-control notes that only "may limit consideration".
- Hedges such as "may not be able to employ ... or support future H-1B
  sponsorship".
- A "current clearance level" select on the form. Answer it from
  `security_clearance` and `citizen`; it is not a bar by itself.

### Obstacle 28 — questions that look like blockers but are answerable

- "authorized ... for any employer on a full-time, permanent basis without
  restriction?", "authorized to work without requiring sponsorship", "eligible
  to work ... without visa sponsorship?": answer from `authorized_any_employer`,
  and the separate sponsorship question from its own key.
- Combined dropdown option "authorized ... based on a valid work permit which
  needs to be sponsored by the company I work for": that is authorized AND
  requires sponsorship.
- Citizenship-status lists (citizen / LPR / protected individual / Other):
  `Other` when `citizen` and `permanent_resident` are both false.
- "If Yes, provide details" boxes that stay required after a No: Obstacle 40.
- "Who did you meet at the career fair?" with an `N/A` option: N/A, if the
  candidate did not attend.
- Combined "non-compete / non-disclosure / confidentiality agreement" selects:
  `background.non_compete` (and any NDA key the profile has).
- "How did you hear" lists with no `Other` and no match for
  `how_did_you_hear`: the company's own website / careers option is true when
  that is where the candidate found it. Some lists use a curly apostrophe
  ("<Company>’s Career Site"); match on a substring.
- A "How did you hear" multi-select can open a required detail box: pick the
  closest true channel and put `how_did_you_hear` in the box.
- A years-of-experience bucket whose lowest bucket ("0-3") is true for the
  candidate: answer it. A Yes/No "at least N years" is a knockout and parks.
- A sponsorship or authorization question rendered as a plain textbox: type
  the same value the select would take. Some forms ask it as free text ("If
  yes, please explain").
- "Do you live in <metro>?" / "reside in one of the fifty United States?":
  answer from `identity`. A remote-first role is not blocked by a No.
- "Have you worked for <Company> before?": `background.previously_employed_here`.
- SMS recruiting consent: `preferences.sms_opt_in` (forms state a No does not
  eliminate).

### Obstacle 29 — a form can ask the SAME question twice, and `grep` always returns the first one

**Symptom:** a campus form carries *"Do you currently have legal work
authorization in the country where this position is based?"* and *"Would you,
now or in the future, require immigration sponsorship for work
authorization?"* **twice each** — once in the general block and once in the
campus block. Answering by `grep pattern:'combobox "Do you currently have legal work'`
sets the first copy; the next call returns the same ref, so the second copy
stays `Select...` and submit fails with no visible error near it.

Coordinate clicks are not a fix: `click_at` on a recomputed rect landed on the
phone-country search and then on the GPA combobox, because picking an option
in a react-select shifts every later element.

**Fix:** temporarily blank the label of the copy you already answered, so
`grep` finds only the unanswered one, then restore it.

```js
window.__restore = [];
[...document.querySelectorAll('[role="combobox"]')].forEach(c => {
  const ctrl = c.closest('div[class*="control"]');
  const v = ctrl ? ctrl.innerText.replace(/\s+/g,' ').trim() : '';
  let n = c, lab = null;
  for (let d=0; d<6 && n; d++){ n = n.parentElement; if(!n) break;
    lab = n.querySelector('label'); if (lab && lab.textContent.trim()) break; }
  if (lab && /legal work authorization/.test(lab.textContent) && v && v !== 'Select...') {
    window.__restore.push([lab, lab.textContent]);
    lab.textContent = 'ZZDONE';
  }
});
// grep + click as usual, then:
(window.__restore||[]).forEach(([l,t]) => { l.textContent = t; });
```

Always finish with a sweep for `Select...` on required comboboxes (Obstacle
0); on that form it was the only thing that revealed the unanswered copies.

### Obstacle 30 — an ordered list of candidate options will happily pick a FALSE one

**Symptom:** a helper that takes candidate labels in preference order —
`["Company Website","<Company> Website","Career Fair","Other"]` — and selects
the first that exists picked **"Career Fair"** for *"How did you hear about
this internship?"*. The candidate had never been to that company's career
fair. Caught only by reading the value back before submit.

**Fix:** every candidate in such a list must be independently true. Never
include a "close enough" fallback that asserts something different from the
ones above it. Where nothing in the list is true, the fallback is `Other` or a
park, never the nearest-sounding option.

### Obstacle 31 — education and date fields

- **A date field that states its own convention** ("Choose a day within the
  correct month/year — the 1st of the month is the safest default") makes the
  1st the form's instructed answer, not a guessed day. Contrast ashby.md's
  date pickers, where an exact day the profile does not hold parks.
- **Graduation dropdowns without the row's month** (e.g. a neighbouring month,
  December, Other): `Other` is truthful and keeps the form consistent with
  the resume; a neighbouring month contradicts it, and a form/resume
  disagreement on graduation parks (AGENT-RULES). No matching option and no
  `Other` parks.
- **Graduation selects that list only past ranges** ("2023-2026 / 2020-2022 /
  Before 2020", "what year did you graduate from your most recent degree")
  have no option for a candidate still enrolled: park. A stale form whose list
  stops before the row's date: park.
- **Term-only graduation choices** (Fall / Spring of a year): map the month in
  `expected_graduation` to the school's term; if the mapping is not clear,
  park.
- **GPA:** bucket edges differ per form, so read them. A GPA that looks like a
  text box can be a react-select bucket list: the native setter only writes
  search text, which filters the list to nothing; clear it and click the
  bucket. Some forms want the scale (`<gpa>/4.0`) or have a separate scale
  field.
- **"Highest level of education completed / obtained"** with no in-progress
  option: when `education.currently_enrolled` is true, never claim the
  unfinished degree. Pick "Some College, No Degree" or the list's equivalent;
  where the list offers only completed degrees, `Other`; in a free-text box,
  state the completed level and the degree in progress.
- **Education start date:** take it from the resume; do not infer it from the
  graduation year.

### Obstacle 32 — closed postings

A closed posting never shows a form. Check `location.href` right after load
and park as "posting closed" without filling:
- `job-boards.greenhouse.io/<board>/jobs/<id>` redirects to the board with
  `?error=true`: the generic "Current openings" list, sometimes with "The job
  you are looking for is no longer open.", often with no error text at all.
- The embed URL redirects to `/embed/job_board?for=<board>&error=true`.
- Some company boards redirect to the company's own careers index (e.g.
  `cloudflare.com/careers/jobs/`).
- The boards API returns 404 for the job.

A wrong board token also lands on an error board (Obstacle 46), so confirm
the token before calling a posting closed.

### Obstacle 33 — BrowserOS neo quirks on these forms

- **Hangs under several concurrent workers.** `act` clicks that open a large
  react-select (Discipline, phone Country) hung for 6 to 18 minutes, as did
  an occasional plain `evaluate` or `run`. The click usually lands; the hang
  seems to be the post-click diff. For phone Country, click the combobox,
  type the country name and click the single option (Obstacle 43). For other
  selects, the field's own **Toggle flyout** button opened the menu after the
  combobox click timed out.
- **Granular `snapshot`, `grep over=ax` and `read` can return only counts**
  (`contentLength`, `count`) and no text or refs, for a whole run. Workaround:
  `run` with `browser.page(<id>).snapshot({mode:'interactive'})` returns the
  full `refs` array and the text tree; after opening a combobox,
  `s.refs.filter(r => r.role === 'option')` lists its options; click the ref
  with `act`. A tool fault is not a form problem: do not guess refs. If
  nothing works, re-open the tab or restart neo (overnight-agent.md, "Using
  BrowserOS neo"), and say so in the final notes; a park for a tool fault puts
  a fillable job on the park cooldown.
- **Argument names:** `act` takes `kind` (not `action`); `type` takes `text`,
  `fill` takes `value` (or `fields[]`); `upload` takes `page`, `ref`, `file`;
  `wait` takes `for` and `timeout` (not `ms`). In `evaluate`, `code` runs a
  statement and `func` takes an arrow function: use `func` for anything that
  returns a value (a bare IIFE passed as `code` returned `undefined`). Every
  call takes `agentName` and `session` (not `session_id`); `navigate` without
  `session` can mint a new session. Tools carry the `mcp__browseros-neo__`
  prefix. Do not batch a guessed tool name with a real call.
- **Tabs and groups:** a `tabs new` that times out can still open the tab but
  register it as the user's; leave it alone and open another. `tabs new`
  lands in a fresh group, so retitle it with `tab_groups update`.
  `tab_groups create` can return `color: grey` even when another colour was
  passed; follow it with `tab_groups update` and the colour. `update` with a
  new `title` renames the group in place. Closing a duplicate tab can close
  both copies, and tab ids change: re-list before using any id, and never open
  the same URL twice. After navigating a reused tab, the group's page listing
  can drop it; re-run `tabs action=list` before the next `tab_groups update`.
  Page-id aliases: Obstacle 23.
- **Parking an opened form:** open a fresh tab for the next job and leave the
  parked page open where you stopped. Reusing the tab loses the parked page.

### Obstacle 34 — required uploads hide in group titles; cover letters

- **Screen the upload groups, not just the labels.** "Cover Letter\*" and
  "Application Requirement: Write a program in C++ ... attach as .txt\*" live
  in the upload `[role=group]` titles, and a label-only scan misses them. Read
  each `[role=group]`'s first line alongside the labels.
- **A required cover letter** can be filled through "Enter manually", which
  creates a textarea with id `cover_letter_text`. Use only approved text from
  `free_text_answers.md` (Obstacle 13); otherwise park. A required coding
  sample parks.
- **A required "Additional Information" textarea** with no approved answer
  parks; do not pad it. An optional free-text question with no sourced answer
  stays blank.

### Obstacle 37 — "There was an error processing your application. Please try again." is a real, retryable failure

**Symptom:** submit clicked, button disabled, then the page reloaded the form
with every value still in place and a banner reading *"There was an error
processing your application. Please try again."* The URL did **not** change
to `/confirmation`.

This is not the Obstacle 12 hazard and not an `uncertain`: the page states
positively that the application was **not** processed, and the form is still
on screen with its data.

**Fix:** re-read the whole form (all values survived), then click submit
**once** more. The retry redirected to `/confirmation` with *"Thank you for
applying... We have received your application for the position."* Record it
as one submission.

**Do not retry a second time.** If the error repeats, that is two failed
routes to one side effect and the job parks. The trade-off: if the first
attempt had in fact registered server-side, the retry would double-apply. That
is accepted only because the banner is an explicit statement of failure and
the page itself says "Please try again".

### Obstacle 39 — the invisible reCAPTCHA badge is not a challenge

An `iframe[title=reCAPTCHA]` measuring **256×60** (the badge) is injected
after the first interaction, or flashes in the snapshot on submit. It is the
invisible kind: the button disables, then the page moves to `/confirmation`.
Do not interact with it, and do not park on it. Wait about three seconds and
read `body.innerText`. Park only if a visible challenge renders after the
click (AGENT-RULES).

### Obstacle 40 — "If yes, please describe" boxes required after a No

A conditional textarea under a Yes/No ("If yes, please describe...", "If you
answered Yes to either question above, please explain", "If Yes, provide
details") can stay **required** when the answer is No. Fill a truthful "Not
applicable. I answered No above." (or `N/A` where the box itself says so).
The invalid flag can stay stale after fill and blur; the submit click
revalidates and goes through. A `form_dump` taken before the click may still
show it invalid.

### Obstacle 43 — phone Country, Location (City) and state comboboxes

- **Phone Country:** click the combobox, `type` the country name (e.g.
  "United States"), click the single option (e.g. `option "United States +1"`).
  A pick from the long list by clicking often does not register: the combobox
  stays empty and no "Clear selections" button appears. Check it set, then
  click the Phone box and `type` `identity.phone_digits`. The tel input
  reformats the number, so `act fill` can report "did not retain" while the
  value is right; read it back. `form_dump` then shows Country as `+1` plus a
  second, empty "Search" combobox: that is the country search box, not a
  missing answer. An optional phone Country can stay blank when nothing on the
  form requires it.
- **Location (City):** click the combobox, type `identity.location_city`,
  click the "City, State, Country" option. A "Clear selections" button next to
  it once set is normal; do not click it.
- **State comboboxes can use 2-letter codes.** Typing the full state name
  gives "No options"; clear the search text with the native setter and type
  the code. `Control+a` then Backspace does not clear a react-select.
- **Multi-selects (e.g. relocation regions) close after each pick** and can
  drop the choice. Reopen, `grep` for `option "`, click again for every value,
  and read the control back.

### Obstacle 46 — open the embed URL; pre-screen over the boards API

**Embed URL.** `https://job-boards.greenhouse.io/embed/job_app?for=<board>&token=<id>`
skips the job description and the iframe wrapper, and its refs are stable.
For a board on `job-boards.eu.greenhouse.io`, use
`https://job-boards.eu.greenhouse.io/embed/job_app?for=<board>&token=<id>`;
the non-EU host loads a form, but not the board's own.

**Board and id come from `apply_url`, not `job_id`.** Rows from aggregators
carry job ids like `simplify::…`, `speedyapply::…`, `indeed::…` or
`zshah::greenhouse:…`, while `apply_url` holds the real board path. The board
is the first path segment (some boards are 16-character hex ids
rather than names); the id comes from `(?:jobs/|token=|gh_jid=)(\d+)`.
`apply_url` shapes include `boards.greenhouse.io/<board>/jobs/<id>?gh_jid=<id>`
and `boards.greenhouse.io/embed/job_app?token=<id>`. A board token guessed
from the company name redirects to an error board.

**Pre-screen.** `curl -s "https://boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>?questions=true"`
returns the posting (`content`, HTML-escaped) and `questions` (label,
`required`, fields with their options). A small script that strips the HTML
from `content` and prints each question with its required flag and options
settles most rows with no browser time. Print the **tail** of `content` too:
pay ranges can sit past the 6,000th character. Use literal URLs, or a Python
script with literal board/id pairs: zsh does not word-split
`for p in "board id"; set -- $p`, so `curl` gets an empty URL and returns 000.

**When Bash has no network** (`curl` exits 6 or returns 000), do not reach
for the sandbox override. Open a tab on any
`boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>?questions=true` URL and
run one `evaluate` `func` that `fetch`es each row (the API sends permissive
CORS headers). Decode `content` through a `textarea` (`innerHTML`, then
`.value`) before reading it. An in-page `fetch` from the job page itself is
blocked by CSP. Some apply pages carry no posting body at all; the API is the
only place to read the requirements.

**The API is not the whole form.** It can omit fields the form marks
required: Location (City), or a whole Education block (School, Degree,
Discipline, start and end month and year). Check the form before submit.
Conversely, the screening questions are where years requirements often
appear: read `questions`, not only `content`, and never rely on the scorer's
`score_reason`.

### Obstacle 53 — record-keeping mechanics

- **Park and claim together.** Record a park or ineligible job with both
  `attempts.record_attempt(...)` and the claims CLI (the worker prompt gives
  the exact commands). A `python -c "..."` one-liner breaks on any apostrophe
  in the reason, and an `&&`-chained claim then never runs. Keep reasons free
  of single quotes, or pass the reason via `sys.argv`
  (`python -c "..." "$REASON"`), or use one helper script that takes job id,
  company, title, url and reason as argv. Confirm the claims CLI printed
  `claim recorded`.
- A helper script run from outside the repo needs `PYTHONPATH=<repo root>`
  for `from jobbot import attempts`. The claims CLI runs fine via `-m` from
  the repo root; `attempts.blocked_keys()` lists `jid::<job_id>`.
- **Hooks.** The Bash hook refuses any command whose text names the ledger
  file (`sent.jsonl`), reads included; leave it out of your commands, the
  slice is already deduped. It also refuses a command that names the resume
  path alongside a write (`cp`, a redirect): run `stat -f%z <resume_pdf>` bare,
  in its own call, and keep PDF copies and answer writes in separate calls.
- **The `pdf` tool writes to `~/.browseros/tool-output/pdf-*.pdf`**, not to a
  path you choose. `cp` it to `out/applications/pdfs/<company>-<job_id>.pdf`.
  A job id containing `::` keeps it in the PDF, answers and confirmation file
  names (`<company>-speedyapply::<hash>.pdf`); the tailored resume directory
  uses a single underscore instead (`speedyapply_<hash>`). A company name with
  a symbol (®) keeps the plain name in the claim.
- **The `screenshot` tool returns the image inline and writes no file.** There
  is no screenshot path to record; the evidence is the confirmation URL and
  the saved `body.innerText`. Never fake a screenshot file.
- **`form_dump.js`** is passed whole, unchanged, as `func`. It can be re-run on
  a filled page after a context loss (the page keeps its values until Submit),
  and the `pdf` copy in `tool-output` survives too. Take the PDF and the dump
  after the last dropdown; if a conditional field appeared later, redo both.
- **Read-back:** walk `form input:not([type=file]):not([type=hidden])`; for a
  `role=combobox` read `e.closest('[class*=control]').innerText`, for
  checkboxes `.checked`. `.value` is useless on comboboxes. A `single-value`
  sweep can miss a react-select value; confirm with `form_dump` before
  treating a combobox as unset. A `form_dump` showing Resume/CV empty means the
  resume is not attached: do not submit.
- **Claims are append-only.** A mistaken park stands; the row needs a re-run.
- **Duplicates.** One role can be posted on two boards (a recruiter's
  job-wrapping board and the company's own) or under several req ids. A park
  on one does not carry to the others (check `blocked_keys()` by job id), and
  applying through both is a duplicate application to one employer. The
  requisition's company name can differ from the blocked-key name; check by
  hand.
- **A row whose profile contradicts the posting** (a full-time new-grad
  posting tagged `internship`) cannot be answered consistently: park and quote
  the mismatch.

### Obstacle 57 — EEO and demographic blocks

- **The standard Greenhouse EEO block** (gender, Hispanic/Latino, race,
  veteran, disability) takes `demographics.*`. The Race combobox appears only
  after Hispanic/Latino is answered No; re-enumerate after that answer, and
  if the PDF and dump were already saved, save both again.
- **Company-specific blocks** ("U.S. Standard Demographic Questions", the
  company's own race list, gender identity with cisgender / transgender
  options, sexual orientation, pronouns, a demographic-consent checkbox) are
  separate from the standard block, are not autofilled, and must be filled by
  hand from `demographics.*`.
- **Map wording, never infer.** The list may say "Man" / "Woman" where the
  profile says "Male" / "Female", or "Heterosexual" for "Straight"; veteran wording varies ("I am not a
  protected veteran", "I do not fall into one of the above categories of
  protected veteran", "No, I am not a veteran or active member"). Where the
  form splits a category more finely than the profile value (one broad
  category into several regional sub-options), pick only an option the profile names exactly,
  otherwise the decline option. Pronouns come from `demographics.pronouns`.
- **Some boards make every EEO field required.** Where the profile says
  decline or has no value, take the decline option ("I don't wish to
  answer"). Required with no decline option and no profile value: park.
- A demographic-consent checkbox can be `required` in `form_dump` although
  the snapshot omits the flag; tick it only where the profile's demographics
  answers are being given. Optional data-retention consents stay unchecked.
- Click exact option refs here; typed text plus Enter picks near-misses
  (Obstacle 20).

### Obstacle 60 — uploads that stall, and the wrong file with the right name

- **A resume upload can sit at `progressbar` 0% forever:** the Resume/CV group
  shows only a progressbar div, no filename and no Attach buttons, and
  uploading to the "next" Attach ref then lands in Cover Letter. Remove any
  stray file, reload the URL, re-snapshot, and upload to the second Attach
  inside the Resume/CV group before touching any other field (the reload
  clears them). Then check the filename text appears.
- **Tailored builds share the base file's name**, so the form shows the same
  filename for the base and the tailored resume and a wrong upload is
  invisible in `form_dump`. Read `resume_pdf` from the slice row before the
  first upload. If the wrong file went in, upload again on the same Attach
  ref; it replaces the file and one "Remove file" button remains.

### Obstacle 62 — reading the confirmation

- Read `location.href` and `body.innerText` in a **separate** call after the
  click. An `evaluate` that sleeps and then reads can fail with "Inspected
  target navigated or closed", and the first read right after Submit can still
  show the form. Wait about three seconds and re-read before recording the
  claim.
- `wait for=text "Thank you for applying"` timed out at 10s while the page had
  already moved to `/confirmation`, and it can also report text that is not
  there. Never trust its result either way.
- Confirmation URLs: `/confirmation` and
  `/embed/job_app/confirmation?for=<board>&token=<id>`. Texts seen: "Thank you
  for applying.", "Your application has been received", "We have received
  your application for the position." Some confirmations omit "received" but
  land on `/confirmation`; the URL plus a thank-you line is the evidence.
