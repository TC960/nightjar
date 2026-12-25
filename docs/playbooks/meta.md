# Meta careers (metacareers.com)

**Status: mapped, never submitted.** No account and no login are needed: the
application is **one page** whose last button, **Submit**, sends it. There is
no review page. Every field on it has a source in `answers.yml` or the resume.
The confirmation step (what the page says after Submit) has **not been seen**.
Sections marked *inferred* were not seen on screen.

Mapped against an internship posting listing four US cities, so the
`internship` profile applied. The form was left filled and unsubmitted.

## URL shapes

| What | Shape |
|---|---|
| Posting (as discovered) | `https://www.metacareers.com/jobs/<id>` |
| Posting (after redirect) | `https://www.metacareers.com/profile/job_details/<id>/` (the old URL redirects here on load) |
| Apply | `https://www.metacareers.com/profile/create_application/<id>/` |

`<id>` is the same number in all three. The **Apply now** control is a
`div[role=button]` with no href, so you cannot read the apply URL off it; the
shape above is what clicking it navigated to. Opening the apply URL directly
is *inferred* to work (the click route was used).

`jobbot/portals.py` maps the host to `portal=meta` (big names).
`jobbot.accounts lookup "<apply_url>"` returns `tenant=meta
service=jobbot.meta.meta`.

## Account and sign-in

**None needed to apply.** Signed out, Apply now goes straight to the form.

At the bottom of the form is **"Create a Career Profile account (optional)"**:
*"The system will create your account after you submit your application."*
Three radios:

- **Use a password** (default): Password + Confirm password fields.
- **Use a one-time code**: *"We'll send you an email with a one-time code.
  Enter the code to verify your email address and finish creating your Career
  Profile account. You can set an account password later in Settings."* No
  password fields.
- **Already have an account**: not inspected (the click was refused by the
  permission classifier during mapping; do not click it).

**What to pick: "Use a one-time code".** The account gives a portal
application list to verify against, and the code route needs no password, so
nothing has to go into the Keychain. If you ever use "Use a password", the
password must come from `jobbot.accounts new "<apply_url>"`
(`jobbot.meta.meta`), never your own.

**Caution: the candidate's personal Meta account.** The candidate's
`identity.email` may already belong to a consumer Meta account (Quest / Meta
Store / Facebook; its login codes arrive from `notification@email.meta.com`,
subject `Use code NNNNNN to log in`). Whether a Career Profile is separate or
attaches to that account is **unknown**. Never log into, link, or "continue
as" a personal Meta / Facebook / Instagram account. If the post-Submit flow
asks for a Meta or Facebook login rather than a careers code, skip the
account: the application is already in by then.

Career Profile code emails: sender and subject **not yet seen**. Search Gmail
`from:(metacareers.com OR email.meta.com) newer_than:1d` and read only the
message with the code. Run `jobbot.accounts record "<apply_url>" "<job_id>"`
once the account verifiably exists.

## Recipe

1. Confirm the row's `resume_pdf` size on disk (`stat -f%z`). Meta accepts
   .pdf/.docx, 2 MB max.
2. Open the posting in your own tab and click **Apply now** (the first one,
   near the title). Coordinates fallback if refs are missing: the button sits
   ~(140, 300) CSS px at a 1272-wide viewport.
3. **Expose the form to the accessibility tree** (Obstacle 1):
   `document.getElementById('scrollview').removeAttribute('aria-hidden')`,
   then `snapshot`. React may put it back after a re-render; re-run it
   whenever `snapshot` comes back empty.
4. **Upload the resume first**, because it autofills and overwrites
   (Obstacle 3). The file input is `display:none` and the "Upload resume"
   button is not a file input (Obstacle 2). Make the input addressable, then
   upload to it:
   ```js
   const f = document.querySelector('#scrollview input[type=file]');
   f.style.display = 'block'; f.setAttribute('aria-label', 'resume-file-input');
   ```
   `grep over:"ax" pattern:"resume-file-input"` → `upload` to that ref with the
   row's `resume_pdf`. Use the **form's** upload, never the chat panel's
   "Upload resume to get job recommendations" (Obstacle 6).
5. The file name replaces the button, with a "Remove … from profile" control.
   The page never shows a size, and the input is removed after upload, so the
   size cannot be read back. Rely on step 1's check and say so in your report.
6. **Wait ~30 s.** All text fields go `disabled` while Meta parses the resume,
   then come back autofilled. Fill nothing until they are enabled.
7. Locations: tick every location checkbox the candidate would work in
   (`preferences.willing_to_relocate`; if they would not relocate, only the
   cities they named). At least one is presumably required (*inferred*).
8. Overwrite the autofilled text fields (Obstacle 3), then read them back:

   | Field | Source |
   |---|---|
   | First name | `identity.first_name` |
   | Last name | `identity.last_name` |
   | Current location (combobox) | `identity.location_city`, `identity.location_state` |
   | Email | `identity.email` (autofill may put a different address from the resume: replace it) |
   | Phone Code (combobox) | preset from the country; check it |
   | Phone number | `identity.phone_digits` (Obstacle 4) |
   | Website (LinkedIn, GitHub, portfolio) | `identity.linkedin` (autofill may put a truncated `in/<handle>`: replace it) |

   Current location: scroll the combobox into view (Obstacle 5), click it,
   click the **Search** textbox that appears, `type` the city with real
   keystrokes, wait ~2 s, and click the matching `option`. The combobox then
   reads "<City>, <ST>" and gains a Clear button. A city can be listed twice;
   the first was used.
9. Self ID radios (native `input[type=radio]`, `act click` on the ref works):

   | Question | Source |
   |---|---|
   | Indicate your gender | `demographics.gender` |
   | Indicate your race and ethnicity | `demographics.ethnicity` (single choice) |
   | Indicate your protected veteran status | `demographics.veteran_status` |

   Each offers a decline option; use it where the profile says to decline.
10. Account section: click **Use a one-time code** (see above).
11. Re-enumerate: the chosen location boxes checked, the text values correct,
    the location combobox set, three Self ID radios checked, no
    `[aria-invalid=true]`, Submit not `aria-disabled`. Submit stays disabled
    until the resume is attached and enables once the form is filled.
12. Click **Submit** (`div[role=button]`, text "Submit"). **Never** "Cancel".
13. Read `body.innerText` (never `wait for:"text"`). Record what it says and
    the URL into the claim; that text is unmapped (see "Confirming").
14. If the one-time code screen appears, read the code from Gmail, enter it,
    then `jobbot.accounts record`.

### What this form does NOT ask

No work authorization, no sponsorship, no education, no graduation date, no
start date, no free text. The resume carries the graduation date, so form and
resume cannot disagree. Meta may ask the rest later (a post-Submit
questionnaire or recruiter email); that is **not mapped**. If a second page
with questions appears after Submit, map it, answer only from `answers.yml`,
and append an obstacle here.

## Confirming a submission

*Inferred: nothing was submitted while mapping.*

- The page after Submit should say the application was received; read
  `body.innerText` and quote it. A disabled button or a still-open form is
  not confirmation.
- A confirmation email to `identity.email`, sender most likely on
  `metacareers.com` or `email.meta.com`; template unknown. Search
  `from:(metacareers.com OR email.meta.com) newer_than:1d -subject:"to log in"`.
- With a Career Profile account, its applications list (*inferred* to live
  under `metacareers.com/profile/…`) is the portal-side check.

The first worker to submit must append the actual confirmation text, URL and
email sender/subject here.

## Limits

- **Application cap: none found.** The posting and form state none, and no
  Meta-published limit could be found. Per AGENT-RULES, apply to every
  qualifying role and stop only if the portal itself refuses.
- **Duplicates:** unknown. Signed out there is no "you already applied" check
  before Submit. Dedup against `sent.jsonl` by job id.
- **Drafts:** none. Nothing is saved before Submit; leaving the page loses
  the form.
- One posting can cover several cities; the location checkboxes choose them
  within **one** application. Do not file one application per city.

## Canonical answers

Everything is in the tables above. Nothing Meta-specific lives outside
`answers.yml`.

---

## Obstacles

### Obstacle 1 — `snapshot` and `grep over:"ax"` return an empty page

**Symptom:** On both the posting and the apply page, `snapshot` (any mode)
returns `(empty page)` and `grep over:"ax"` finds nothing, while `read` and
`evaluate` see the full text.

**Cause:** the whole page body lives in `div#scrollview`, which carries
`aria-hidden="true"`, so the accessibility tree is empty.

**Fix:** `document.getElementById('scrollview').removeAttribute('aria-hidden')`
via `evaluate`, then snapshot. It is a client-side accessibility attribute;
it does not change what is submitted. Before that, `click_at` on coordinates
(from `getBoundingClientRect`, not from the screenshot, which is scaled ~1.6×)
is the only way to click.

### Obstacle 2 — `upload` to the "Upload resume" button fails

**Symptom:** `upload` on `button "Upload resume"` →
`CDP error: Node is not a file input element`.

**Cause:** the real `<input type=file>` (accept .txt/.pdf/.doc/.docx) is
`display:none` and absent from the accessibility tree.

**Fix:** set it to `display:block` and give it an `aria-label` (recipe step
4), grep for the label, `upload` to that ref. After upload Meta removes the
input from the DOM, so you cannot read `files[0].size` afterwards.

### Obstacle 3 — resume autofill writes the wrong email and a broken website

**Symptom:** after upload the text fields are disabled ~20–30 s, then filled
from the resume: names right, but Email can be a different address printed on
the resume (a school address, say), Website a truncated `in/<handle>`, and
Phone empty.

**Fix:** upload first, wait for the fields to enable, then overwrite Email
(`identity.email`) and Website (`identity.linkedin`) and add Phone. Read all
five back.

### Obstacle 4 — phone with punctuation "did not retain the requested value"

**Symptom:** `act fill` with `identity.phone` (punctuated) fails with *The
field did not retain the requested value*; the field holds only the digits.

**Fix:** fill `identity.phone_digits`. The country code is a separate
combobox.

### Obstacle 5 — "Current location" combobox reported as covered

**Symptom:** `act click` → *covered by `<div.xeuugli>` at its click point*.

**Fix:** `scrollIntoView({block:'center'})` on
`[role=combobox][aria-label="Current location"]`, then click again. It opens a
popover with a `Search` textbox; type, then pick the option. Some cities are
listed twice; the first works.

### Obstacle 6 — the Meta AI recruiting assistant reads the resume on upload

**Symptom:** the right-hand chat panel says *"Recruiters can view your
conversations with AI"*; uploading the resume to the **form** made it post
"Reading your resume…" and then an assessment ("sufficient information …
Select Submit") plus "Show 3 roles".

**Fix:** nothing to do: it is automatic and says it is not part of the
application. **Never type into the chat, never click its Sign up, "Show 3
roles", thumbs, or its own "Upload resume to get job recommendations".**
Recruiters can read that conversation.
