# Amazon (amazon.jobs)

**Status: mapped and submitted end to end**, on the classic amazon.jobs
stepper and on the newer "Amazon A to Z" form the apply URL has opened since
late 2026. The worker takes **full-time rows only** (`jobbot/big_names.json`
`profiles`, enforced in `apply.build_slices`): Amazon keeps one resume per
applicant (Obstacle 3), and internship forms ask questions no profile key
answers (Obstacle 4).

Values below are given as profile keys (`answers.yml`, the slice row,
`search.yml`). Never copy values into this file. A key the candidate's profile
does not have, or holds as `~`, means unknown: park (AGENT-RULES). Amazon asks
a few questions no profile key covers; they are collected under "Questions
with no profile key" so the candidate can add them once.

## URL shapes

| What | Shape |
|---|---|
| Posting | `https://amazon.jobs/en/jobs/<job_id>/<slug>`. Only `<job_id>` matters; the site rewrites the slug |
| Posting as JSON (no browser, no login) | `curl -sL "https://www.amazon.jobs/en/search.json?base_query=<job_id>"`: title, description, basic and preferred qualifications. `curl -sL https://www.amazon.jobs/en/jobs/<job_id>` returns the HTML |
| Apply | `https://www.amazon.jobs/applicant/jobs/<job_id>/apply`. This is the posting's "Apply now" href, so it can be built from the job id |
| Application form, classic (signed in) | `https://account.amazon.jobs/en-US/applicant/jobs/<job_id>/apply` |
| Application form, A to Z (since late 2026) | `https://atoz.amazon.work/en-us/jobs/applications/<job_id>/apply` |
| Success page, classic | `/applicant/jobs/<job_id>/summary?result=success` |
| Application list | `https://account.amazon.jobs/applicant/dashboard/applications` (tabs: Active, Archived) |
| Profile | `https://www.amazon.jobs/user/details`. Different host, so it may bounce through `atozpublic.idprism-auth.amazon.com` and back; it signs in silently |
| Sign-in (signed out) | `https://passport.amazon.jobs/` ("Log in or create account") |
| Employee login: never use | `atoz-login.amazon.work` ("Enter your Amazon alias"). A signed-out browser is redirected here from postings (Obstacle 18). Enter nothing |

`jobbot/portals.py` maps `amazon.jobs` to `portal=amazon`.
`jobbot.accounts lookup "<apply_url>"` returns `service=jobbot.amazon.amazon`:
one account for all of amazon.jobs.

## Before you open the form

1. **Read the posting first**, outside the form: the JSON above, or a
   same-origin `fetch('/en/jobs/<job_id>')` from `evaluate_in_page` when the
   browser is already on amazon.jobs and signed in.
2. **Ineligible on the posting's own text:** "must be a US citizen", a TS/SCI
   or other clearance, or export-control wording limited to US citizens,
   permanent residents, refugees and asylees. Where `work_authorization.US`
   (`citizen`, `permanent_resident`, `us_person`, `security_clearance`,
   `clearance_eligible`) says the candidate does not meet it, record
   `ineligible` and quote the sentence in both the attempt and the claim. A slug containing `us-gov-cleared` is such a role;
   quote the posting anyway.
3. **Check the basic qualifications against the resume.** A feed's "New Grad"
   row can be an experienced requisition (Obstacle 19).
4. **Duplicates.** One job can arrive under two queue ids from two feeds
   (`simplify::<uuid>` and `speedyapply::<hash>`, same `<job_id>` in the URL).
   Submit one and record the other `parked` with "duplicate listing of
   <job_id>". Never claim it twice.
5. **Already applied** (in `sent.jsonl`, or on the Application list): park.
   Never click Withdraw.
6. **Cap:** 10 roles at a time (Limits).

## Account and sign-in

One account for all of amazon.jobs: Keychain service `jobbot.amazon.amazon`,
account `identity.email`. `jobbot.accounts lookup "<apply_url>"`: `exists` →
sign in, never sign up again; `none` → `jobbot.accounts new`, then sign up
(`accounts.md`).

**Sign-up** (first Amazon application only):

1. `passport.amazon.jobs`. A cookie banner sits at the bottom; click
   **Reject all**.
2. **Email** = `identity.email`, then **Continue**. Google, LinkedIn, Apple
   and Amazon-retail sign-in are retired; email is the only way in.
3. For a new email: **Proceed to create account**, then legal first name
   `identity.first_name`, legal last name `identity.last_name`, then
   **Continue**.
4. **Verify your email address.** A 6-digit code arrives immediately
   (Obstacle 2: sender, Gmail query, 3-minute expiry).
5. **Enter New Password** on `atozpublic.idprism-auth.amazon.com`. Rules:
   8–79 characters, at least one digit, one uppercase, one lowercase, one
   special character. The `jobbot.accounts` password passes all of them.
   `act fill` both fields (`sensitive: true`), then **Continue**.
6. You land on the application form, signed in. Run
   `jobbot.accounts record "<apply_url>" "<job_id>"` now.

**Signing in later:**

1. Email: exactly `identity.email`. Any other address lands on "Create an
   account"; when `lookup` says `exists`, never click "Proceed to create
   account".
2. Password from `jobbot.accounts password "<apply_url>"`, typed once. Read
   back `input.value.length` before pressing Enter: typing can double the
   text (Obstacle 16).
3. An emailed 6-digit code, on most sign-ins (every time on the A to Z flow).
   The six boxes auto-advance; never type the whole code into one
   (Obstacle 11).

## Which form you get

Since late 2026 the apply URL usually lands on the **A to Z** form at
`atoz.amazon.work`: a different stepper with no Select2 and no `jQuery`
(Obstacle 17). The **classic** stepper on `account.amazon.jobs` is kept below
because a draft started there resumes there. Read the host after the redirect
and follow that recipe.

On both, profile-level sections (contact, general questions, education,
resume, EEO, veteran) are copied in from the profile, already marked
complete. **Check every prefilled value** against the profile and the row: a
prefilled graduation date can belong to the other application profile
(Obstacle 10).

## Recipe: A to Z form (`atoz.amazon.work`)

Stepper: Resume · Basic details · Education · Job-specific questions · Work
eligibility · (Identity verification, on some requisitions) · Acknowledgement
· EEO · Veteran · Review & submit.

1. `stat -f%z <resume_pdf>` for the row's resume.
2. **Resume** comes first and is prefilled from the profile, often with an
   older file. Click the stepper's Resume, **Replace**, then real-click
   **Upload file** (`act click_at` on coordinates from
   `getBoundingClientRect`) and call `upload` with the row's `resume_pdf` and
   no ref. Check the size: the toolbar's `[aria-label=Download]` button saves
   the attached file to `~/Downloads/`; its byte count must equal step 1.
3. **Basic details:** names `identity.first_name` / `identity.last_name`, the
   optional "Preferred first name" `identity.preferred_name`, contact fields
   as in the classic table.
4. **Education:** expected graduation date = the row's `expected_graduation`,
   entered mid-month (Obstacle 8). The optional free-text "Area(s) of study"
   takes `education.major` (and `education.major_second` if set).
5. **Job-specific questions:** per requisition; read the whole step every time
   and answer from the table below. Graduation here is **Month + Year
   dropdowns** → the row's `expected_graduation`.
6. **Work eligibility:** see the section below. Usually only sponsorship and
   government employee are still open; the rest arrive prefilled from an
   earlier application. Check each prefilled answer anyway ("previously
   applied" goes stale, Obstacle 13).
7. **Identity verification**, if the stepper shows it: date of birth and
   Social Security number, both required, no skip. **Park** (Obstacle 20).
8. **Acknowledgement, EEO, Veteran:** as in the classic table.
9. **Review & submit.** The form dump here is empty (`fields: []`), so
   `form_lint` prints OK having checked nothing. Read the review text and
   check every answer against the profile and the row yourself before the
   click. Submit is the final click.
10. **Confirm:** "Your application has been submitted!" with an "Under
    consideration" card. The URL stays on `/apply` (Confirming a submission).

Widgets on this form:

- **Radios are hidden inputs.** Click the input's parent
  (`r.parentElement.click()`), not the input.
- **Dropdowns** are `button[id$=toggle-button]`: click it, then click the
  `[role=option]` whose text matches.
- **Verification-code boxes:** set each of the six with the native value
  setter plus `input` and `change` events, in one `evaluate_in_page` call,
  then read them back before Verify.
- In some harness builds `snapshot` and `grep` return only counts, so there
  are no refs. Then drive everything through `evaluate_in_page` plus
  `act type` / `click_at`.

## Recipe: classic form (`account.amazon.jobs`)

A left-hand stepper of 11 sections. Each unlocks only after the previous one
is completed with **Continue**. The location in the header is the
requisition's, not a choice.

**Widgets** (this cost the most time):

- **Single-select questions** are Select2 widgets over hidden native
  `<select>` elements. Set them in page JS, which updates both the visible
  widget and autosave:
  ```js
  const tp=[...document.querySelectorAll('[role=tabpanel]')].find(t=>t.offsetParent);
  const els=[...tp.querySelectorAll('select,input.form-control,textarea')];
  const s=els[i]; const o=[...s.options].find(o=>o.text.trim().startsWith(TEXT));
  jQuery(s).val(o.value).trigger('change');
  ```
  Multi-selects take an array: `jQuery(s).val([v1]).trigger('change')`. The
  element order matches the question order on the page. The
  `input[type=text]` twins of the multi-selects are Select2 search boxes;
  ignore them. Mind `startsWith` on country lists (Obstacle 12).
- **Searchable comboboxes** (school name, majors) open a search box rendered
  **outside** the tabpanel (`combobox [expanded]` at the end of the
  snapshot). Typing appends and Cmd+A does not clear (Obstacle 9): `act fill`
  the term minus its last character, then `act type` that last character to
  trigger the search, then click the option by ref. Searches match
  substrings: search a distinctive fragment of the name (the city part of a
  university's name, say), not the full formal name with its punctuation.
- **Plain text inputs:** click, then `act type`. Console errors about
  `$results` during typing are harmless.
- **Date pickers:** `YYYY-MM-DD` fields take `act type`, then Escape;
  clearing one needs Backspaces (Obstacle 12). `YYYY-MM` fields open a month
  grid: click Next year (`»`) to reach the year, then click the month cell in
  JS (the cells have no ref):
  `[...dialog.querySelectorAll('td')].find(e=>e.innerText.trim()==='Jun').click()`.
- **After Continue the snapshot is often stale.** Read `main.innerText` to
  see which section is actually shown.
- **Every later section is already in the DOM** as a hidden
  `[role=tabpanel]`. `tabpanel.innerText` shows its questions before you
  reach it.
- **Validation:** required fields show "This field is required". Text inputs
  can have length limits that appear only after a failed Continue ("Text
  length should be between 0 and 200").

| # | Section | Fields and sources |
|---|---|---|
| 1 | **Contact information** ("Auto-save unavailable for this section") | First/Last name (split): `identity.first_name` / `identity.last_name`. Email is prefilled; it must equal `identity.email`. Phone: country picker, then `identity.phone_digits`. Address line 1 `identity.address_line_1`; City `identity.location_city`; Postal `identity.postal_code`. Country/Region combobox → `identity.location_country`. Province/State appears only after the country is set: click the combobox, then the full state name for `identity.location_state`. Click **Save & continue** |
| 2 | **SMS Notifications** (optional) | `preferences.sms_opt_in` false → click the link **Skip & continue**. "Enable SMS updates" starts a phone verification |
| 3 | **General questions** ("Progress will be auto-saved") | "Are you willing to relocate?" radio → `preferences.willing_to_relocate`. "How did you hear about this role?" (Advertisement / Amazon Career Site / At School/On Campus / Events / From a Person / Job Posting / Other / Social Media) → the option that matches `preferences.how_did_you_hear`, else the first of `preferences.how_did_you_hear_fallbacks` offered; if none is, **Other**, which reveals a required "If "Other" please specify" box for `how_did_you_hear` |
| 4 | **Education** | Education level → `education.degree_level`. That reveals School name (search) → `education.school`, searching with it or one of `education.school_aliases`. **First major** (required, search) → `education.major` if listed, else Obstacle 7. **Second major** (optional) → `education.major_second`. Minor → `education.minor` (blank when empty). "Are you currently a student?" → `education.currently_enrolled`, which reveals **Expected graduation date** (`YYYY-MM-DD`, "an estimate is fine") → the row's `expected_graduation`, mid-month (Obstacle 8). "Do you have 3+ years of relevant non-internship professional experience?" → the resume |
| 5 | **Job-specific questions** | Mostly Select2. They vary by requisition; read them every time (table below) |
| 6 | **Work Eligibility** | Section below |
| 7 | **Resume** | "Upload your resume": Browse device / Use LinkedIn / OneDrive / Google Drive / Dropbox; pdf, doc, docx, rtf, odt or txt, 5 MB max. **Always Browse device with the row's `resume_pdf`; never LinkedIn or a cloud option.** The hidden `input[name=resume_file_input]` does not exist until Browse device is clicked (Obstacle 14) |
| 8 | **Acknowledgement** ("Confirm the following before submitting your application") | One required checkbox agreeing to: 1 accuracy of information, 2 assessment integrity (no unauthorised help, "use of unapproved AI-generated responses", impersonation, screen sharing), 3 consequences, 4 at-will employment, 5 no employment contract. An application pledge: tick it only when `consents.application_pledges` is true, otherwise park. Read the text each time: if it also certifies that the candidate completed the application personally, that needs `consents.completed_application_myself` true as well. The panel then says self-identification questions come before the Review & Submit page |
| 9 | **Voluntary EEO** | Gender → `demographics.gender`. Race/Ethnic background → `demographics.ethnicity` and `demographics.hispanic_or_latino` |
| 10 | **Veteran Status** | Veteran? Current National Guard/Reserves? Protected-veteran categories ("No, I do not believe one or more of the categories apply to me") → `demographics.veteran_status` and the resume. Military spouse? → no profile key (list below) |
| 11 | **Review & submit** | "Once you're ready, click Submit to finalize this portion of the application process." **Show all answers** expands every section for a last read. The form dump is nearly empty here (completed sections leave the DOM), so read that text, not `form_lint`'s OK. **Submit is the final click** |

## Job-specific questions

They differ per requisition (forms with 11, 26 and 27 elements have been
seen); read the step every time. Seen so far:

| Question (abridged) | Source |
|---|---|
| 18 or older | `background.over_18` |
| Enrolled in a Bachelor's or above in CS, CE or a related STEM field | `education.major`, `education.currently_enrolled` |
| Experience with a general-purpose language; data structures, algorithms, OOD; AI-assisted development tools; cloud / SQL / NoSQL / open source / version control; SDLC (design, test, build, deploy); artificial intelligence; previous technical internships or projects | the resume (`python -m jobbot.resume_text text <resume_pdf>`). Yes only where it shows it |
| Domains (multi-select: Networking, Virtualization, Linux, Distributed Systems/System Development, TCP/IP) | the resume |
| Area of specialization (multi-select or Select2 tag box: Robotics, Embedded, Games, Automated Reasoning, Database, Machine Learning, Mobile, None) | the first entry of `preferences.engineering_area_ranking` the list offers, where the resume supports it; otherwise park. Tag box: set the hidden select with `jQuery(s).val(v).trigger('change')` |
| ML or project summary (3–4 lines), C/C++ experience (**200-character limit**), any other free text | `profile/free_text_answers.md`, verbatim, an approved answer that fits; otherwise park. Check the length limit before Continue |
| Month/year you (expect to) graduate | the row's `expected_graduation` (classic: `YYYY-MM` month grid; A to Z: Month + Year dropdowns) |
| Post-graduation, first available start date for full-time (`YYYY-MM-DD`) | `application_profiles.<application_profile>.earliest_start_date` (an exact date). Not `availability.earliest_full_time_start`: that is only for "the earliest you could start full-time", and this question is post-graduation. No exact date: a month-only `start_date` goes in mid-month (Obstacle 8); anything vaguer, park |
| Country currently located | `identity.location_country`. Match the option text exactly (Obstacle 12) |
| Located outside the US | from `identity.location_country` |
| Onsite Monday to Friday | `preferences.onsite_five_days_per_week` |
| Currently or previously worked for Amazon in any capacity; currently an Amazon intern | `background.previously_employed_here` |
| Amazon alias, or "N/A" | N/A when `previously_employed_here` is false |
| US citizen who served in the Armed Forces, or a service member's spouse | `work_authorization.US.citizen` and the resume |
| Active US security clearance (dropdown; includes "I do not have an active US government security clearance.") | `work_authorization.US.security_clearance` |
| 1st / 2nd / 3rd US location preference (required; regional labels of the form "<state> - <metro area>"; some requisitions ask only two) | `preferences.preferred_locations`, in its order: each entry becomes the region that contains it; skip entries no region contains (Remote, say). Fewer matches than required preferences: park |
| "Do you plan on returning to the United States prior to starting full-time employment?" (required, and shown even to US residents) | no profile key |
| 40 hours/week; overtime | `availability.schedule_preference`; overtime `preferences.nights_and_weekends` |
| Willing to obtain clearances with multiple government customers | `work_authorization.US.clearance_eligible` |
| Optional questions the resume has no source for ("optimization mathematics (linear and nonlinear programming)", "MPI/NCCL, Linux system programming, computer architecture") | leave blank; the review shows N/A. Do not answer No |

## Work eligibility

Classic: plain radios, not Select2; `input.click()` in page JS sets them. A
to Z: click the parent element. Set them **one at a time, and re-enumerate
the radio groups by name after each**: an answer can reveal the next
question, and names vary between forms (the CPT radio was `REQUIRE_CPT` on one
form and `REQUIRE_CPT_SP`, prefilled, on another).

| Question (radio name where seen) | Source |
|---|---|
| Previously applied to Amazon? | Yes when `sent.jsonl` or the Application list shows an earlier Amazon application (the prefilled No goes stale, Obstacle 13); otherwise `background.previously_applied_here` |
| Previously employed by Amazon? (`PREVIOUS_AMAZON_EMPLOYMENT`) | `background.previously_employed_here` |
| Non-compete | `background.non_compete` |
| Legally eligible to begin employment immediately? (`ELIGIBLE_TO_BEGIN_EMPLOYMENT`) | `work_authorization.US.authorized_to_work` (Obstacle 6) |
| "Do you need, or will you need in the future, any immigration related support or sponsorship … (such as J-1, F-1 CPT letter or STEM OPT Training Plan), visa sponsorship (H-1B …)" (`REQUIRE_SPONSORSHIP`) | `work_authorization.US.collapsed_now_or_future`: one question for now and the future |
| In the past 7 years, have you lived outside the US for 12 consecutive months or more? (`BACKGROUND_CHECK_LAST_SEVEN_YEARS`) | no profile key |
| Government employee in the past three years: NEVER / FORMER / CURRENT (`GEF_EXT_USA_GOVERNMENT_EMPLOYEE`) | `background.government_employee_ever`, but Amazon's definition is wider: read Obstacle 6 first |
| Currently reside in a sanctioned country? (`DEEMED_EXPORT_DO_YOU_CURRENTLY_RESIDE_IN`) | from `identity.location_country` |

**Conditional questions** appear only after the answers named:

All keys below are under `work_authorization.US` unless named otherwise.

- After **sponsorship = Yes**: H-1B held in the last 6 years (No when
  `ever_held_h1b` is false; true needs dates the profile does not hold:
  park); ever held a J-1 (`ever_held_j1`); CPT needed (the question itself
  says to answer No when joining after graduation on OPT: from
  `temporary_authorization`, only where its `type` and `expected_at_start`
  say so plainly); "Is your degree STEM?" (Yes only where the form's own list
  of STEM fields names `education.major`); "Is your current EAD your STEM
  extension?" (No when `temporary_authorization.holds_now` is false: no EAD
  is held); an optional "date your current EAD expires" (blank shows as N/A
  on review).
- After **lived outside the US = Yes**: a multi-select of the countries lived
  in for more than 12 consecutive months in the last 7 years (no profile
  key); current nonimmigrant status (`visa_type`); citizenship
  (`citizenship.countries`); and "became a permanent resident in any other
  country since your most recent citizenship" (no profile key).
- After **government employee = FORMER or CURRENT**: a required
  certification that the candidate has confirmed with their government
  employer that they may engage in employment discussions with Amazon ("If
  you cannot certify the above do not apply"), plus nine required Yes/No
  questions (government matters related to Amazon, reports involved, a
  federal contract of $10M+, an intelligence agency, a senior or legislative
  role, future government employment, post-government restrictions,
  debarment). NEVER shows none of these. Without the candidate's recorded
  answer to every one of them, park.

## Questions with no profile key

These recur on Amazon forms and no profile key answers them. Each parks the
job. The candidate can add the answers to `profile/answers.yml` (for example
under `extended`, which holds free-form facts; a worker reads the whole
file), and later runs use them:

- Returning to the US before starting full-time employment.
- Lived outside the US for 12+ consecutive months in the last 7 years, the
  countries, and permanent residence in another country since the most
  recent citizenship.
- Government-employee status under Amazon's wider definition, where the
  resume shows publicly funded employment (Obstacle 6), and the
  FORMER/CURRENT chain if it applies.
- Sponsorship follow-ups the `work_authorization.US` keys do not settle: an
  H-1B held within 6 years, CPT needed.
- Military spouse (Veteran step).
- Whether the candidate holds a bachelor's in computer science "or
  equivalent", while the degree is still in progress (Obstacle 19).

The Identity verification step (Obstacle 20) always parks, whatever the
profile holds.

## Confirming a submission

- **Classic:** the page goes to `/applicant/jobs/<job_id>/summary?result=success`:
  "Thank you for applying! Your application for … (Job ID: <job_id>) has been
  submitted." Title "Thank you for your application | Amazon.jobs".
- **A to Z:** "Your application has been submitted!" with an "Under
  consideration" card. The URL stays on `/apply`.
- Read `body.innerText` after the click and quote it, with the URL, in the
  claim. Never `wait(for:"text")`.
- **Application list** (the portal-side check): before submit the row sits
  under **Active** with status **Draft** and the links "Complete application"
  and "Withdraw". A Draft appears as soon as the first section saves, so it is
  never evidence. After submit the status leaves Draft ("Under
  Consideration"); the dashboard updates "in almost real-time".
- **Email:** the confirmation sender and subject are not recorded yet. Add
  them here after the first one arrives.
- **Screenshot:** the `screenshot` tool sometimes writes no file; when it
  does, the PNG is under `~/.browseros/tool-output/`. With no file, the
  evidence file holds the page text and URL. Never fabricate a PNG.

## Limits

- **Cap: 10 roles at a time** ("You can apply and interview for a maximum of
  10 roles at a time": https://amazon.jobs/content/en/faq/application,
  https://amazon.jobs/content/en/faq/university-talent). Archived
  applications free slots. **Whether a Draft counts is unknown**: drafts sit
  in the Active tab, so do not leave drafts lying around. Apply in score order
  until the portal refuses, then park the rest with `portal quota`.
- **Never click Withdraw.** It is "a permanent action for the rest of the
  season for that specific job ID", and that includes withdrawing a Draft.
- Referrals cannot be added after applying.
- Accounts cannot be merged, and the email cannot be changed.
- **Drafts are saved automatically** per section ("Progress will be
  auto-saved"; Contact information needs "Save & continue"). "Complete
  application" on the list, or reopening the apply URL, resumes the draft,
  usually at SMS Notifications.
- **One resume per applicant** (Obstacle 3).

---

## Obstacles

### Obstacle 1 — `jobbot.accounts` had no service for Amazon (fixed)

**Symptom:** `no account tenant for '…' (portal=amazon)` at the password step.

**Fix:** a big-name careers site is one account per company,
`jobbot.<portal>.<portal>`; here `jobbot.amazon.amazon`.

### Obstacle 2 — The verification email says "Amazon A to Z", not amazon.jobs

**Symptom:** no amazon.jobs mail arrives; the code comes from the A to Z
identity service.

- From `noreply@portal-na.idprism-auth.amazon.dev`, subject **"Your Amazon A
  to Z verification code"**.
- It expires in **3 minutes**, and only the newest code works.

**Fix:** Gmail query `from:idprism-auth.amazon.dev newer_than:1h`. Read only
the message with the code.

### Obstacle 3 — One resume per applicant, and profile edits reach existing applications

**Symptom:** the FAQ says "We only accept one resume per applicant". The
profile page says: **"Updates made to profile will be reflected in any
existing applications."** The internship and full-time profiles' resumes
disagree on graduation, which is why the worker takes full-time rows only.

**Fix, for each application:**

1. In the application's own Resume step (classic step 7, A to Z step 1),
   upload the row's `resume_pdf` through **Browse device** / **Upload file**.
   Never LinkedIn or a cloud option. Check `stat -f%z` first and the attached
   size after.
2. Confirm the same application's Education shows the row's
   `expected_graduation`.

**Unverified risk:** if a replacement reaches existing applications, as the
notice says of profile updates, uploading a different file (another
profile's resume, or another job's keyword-tailored build) could also change
the resume on an earlier application. Nobody has checked this on a real pair.
The first worker able to check (after a second upload, does the first
application's Resume section still show the first file?) records the answer
here.

**Profile route** (failed once, Obstacle 5): Profile
(`www.amazon.jobs/user/details`) → **Add your resume** (or Edit profile) →
**Browse your device**. The real `<input type=file>` sits in a
`display:none` div and has no ref: set the parent's display to block in JS,
give the input an `aria-label`, grep for it, then call `upload`, then **Save
Profile**. Edit mode opens the **whole profile**, and its required **Legal
first name / Legal last name** can be empty even though signup asked for
them: fill `identity.first_name` / `identity.last_name` before saving.

### Obstacle 4 — Internship forms ask questions no profile key answers

**Symptom:** the internship Job-specific step will not Continue without:

- "What is your latest possible end date for this internship term?"
  (required date);
- "Please indicate your second choice for internship season based on your
  availability and preference" (required: Winter / Summer / Fall);
- "If you attend a university that offers an 8 month internship/co-op term,
  would you be interested to be considered for an 8 month (or longer)
  internship/co-op? (You should have at least one school term to attend after
  your internship ends.)" (required Yes / No).

It also asks the first-choice season, the earliest start for the term,
semester or quarter system, study abroad or exchange, and co-op enrollment.

**Fix:** these park. With the worker on full-time rows only, they matter only
if `profiles` in `big_names.json` changes. Never submit an internship draft
left behind by mapping, and never Withdraw it.

### Obstacle 5 — Profile resume upload: "Failed to upload <file>, please try again later"

**Symptom:** on the profile page → Add your resume → file input. After about 4
seconds the region shows "Error / Failed to upload <file>, please try again
later". The file was a valid PDF. It was not retried; the profile edit was
cancelled, so nothing was saved.

**Cause:** unknown. Possibly the empty required Legal names, possibly
transient.

**Fix:** use the application's own Resume step (Obstacle 14, or the A to Z
recipe), which works.

### Obstacle 6 — Wording that differs from the profile keys

- **Government employee:** Amazon's definition explicitly includes "a direct
  employee of any publicly funded institution", so a research or teaching
  assistantship at a public university may count, and it asks about the past
  three years. `background.government_employee_ever` answers it only where
  the resume shows no publicly funded employer; where it does, a profile
  fact decided against narrower wording does not settle it: park, unless the
  profile states how that job counts for Amazon's wording.
- **"Legally eligible to begin employment immediately?"** takes
  `authorized_to_work`. The sponsorship follow-ups carry the detail of the
  status.
- **"Have you previously applied to Amazon?"**: an older account under
  another email cannot be ruled out from this one. Only
  `background.previously_applied_here`, the ledger or the Application list
  can say.

### Obstacle 7 — The major is not on Amazon's list

**Symptom:** the First-major search lacks many majors, including newer
data-focused programs, and offers near-miss composite listings ("X and Y")
instead of the plain name. It has **Other**, which opens a required "Enter
your first major" text box.

**Fix:** AGENT-RULES "Field of study": `education.major` if listed, else the
first of `education.field_of_study_fallbacks` the list offers; Other, with
`education.major` typed in, only when none of them is offered. A composite
listing is not the major: do not pick it. Same for the second major with
`education.major_second`.

### Obstacle 8 — Dates shift one day earlier in the profile

**Symptom:** an expected graduation entered as the 1st of a month showed on
the profile page as the last day of the previous month: a UTC/Pacific shift
that moves the month.

**Fix:** enter mid-month (`YYYY-MM-15`) so a one-day shift stays in the month.
Use this for every month-only profile value the form wants as a full date.

### Obstacle 9 — Typing into a Select2 search box appends, and Cmd+A does not clear it

**Fix:** `act fill` the term minus its last character, then `act type` that
character. Plain Select2 questions: set them in page JS with
`jQuery(select).val(v).trigger('change')`; see the classic recipe.

### Obstacle 10 — A draft resumes mid-way, with profile-level sections copied in

**Symptom:** opening the apply URL signed in lands on SMS Notifications, with
Contact, General questions and Education already marked complete, copied from
the profile or an earlier draft. Education's expected graduation date held the
other application profile's value.

**Fix:** open the **Education** stepper tab, set the row's
`expected_graduation` (Obstacles 8 and 12), Continue. Education is
profile-level, so this also changes other drafts. Navigating the same tab to
the next `/applicant/jobs/<job_id>/apply` resumes that job's draft at SMS;
click "Skip & continue".

### Obstacle 11 — Verification-code boxes auto-advance

**Symptom:** `act type` of the whole code into the six boxes garbled the digit
order.

**Fix:** classic: `act fill` with one `fields[]` entry per box. A to Z: the
native value setter plus `input` and `change` events per box, in one
`evaluate_in_page` call. Read all six back before Verify.

### Obstacle 12 — Date inputs ignore Meta+A and `act fill`; country options share a prefix

- **Date inputs:** Meta+A does nothing and `act fill` does not take. Click the
  field, press Backspace once per character until
  `document.activeElement.value === ""`, then `act type` the date, then
  Escape. Typing over existing text makes the picker fall back to today's
  date. A prefilled date can drift by a day between visits: check it, and
  retype it the same way.
- **Country lists:** match the option text exactly ("United States of
  America"). `startsWith('United States')` picks "United States Minor
  Outlying Islands".

### Obstacle 13 — "Previously applied to Amazon" prefills No and goes stale

**Symptom:** after the first Amazon submission, Work Eligibility still
arrives with "previously applied" set to No.

**Fix:** once `sent.jsonl` or the Application list shows an Amazon
application, the answer is Yes, whatever `background.previously_applied_here`
says. Set it before Continue.

### Obstacle 14 — Classic Resume step: no file input until Browse device is clicked

**Symptom:** `input[name=resume_file_input]` does not exist until **Browse
device** is clicked, and `act click` on that link opens a native file chooser.

**Fix:** call `upload` with the chooser pending and no ref. Amazon renames the
file (hyphens become underscores). To check the size, snapshot and `download`
the "Download <file>" link: the tool reports bytes. `fetch()` from page JS
fails (cross-origin redirect).

### Obstacle 15 — A hidden "Choose your AI preference" radio on the review page

**Symptom:** a form dump on the review page reported a required, unanswered
radio "Choose your AI preference" (`#consent-yes` / `#consent-no`) inside a
hidden modal. Submit went straight to the success page without showing it.

**Fix:** leave it. If it ever appears visibly, it is a consent, like the
profile page's one-time popup ("do we have permission to improve your job
search…": recommendations, recruiter matching, interview transcription).
Answer only from `answers.yml` `consents`: it bundles
`ai_resume_screening` and `ai_interview_notetaker`. Yes only when both are
true; No when either is false; park when either is missing or `~`.

### Obstacle 16 — Typing into a password or text input can double

**Symptom:** a password landed in the field at twice its length.

**Fix:** read `input.value.length` before pressing Enter. Clear with the
native value setter, refocus, retype. Never paste a password through the
clipboard (`accounts.md`).

### Obstacle 17 — The "Amazon A to Z" UI at `atoz.amazon.work`

**Symptom:** since late 2026 the apply URL lands on
`atoz.amazon.work/en-us/jobs/applications/<job_id>/apply`, a different
stepper (Resume first) with no Select2 and no `jQuery`. A signed-out session
starts at `passport.amazon.jobs`: email, then password, then an emailed
6-digit code every time.

**Fix:** the A to Z recipe above. Location preferences there are regional
and their number varies by requisition.

### Obstacle 18 — A signed-out browser redirects amazon.jobs pages to an employee login

**Symptom:** with no session, `amazon.jobs/en/jobs/<job_id>` and
`/en/search` bounce to `atoz-login.amazon.work` ("Enter your Amazon alias"),
so the posting cannot be read in the browser.

**Fix:** read the posting without the browser (`search.json` or the HTML,
URL shapes). Never type anything into the alias login: it is for Amazon
employees.

### Obstacle 19 — A "New Grad" row can be a 3+ years requisition

**Symptom:** a feed labelled a role "Software Development Engineer New Grad -
<team>", but amazon.jobs titles it "Software Dev Engineer, <team>" with basic
qualifications "3+ years of non-internship professional software development
experience" and "2+ years non-internship design or architecture". The A to Z
Job-specific step asks those as bands (lowest "less than 2 years" / "less
than 1 year"), plus a Yes / No question on holding a bachelor's in computer
science "or equivalent".

**Fix:** read the qualifications from `search.json` before opening the form.
Where the resume does not meet them, park without filling anything. The
bachelor's "or equivalent" question, while the degree is still in
progress (`education.currently_enrolled`), has no profile answer: park.

### Obstacle 20 — A to Z "Identity verification" asks for date of birth and SSN

**Symptom:** after Work eligibility, some requisitions show an **Identity
verification** step with two required fields, **Date of birth** and **Social
security number** ("to protect your personal information and prevent fraud
... isn't used to make hiring decisions"). There is no skip or "no SSN"
option.

**Fix:** park. Never enter an SSN or a date of birth: both are on
`never_auto_answer` in the example profile, and no profile key holds either.
Do not click "Show social security number". Leave the tab open on the step.
