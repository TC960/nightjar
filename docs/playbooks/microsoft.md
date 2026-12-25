# Microsoft careers (Eightfold)

**Status: mapped end to end, never submitted.** Mapped on an internship
posting ("Software Engineer: Intern Opportunities for University Students",
Redmond, WA). Everything was filled up to, but not including, **Submit
application**. The draft is saved on Microsoft's side (see Limits → Drafts).

Values below are given as `answers.yml` keys. Never copy values into this
file.

## URL shapes

| What | Shape |
|---|---|
| Posting | `https://apply.careers.microsoft.com/careers/job/<pid>` |
| Apply | `https://apply.careers.microsoft.com/careers/apply?pid=<pid>`. This is the href of the posting's **Apply now** link, so open it directly |
| Public job JSON (read-only, no login) | `GET https://apply.careers.microsoft.com/api/apply/v2/jobs/<pid>`: name, location, `ats_job_id` (the "Job number" on the posting), `job_description` HTML, `upload_resume_before_apply: true`. No application questions |
| Hiring FAQ | https://careers.microsoft.com/v2/global/en/hiringfaqs.html |

`<pid>` (16 digits) is Eightfold's position id. It is not the "Job number"
(`ats_job_id`, 9 digits). The job-specific question ids embed the job number,
e.g. `Job_specific_questions_<job number>_1-0.0`.

The code maps the host to `portal=microsoft`. `jobbot.accounts lookup`
returns `service=jobbot.microsoft.microsoft`: one account for all of
Microsoft.

## Account and sign-in

One profile covers every Microsoft application, and it must be created only
once: "Create an account" a second time makes a second, separate profile.
Microsoft confirms a new profile by email from
`donotreply@email.careers.microsoft.com`, subject **"Welcome to Microsoft
Careers!"**, which says to "continue using the same email address that you
used to create your profile". Before creating one, search Gmail for that
message; if it exists, sign in instead.

The sign-in modal offers Microsoft / LinkedIn / Google / Facebook / Create an
account. The route documented here is **Sign in using Google as the
`identity.email` Google account**: no password, nothing in the Keychain (but
see Obstacle 10 for recording it). Use it only if that address is a Google
account; otherwise create the account with `jobbot.accounts new`.

Signing in:

1. Open the apply URL. If the **Sign in** modal shows, click **Sign in using
   Google**.
2. A popup opens on `accounts.google.com` (Obstacle 3). Click the account link
   whose text contains `identity.email`, never another account in the chooser.
   On the next page ("You're signing back in to eightfold.ai"), click
   `button "Continue"`. The popup closes itself.
3. The main tab is now signed in: the header shows an avatar and "Account
   manager for <name>". The application form loads directly.

First-time signup:

| Step | Field | Answer |
|---|---|---|
| "Please review before continuing" modal | Country/region of residence (typeahead, required) | `identity.location_country`. Click, type it, ArrowDown, click the option |
| same | AI-insights visibility to Microsoft Recruiting (radio, required) | **The candidate's decision** (Obstacle 1). Park the signup unless `answers.yml` records it |
| same | "Yes, I would like to receive electronic communications from Microsoft Recruiting…" | unchecked |
| same | "Yes, I would like to receive email notifications when new jobs open that match my profile." | unchecked |
| same | **Submit** | creates the account, not an application. Do this quickly after the Google popup: the pending signup expires (Obstacle 5) |
| "Profile Bootstrapping": "Create your profile with existing information" | **Upload your resume** / Enter information | Upload the row's `resume_pdf` through the hidden file input (Obstacle 6) |
| "Create your profile" modal | Preferred First name * / Preferred Last name * | parsed from the resume. Check them against `identity.first_name` / `identity.last_name` |
| same | Country code picker / Phone number | the candidate's country code / `identity.phone_digits` (empty after the parse; typed) |
| same | Country/region of residence | `identity.location_country` |
| same | **Submit** | saves the profile, not an application. The application form opens next |

## Recipe: the application form

1. `stat -f%z <resume_pdf>` for the row's resume.
2. Sign in as above. The apply URL opens **one long page**, "Application
   Form", with a section nav and a sticky footer:
   `Cancel · "Changes saved …" · Submit application`.
3. **Resume.** The box shows the file name of the profile's last resume. If
   the row's `resume_pdf` is a different file (a tailored build, or another
   profile's resume), use **Upload new** (a hidden file input, same trick as
   Obstacle 6). Then check the byte size (step 7).
4. Fill every field in the table below. Type text with real keystrokes:
   click the box, then `act type`. For each dropdown, follow Obstacle 7.
   **Never press Enter inside this form.**
5. Re-enumerate every input and check there is no `[role=alert]` text. The
   section nav shows "<Section> 1 error found" on a section with a problem.
6. **There is no separate review page.** The filled form is the last step,
   and the final button is **"Submit application"** (sticky footer). Mapping
   and prepare runs stop here. A clean run clicks it, then confirms (below).
7. Check the uploaded resume's size. In the page, find the
   `performance.getEntriesByType('resource')` URL that matches
   `/profile/<id>?export=import%2Fmicrosoft.com%2F….pdf` and `fetch` it with
   credentials. `byteLength` must equal `stat -f%z <resume_pdf>`; it matched
   exactly when mapped.

| Section | Field (exact label) | Type | Answer (source) |
|---|---|---|---|
| Application location(s) | Where would you like to apply for … | multi-select chips, required | prefilled when the posting has 1 location ("Only 1 location available"). Leave it |
| Resume | Upload your resume (U.S. applicants only: … redact … dates of attendance at or graduation from an educational institution) | file, required | the row's `resume_pdf`, unmodified (Obstacle 9) |
| Contact Information | Preferred First Name * / Preferred Last Name * | text | `identity.first_name` / `identity.last_name` |
| | Is your legal name the same as your preferred name? * | Yes/No dropdown | Yes when `identity.legal_full_name` equals first + last (Obstacle 8) |
| | Email * | text | prefilled; must equal `identity.email` |
| | Country code * / Phone number * | picker / text | the candidate's country code / `identity.phone_digits` |
| | Alternate Phone Number | text | blank |
| | Address * | text | `identity.address_line_1` |
| | Address Line 2 | text | `identity.address_line_2` (empty → blank) |
| | Country/region of residence | dropdown | `identity.location_country` |
| | State * | typeahead (54 options) | the full state name for `identity.location_state` |
| | City * / Postal Code/Zip * | text | `identity.location_city` / `identity.postal_code` |
| Work Authorization - <country> | Are you legally authorized to work in the country/region you are applying for? * | Yes/No | `work_authorization.<work_country>.authorized_to_work` |
| | In order to obtain or maintain employment eligibility, will you now or in the future require the company's sponsorship for an immigration-related employment benefit (i.e., a work visa, work permit, etc.)? * | Yes/No | Yes if `require_sponsorship_now` or `require_sponsorship_future` is true for `work_country` |
| Self-identification | Ethnicity/Race * | 8 options incl. "I prefer not to answer" | `demographics.ethnicity` |
| | Gender * | Male / Female / I prefer not to answer | `demographics.gender` |
| | U.S. Armed Forces Status * | I am currently serving (or have served) / I have not served / I prefer not to answer | from `demographics.veteran_status` and the resume |
| | Veteran Status * | I am a protected veteran / I am not a protected veteran / I prefer not to answer | `demographics.veteran_status` |
| Candidate questions | Are you currently or have you ever been a member of the military, a civilian employee, or an official of any government, whether national, state, local, or foreign? * | Yes/No | needs an explicit `answers.yml` fact; park if there is none |
| | Have you signed a non-compete or non-disclosure statement which may become an obstacle to your acceptance at Microsoft? * | Yes/No | `background.non_compete` |
| | Have you ever worked with Microsoft as a full-time / part-time employee, intern, vendor, agency temporary, or business guest? … * | Yes/No | `background.previously_employed_here` (check the resume too). No follow-up field appears for No |
| | Are you currently employed by a Microsoft subsidiary (e.g., LinkedIn, GitHub, Gaming Studios, Activision, Blizzard, King)? * | Yes/No | from `preferences.current_company` |
| Job specific questions (internship postings) | Will you be enrolled in a full time bachelor's or master's program in Computer Science, Engineering, or related field during the academic term immediately before the internship? * | Yes/No radio | `education.currently_enrolled` and `education.major`, for the internship profile |
| | Will you have at least 1 semester/term remaining following the completion of the internship? * | Yes/No radio | the row's `returning_to_school` |
| Acknowledgment | "As part of the online application process … By selecting yes, you agree that you answered these questions accurately …" | checkbox "Yes" * | an application certification: tick only where `answers.yml` records the candidate's consent to such certifications; otherwise park |
| | "By checking this you agree to the Microsoft Data Privacy Notice (DPN)." | checkbox "Yes" * | same rule |
| | "By checking this, you affirm that you have familiarized yourself with the Microsoft recruiting process and agree to the candidate code of conduct." | checkbox "Yes" * | same rule |

The form asks no education, graduation-date, start-date, salary or free-text
questions for that posting. Job-specific questions are per posting, so read
that section on every job. If a full-time posting replaces the two internship
questions, map them from the full-time profile, or park when no source exists.

## Confirming a submission

*Inferred, not yet seen:*

- Read `document.body.innerText` after clicking **Submit application**. Never
  trust `wait(for:"text")`.
- Email: Microsoft's hiring tips say "Once your application is complete, you
  will receive an email confirmation". Expect the sender of the welcome mail,
  `donotreply@email.careers.microsoft.com`. Search
  `from:email.careers.microsoft.com newer_than:1h`.
- Portal listing: **Action Center → Applications** (header link "Action
  Center"). This is the verifier's independent evidence.

## Limits

- **Cap: none published.** The Hiring Process FAQ (all six tabs) and hiring
  tips (https://careers.microsoft.com/v2/global/en/hiring-tips.html) state no
  per-candidate or per-window limit. There is a Job Cart for applying to
  several jobs at once.
- **Drafts: yes.** The form autosaves; the footer reads "Changes saved less
  than a minute ago". Reopening the apply URL while signed in should restore
  the answers (*inferred*). A draft is not a submission and must never be
  recorded as one.
- **Duplicates:** not tested. Check `sent.jsonl` and Action Center →
  Applications before applying.
- Profile reuse: answers live on the profile, so on later jobs some fields
  come prefilled. Check every prefilled value against `answers.yml` anyway.
- Posting text: interns are hired "on an ongoing basis throughout the academic
  calendar (September - April)", and each posting is open for "a minimum of 5
  days".

---

## Obstacles

### Obstacle 1: required "AI-insights visibility" radio at signup

**Symptom:** the pre-account modal "Please review before continuing" requires
"AI-insights visibility to Microsoft Recruiting" (Yes/No). Submitting without
it gives "Please choose your preferred AI-insights visibility setting to
continue". It appears on both the email and Google routes.

**Fix:** it is a data-sharing consent, so it is the candidate's decision.
Answer it only where `answers.yml` records their choice; otherwise park the
signup. It is account-level: asked once, at signup.

### Obstacle 2: `jobbot.accounts` used to refuse Microsoft URLs

**Symptom:** `lookup` printed `no account tenant for '…' (portal=microsoft)`.

**Fix:** a big-name careers site is one account per company; the service is
`jobbot.microsoft.microsoft`.

### Obstacle 3: the Google sign-in is a popup that looks like a user tab

**Symptom:** "Sign in using Google" does not navigate your tab. An
`accounts.google.com` page appears, listed under the user's tabs.

**Fix:** use `browser.pages.list()` / `tabs list` to find the
`accounts.google.com` page (OAuth `redirect_uri`
`app-wu.eightfold.ai/api/career_signup/google_auth`). Click the account
matching `identity.email`, then **Continue**. The popup closes itself. The
chooser may list other Google accounts signed into the browser (school, work,
clubs). Never pick those.

### Obstacle 4: `read` with a dialog selector returns empty

**Symptom:** `read selector="[role=dialog]"` returns empty while the modal is open.

**Fix:** read `document.body.innerText`, or use `snapshot mode=interactive`.

### Obstacle 5: the pending signup expires

**Symptom:** after the Google popup, waiting a few minutes on "Please review
before continuing" and then clicking Submit shows "Your session has expired.
Going back in 2 seconds."

**Fix:** reopen the apply URL, redo the Google sign-in, and fill the modal
straight away. Only first-time signup is affected.

### Obstacle 6: the resume input is hidden, so `upload` on the visible button fails

**Symptom:** `upload` on `button "Upload your resume"` gives `Node is not a
file input element`. The real `<input type=file accept=".pdf,.doc,.docx,.txt,.rtf">`
has `aria-hidden` and does not appear in the snapshot.

**Fix:** expose it, then upload to its ref:

```js
const i = document.querySelector('input[type=file]');
i.removeAttribute('aria-hidden');
i.setAttribute('aria-label', 'resume file input');
i.style.cssText = 'display:block;position:static;width:200px;height:30px;opacity:1';
```

Then `grep` for `resume file input` to get its ref, and call `upload` with the
row's `resume_pdf`. Parsing shows "Extracting… Uploading your resume" for
about 5 to 8 seconds. Then check the size (Recipe step 7).

### Obstacle 7: dropdowns re-open, steal focus, and sit under the sticky footer

**Symptom:** after one dropdown is chosen, focus can stay on it. The next
`type`/`ArrowDown` re-opens it and can clear its value (Veteran Status went
blank this way). Options near the bottom of the viewport are covered by the
sticky footer `div.footer-…`, which contains **Submit application**. `act`
refuses those clicks ("is covered by …").

**Fix, one dropdown at a time:**

1. `Escape`, then run `document.activeElement.blur()` and
   `document.getElementById('<input id>').scrollIntoView({block:'center'})`.
   Check the box sits above the footer (top of footer ≈ 684px in a 777px
   viewport).
2. Click the combobox ref, then press `ArrowDown`. The listbox opens.
3. `grep over=ax pattern='option "'` gives the fresh option refs. Click the
   right one.
4. `Escape`. Then read the values back from the page:
   `[...document.querySelectorAll('[role=combobox]')].map(c=>c.id+'='+c.value)`.

Never press Enter here. It is a `<form>`, and Enter can submit it. Never click
anything the tool says is covered by the footer.

### Obstacle 8: legal-name question has no middle-name field

**Symptom:** "Is your legal name the same as your preferred name?" → No
reveals only **Legal First Name** and **Legal Last Name**.

**Fix:** where the legal first and last names equal the preferred ones,
answer **Yes**: "No" would only repeat the same two values. Nowhere on this
form takes `identity.middle_name`. If the candidate's legal name differs,
answer No and fill the legal first and last names from
`identity.legal_full_name`.

### Obstacle 9: Microsoft asks U.S. applicants to redact graduation dates from the resume

**Symptom:** the resume label says "(U.S. applicants only: in compliance with
applicable laws, Microsoft asks that you redact or remove any information that
identifies your age, date of birth, or dates of attendance at or graduation
from an educational institution)". Student resumes usually state an expected
graduation.

**Fix:** upload the row's `resume_pdf` unchanged. Workers never build or edit
a resume, and the application profile depends on that date. It is a request,
not a validation: the form accepted the file. Whether to keep a redacted
resume for Microsoft is the candidate's decision.

### Obstacle 10: `accounts record` refuses a Google-SSO account

**Symptom:** `jobbot.accounts record "<apply_url>" "<job_id>"` prints `No
Keychain entry jobbot.microsoft.microsoft -- run \`new\` before \`record\``.

**Cause:** `record` assumes a password account. A Google sign-in has no
password.

**Fix (code, not done):** let `record` take an SSO identity, e.g.
`--sso google`, with no Keychain check. Do not run `new` just to satisfy
`record`: it would store a password that signs into nothing and send later
workers to an email login that does not exist. Until then, mention the SSO
account in your final notes so the candidate knows it exists.

### Obstacle 11: invisible reCAPTCHA is present

**Symptom:** `textarea#g-recaptcha-response-100000` sits on the profile and
application pages. No challenge was shown during signup or form filling.

**Fix:** none needed so far. If an image or checkbox challenge ever appears
(likely on **Submit application**), stop and park. Never solve it.
