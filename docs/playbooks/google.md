# Google careers (google.com/about/careers/applications)

**Status: mapped by hand through the Review page; runs as a hand-off.**
Mapped on a BS/MS internship posting (a first pass hit a PhD-only posting,
Obstacle 1). Every field below was seen on the live form. Inferred or
unverified parts are marked **(inferred)** or **(unverified)**.

> **Read Limits first.** Google allows **three submitted applications per
> rolling 30 days**, and a submitted application **cannot be withdrawn or
> edited**. Picking the wrong three costs a month.

> **Hand-off portal** (`jobbot/big_names.json` `handoff`; see "Mode" at the
> end). The worker fills and verifies up to the Review page, saves the PDF,
> records `HANDOFF:` and leaves the tab open. The profile attestation, the
> privacy consent and the final pick among the three slots are the
> candidate's. A worker never ticks those boxes and never clicks `Apply`.

Values below are given as profile keys (`answers.yml`, the slice row,
`search.yml`). Never copy values into this file. A key the candidate's profile
does not have, or holds as `~`, means unknown: park (AGENT-RULES).

## URL shapes

| What | Shape |
|---|---|
| Posting | `https://www.google.com/about/careers/applications/jobs/results/<numeric_id>` (a `-<slug>` suffix is optional) |
| Apply link (the posting's "Apply" `<a>`, aria-label `Apply`, no text) | `https://www.google.com/about/careers/applications/apply?jobId=<opaque token>&loc=US&title=<...>` |
| Draft created by Apply | `https://www.google.com/about/careers/applications/apply/<draft-uuid>/<step>` |
| Steps | `/form` = 1 Careers profile · `/role` = 2 Role Information · `/vsi` = 3 Voluntary self-identification · `/review` = 4 Review & apply |
| Applications dashboard | `https://www.google.com/about/careers/applications/dashboard` (also the "Your career" menu item). `/your-applications` is a 404 |

Clicking Apply **creates a draft immediately**. It appears under Draft on the
dashboard and opens step 2 when a Careers profile already exists. With no
profile yet it should open step 1 to create one **(inferred)**; saving a
profile needs the candidate's attestation (Obstacle 5).

`jobbot/portals.py` maps `google.com` and `careers.google.com` to
`portal=google`.

---

## Sign-in

- Apply needs a Google Account: the one for `identity.email`. The header
  button reads `Google Account: <name> (<email>)`. Check that label before
  starting; if it shows any other account, park. Google's help says
  applications are tied to the account you use, and asks you not to switch
  accounts mid-application.
- No re-auth prompt, CAPTCHA or SMS appeared during mapping.
- This is the candidate's own Google SSO identity, not an ATS account the
  agent created. **Do not** run `jobbot.accounts new` or `record` for Google.
  There is no password to store. Creating a Google Account is not part of
  this flow: if the browser has none for `identity.email`, park.

---

## Choosing which postings get the slots (worker rule)

Three slots per rolling 30 days makes Google a **selection** problem before
it is a form problem. This overrides AGENT-RULES' "apply to every qualifying
role" for Google, because the portal itself enforces the cap.

1. Collect every Google row in the slice.
2. Drop any row whose posting fails a minimum qualification the candidate
   does not meet: a PhD or Master's the resume does not show, "N years of
   industry experience" it does not have, and so on. Read the posting's own
   text, not the source feed's title (Obstacle 1).
3. Count the slots already used: `Submitted` entries on the dashboard (and
   any in `Archive`) dated in the last 30 days, plus Google rows in
   `sent.jsonl` from the last 30 days. Free slots = 3 − used.
4. Rank the remaining rows by queue score. Prepare only the top *free-slots*
   rows. Park the rest with reason `portal quota`, naming the date the oldest
   slot frees up (its submission date + 30 days).
5. Some postings, internships especially, state a hard deadline ("Please
   complete your application before <date>"). If the score difference is
   small, a row whose deadline falls before the next free slot outranks one
   that will still be open.

The candidate makes the final pick among the prepared rows: they decide
which hand-offs to submit.

---

## Recipe

0. **Identity and cap check.** The header shows `identity.email`. Dashboard
   → `Submitted (N)` with dates. Then apply the slot rule above.
1. **Check the Careers profile before clicking any `Apply`** (Obstacle 9).
   Open it from an existing draft's `/form` URL, or "View your Careers
   Profile" on the dashboard. **The profile is global and holds ONE
   résumé**; every Google application sends it. Compare it against the table
   below:
   - **Résumé file name** must be the row's `resume_pdf`. Because the profile
     holds one résumé, a row whose `resume_pdf` differs (another application
     profile's resume, or another job's keyword-tailored build) means
     re-uploading and re-saving the profile (Obstacle 8).
   - If the profile is right, go on without editing.
   - If anything is wrong, **park** with reason `Google profile stale: the
     candidate must save it`, and park the run's other Google rows without
     opening them. Saving needs the certify tick (Obstacle 5). Never continue
     to Review on a stale profile: the review page shows the stale résumé,
     and that is what Google would receive.
   - Editing procedure, for the candidate's save: click `Edit profile` →
     `Remove resume` → `Upload résumé, PDF or DOCX, 2MB or less` → menu
     `My computer`. Upload through the input-capture trick (Obstacle 3), and
     check `files[0].size` equals `stat -f%z <resume_pdf>`. Repair everything
     the parser overwrote (Obstacle 4). Then the certify box and `Submit
     profile & continue`, which saves the profile (it does not submit an
     application), are the candidate's. A worker that made corrections leaves
     that tab open with certify unticked and lists what it changed in the
     park note.
2. Open the posting in your own tab and read its H2 title and "Minimum
   qualifications". Click the `Apply` link. It has `aria-label="Apply"` and no
   text, and it lands on the new draft at `/role`.
3. **Step 2 — Role Information (`/role`).** It varies by posting:
   - `Preferred Location` (combobox, required, one choice; its options start
     with "Location option unspecified."). The first entry of
     `preferences.preferred_locations` (ranked) that the list offers, a
     listed office in that metro counting as a match. If none is listed: the
     first location in the row's `work_country` when
     `preferences.willing_to_relocate` is true, else park. The choice shows
     on the review page, where the candidate sees it before submitting.
   - `Which additional location(s) are you open to working out of?`: a
     multi-select listbox. Each click toggles `[selected]`, and the preferred
     location disappears from this list once chosen. With
     `willing_to_relocate` true, click every remaining location in the row's
     `work_country`; otherwise only those matching `preferred_locations`.
   - `Minimum qualifications` (on **some** postings only): one Yes / No /
     Not sure radio group per qualification, quoting the posting. Answer each
     truthfully from the résumé. If any honest answer is No (or "Not sure"),
     park the row instead of spending a slot.
   - `Are you legally eligible to work in the country of employment?` →
     `work_authorization.<work_country>.authorized_to_work`.
   - `Do you currently need, or will you someday require, Google to sponsor
     work authorization ...?` → `work_authorization.<work_country>.collapsed_now_or_future`
     (one question for now and the future).
   - `Next` saves and advances. The stepper refuses to leave step 2 while any
     required answer is missing ("Missing response to a required question").
4. **Step 3 — Voluntary self-identification (`/vsi`).** The review page may
   say "Completed" from an earlier application, but **every radio starts
   empty on each new application**, and `Next` stays disabled until they are
   set. From `answers.yml` `demographics`:
   - Gender radio → `gender`.
   - Race / ethnic group: a **listbox** (`Race/Ethnic group`), not
     checkboxes. Click each `option` that `ethnicity` and
     `hispanic_or_latino` name, so it shows `[selected]`; nothing else.
   - Veteran radio → `veteran_status`.
   - Disability radio → `disability_status`.
   - Where the profile declines, pick the form's decline option; if a
     question has none, park.
5. **Step 4 — Review & apply (`/review`).** "Review your application ...
   You can't change your application for this job after you click Submit
   ... this application has been saved as a draft under Applications." It
   lists the Careers profile (Resume, Legal name, Address, Emails, Phone,
   Website, Education, Work experience, Alphabet experience, Skills), then
   "Voluntary self-identification · Completed: 1 second ago", then Role
   information (Preferred location, Additional location(s), both work
   authorization answers).
   At the bottom is the consent checkbox: "I understand that the information
   I submit as part of my job application will be used in accordance with
   Google's applicant and candidate privacy policy. I consent to the
   processing of my information as described in that policy including that,
   in limited circumstances, Google may share my contact information with
   trusted third parties, to assist in certain phases of the hiring process
   (such as conducting background checks)." Then the buttons `Cancel`,
   `Back` and **`Apply`**.
   - **`Apply` is the final submit.** It stays `[disabled]` until the
     consent box is ticked. Both are the candidate's (Mode).
   - Read the Resume line: it must be the row's `resume_pdf` file name, not
     an older résumé.
6. **Hand off.** Save the PDF and the answers as the worker prompt says,
   leave this tab open on `/review`, and record the row `parked` with a
   reason starting `HANDOFF:`. Open a fresh tab for the next row.
7. **Confirmation** happens after the candidate clicks `Apply` (below).

### Canonical profile values (what step 1 should read)

| Field | Source |
|---|---|
| Résumé | the row's `resume_pdf` |
| First / Middle / Last | `identity.first_name` / `identity.middle_name` / `identity.last_name` |
| Address | `identity.address_line_1` (and `address_line_2`) |
| Country / City / State / Zip | `identity.location_country` / `location_city` / `location_state` / `postal_code` |
| Email (locked to the Google Account) | `identity.email`. Other addresses already on the profile are the candidate's; delete only a duplicate the parser adds |
| Phone | country picker, then `identity.phone_digits` |
| Website | `identity.website` |
| Attended university degree program? | Yes when `education.school` is set |
| School | `education.school`, in Google's typeahead spelling (search with it or one of `education.school_aliases`) |
| Degree | `education.degree` |
| Degree Status | options: blank, Graduated, Incomplete, Now attending. **Now attending** when `education.currently_enrolled`. There is no graduation-date field |
| Major / area of study | One box, so `education.field_of_study_single` (else `education.major`). The parser may write a combined value (both majors, comma-joined): replace it |
| Education Country / Region | the school's country, from the résumé (the parser blanks it) |
| Transcript | optional; not uploaded. Only a posting that requires one takes `search.yml` `documents.transcript_pdf` |
| Have you worked at Alphabet before? | `background.previously_employed_here` (check the résumé too) |
| Applying for your first job? | from the résumé |
| Work experience | the résumé's roles, with titles, dates and city/country as the résumé gives them, ordered by `preferences.experience_priority` when set. Mark a role current only where the résumé shows it ongoing (AGENT-RULES, current employer) |
| Skills | the parser's output with anything false removed (Obstacle 4) |
| Locations (profile) | the candidate's own choice; leave it |
| Personalize profile | the candidate's own choice; leave it |
| Privacy consent (profile) | accepted once by the candidate (checkbox then shows disabled and ticked) |
| Certify true and accurate | required to save the profile. The candidate's attestation; never a worker's (Obstacle 5) |

---

## Confirming a submission

- **Primary:** the dashboard's `Submitted (N)` goes up by one and the role
  appears under it with a status other than Draft. Google's help: "Once you
  complete your profile and begin an application, you will see the status
  of your application (Draft, Submitted, etc)". A Draft row is **not**
  evidence: Apply creates one before anything is filled in, and every
  hand-off is a Draft until the candidate clicks `Apply`.
- **Secondary (inferred, never observed):** a confirmation email to
  `identity.email`. The submission receipt's sender and subject are unknown;
  record them here the first time one arrives. Later decision emails come
  from a google.com recruiting address, subject "Following up on your recent
  application to Google".
- Decided applications seem to move to `Archive` **(inferred from one
  dashboard)**. A later check therefore has to look at Submitted and
  Archive.
- Whoever clicks `Apply` reads `body.innerText` afterwards. Never use
  `browser.wait(for:"text")`.

## Limits

- **Cap: three applications per rolling 30 days.** Google Careers Help,
  "Apply for a job"
  (https://support.google.com/googlecareers/answer/6095391?hl=en), Keep in
  mind: *"You can apply to up to three jobs within a rolling 30 day window."*
  The application form repeats it on step 1: *"You can submit up to three
  applications every 30 days."*
- **Cannot withdraw or edit after submit.** Same help page, "Troubleshooting:
  Edits after submitting an application": no edits to the application or its
  documents, no updates to work authorization or sponsorship, and no
  delete/close/withdraw. "You can only delete drafts of applications."
- **Re-applying to the same job:** "You must wait 90 days before re-applying
  for the same job."
- **Duplicates:** what Apply does on a job that already has a submission is
  not tested. Dedup against `sent.jsonl` and the dashboard first.
- **Drafts:** Apply creates a draft as soon as you click it. Drafts do not
  count against the cap **(inferred: the help text counts "apply"/"submit")**.
  Avoid creating drafts you will not hand off: check the profile and the
  posting first (Obstacle 9).
- **Résumé limit:** 2 MB, PDF or DOCX.

---

## Obstacles

### Obstacle 1 — A feed's title for a Google job ID can be a different, PhD-only role

**Symptom:** a queue row from a community feed said "Software Engineer Early
Career - Multiple Teams" (`degrees: ["PhD"]`, a dozen cities). The live page
for that id was "Software Engineer, Infrastructure, PhD, Early Career", whose
first minimum qualification is "PhD degree in Computer Science, a related
field, or equivalent practical experience."

**Fix:** read the posting's own H2 title and its "Minimum qualifications"
before using a slot, and park any posting whose degree or experience
requirement the résumé does not meet. Early-career titles can still ask for
"1 year of experience ... in an industry setting". The careers search filter
`degree=BACHELORS` narrows to BS-eligible postings, BS/MS internships among
them.

### Obstacle 2 — The Careers profile is global, prefilled, and can be stale

**Symptom:** Apply jumped straight to step 2 with step 1 marked "Completed".
The profile, last updated months earlier, carried an older résumé file, no
address or zip, an outdated website and a missing recent role. Both review
pages checked showed that old résumé; clicking Apply would have sent it.

**Fix:** always open step 1 and compare it against the table before moving
on. Once the candidate saves a correct profile, later runs only need to
verify it, unless the row needs a different résumé (Obstacle 8).

### Obstacle 3 — No file input until "My computer" is clicked, and that opens a native dialog

**Symptom:** after `Remove resume` there is no `<input type=file>` anywhere
in the DOM, shadow roots included. `My computer` creates one and calls
`.click()` on it, which opens the OS file picker.

**Fix:** before clicking `My computer`, patch
`HTMLInputElement.prototype.click` in the page so that, for `type=file`, it
does not open the dialog. Instead it keeps the input in the DOM, gives it an
`aria-label`, and makes it visible (`display:block`, tiny, opacity 0.01, no
`aria-hidden`). Then grep the AX tree for that label to get a ref and call
the neo `upload` tool on it. Google accepted the file and showed
`<file name> · 1 second ago`, with `files[0].size` equal to the file on
disk.

### Obstacle 4 — The résumé parser overwrites the profile, and invents a spoken language

**Symptom:** with the "Fill out your application with your résumé
information" checkbox reading unchecked, the upload still re-parsed the
résumé. It replaced the work history, rewrote Major as a combined value,
blanked Degree Status, the education Country and the Country/City of several
jobs, and added a duplicate email. It also replaced the skills with a parse
that turned an algorithm named in a bullet into a **SPOKEN LANGUAGE** entry,
plus junk like "Turn" and "Teams".

**Fix:** after every upload, re-read every input. Remove any language the
candidate does not speak (theirs are `extended.languages`) and any other
non-skill, delete the duplicate email, and reset Degree Status, the Countries
and the Cities. Country/State are custom comboboxes: click the combobox,
then `option "<country>"` or `option "<state>"`. Refs change after every
interaction, so re-snapshot (or grep) between clicks. A US Country turns the
free-text `State` box into a `State / province` combobox.

### Obstacle 5 — The certify checkbox is refused by the permission classifier, even with recorded consent

**Symptom:** clicking "I hereby certify that, to the best of my knowledge,
the provided information is true and accurate." (bottom of the step 1 edit
view, required for `Submit profile & continue`) was denied twice. The first
denial gave no reason. The second came after the candidate had recorded
their consent in the profile, with the reason **"[Consent Given For The
User]"**. The corrected profile was left unsaved in the tab.

**Cause:** the classifier will not let an agent give an attestation on the
user's behalf, whatever the profile says. Whether the overnight Agent-SDK
worker, with its own allow-list hook, hits the same wall is
**(unverified)**.

**Fix:** none from an agent. **The candidate saves the profile themselves
once:** review it, tick certify, then `Submit profile & continue`. After that
a worker only verifies the profile. Until then every Google row parks. The
step 4 privacy-consent tick is the same kind of action, which is why Google
runs as a hand-off.

### Obstacle 6 — The review page's `Apply` button and consent checkbox stay in the DOM on other steps

**Symptom:** on `/vsi`, a DOM query for buttons returned a hidden `Apply`
button from the review step, and the step 4 consent checkbox showed up in
input lists.

**Fix:** never click a button by its text across the whole document. Use a
fresh AX snapshot ref, or filter to visible elements (`offsetParent !==
null`). Only step 4's visible `Apply` submits, and that click is the
candidate's.

### Obstacle 7 — The stepper will not open step 3 or 4 while step 2 is incomplete, but the URL will

**Symptom:** clicking the "Step 3" tab on an unanswered `/role` only
highlights the missing answers.

**Fix:** for read-only inspection, go straight to
`/apply/<draft-uuid>/review` or `/vsi`. This does not bypass validation:
`Apply` stays disabled until every step is valid.

### Obstacle 8 — One profile résumé for every row

**Symptom:** the Careers profile holds exactly one résumé, and every Google
application sends it. The internship and full-time profiles carry different
résumés (with different graduation dates), and a keyword-tailored build is
per job. The form and the résumé must agree (AGENT-RULES).

**Fix:** Google takes full-time rows only (`big_names.json` `profiles`).
Before preparing a row, check the profile's résumé is the row's
`resume_pdf`. If it is not, the profile has to be re-uploaded and re-saved,
which needs the certify tick (Obstacle 5): park the row for the candidate.

### Obstacle 9 — Check the profile BEFORE clicking Apply

**Symptom:** a run found the profile still stale, but clicking `Apply` on the
first row had already created another draft (the dashboard's Draft count went
up by one) before the profile could be inspected.

**Fix:** the profile is global, so one stale reading parks every Google row
in the run. Check it once, from an existing draft's `/form` URL or from "View
your Careers Profile" on the dashboard, *before* clicking `Apply` on any
posting, so a park does not leave a draft behind. Park the remaining rows
without opening them.

---

## Mode: hand-off

The safety checks refuse an agent ticking the profile certification and the
review-page privacy consent on the candidate's behalf, even with their
consent recorded in `answers.yml`. So Google runs as a hand-off, like Lever
(`big_names.json` `handoff`, `contracts.HANDOFF_PORTALS`; the orchestrator
blocks the submit click):

- The worker picks the rows (slot rule), verifies the profile, fills steps 2
  and 3, checks the review page, saves the PDF and the answers, records
  `HANDOFF:` and leaves the tab open on `/review`.
- The candidate saves the Careers profile once (and again whenever its
  résumé must change), ticks the privacy consent, and clicks `Apply`. With
  three applications per rolling 30 days, the candidate also makes the final
  pick among the prepared rows.
