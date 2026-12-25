# TikTok (lifeattiktok.com) and ByteDance (jobs.bytedance.com)

**Status: NOT READY, on either site. Signup on both is behind a CAPTCHA
(Obstacle 4), and the application form has never been seen.** Everything
below the sign-in step is unknown. Do not let a worker guess it.

A worker can only get past this once the candidate creates the account by
hand: solve the CAPTCHA and confirm the emailed code if one is sent, using
the password `jobbot.accounts` generated (Obstacle 4). After that a worker
signs in with the password and must not hit the signup CAPTCHA. Whether
**sign-in** also shows a CAPTCHA is unknown; if it does, these sites stay
manual.

Both brands run on one ATS, ByteDance's own careers platform: the same
`/search/<post_id>` detail pages, the same `/resume/<post_id>/apply` apply
route, and the same "Sign in with Email / Sign in with Mobile" page. That page
has an "I have read and agree to the User Agreement and Applicant Privacy
Policy" checkbox and shows the same "Select 2 objects that are the same shape"
CAPTCHA on signup.

The signup step differs (below), and the two sign-ins live on different
hosts. Treat them as **two accounts** until proven otherwise (inferred, not
verified). One playbook covers both. Split it into `bytedance.md` only if the
application forms turn out to differ.

## The application cap: read this before choosing a role

Every early-career posting checked carries this text, quoted:

- TikTok: *"Candidates can apply to a maximum of two positions and will be
  considered for jobs in the order you apply. The application limit is
  applicable to TikTok and its affiliates' jobs globally."*
- ByteDance: *"Candidates can apply for a maximum of TWO positions and will be
  considered for jobs in the order you applied for. The application limit is
  applicable to ByteDance and its affiliates' jobs globally."*
- Newer TikTok postings say the same: *"... The application limit is
  applicable to our Company and its affiliates' jobs globally."*

So the limit is **two applications in total, across TikTok and ByteDance
together**, worldwide. Each company counts the other as an affiliate, and
the first application is considered first. The cap applies to early-career
(Graduate / Intern) postings; Experienced postings were not checked.

What this means for a worker:

- Spend the two slots on the **best-fit** roles, best first. They cannot be
  taken back, and the order matters.
- This fits AGENT-RULES "several roles at one company": go in score order and
  stop when the portal refuses a third, parking the rest as `portal quota`.
  But a slot spent on a weak role is half the candidate's chances at both
  companies gone.
- **Before** spending a slot, check `sent.jsonl` for any earlier TikTok or
  ByteDance row. The candidate may also have applied by hand. Once signed in,
  the portal's own list at `/position/application` is the authority.

## Which postings fit which profile

Read the **full** title and the qualifications. "Graduate" alone means
nothing here (Obstacle 3).

| Program tag on the card | Profile | Eligible? |
|---|---|---|
| **Bachelor/Master Graduate - <year> Start** | `full_time` | Yes, if the minimum qualification matches `education.degree` and the onboarding window includes the profile's `start_date` |
| **Undergraduate/Master Intern - <year> Start** | `internship` | Yes, if the internship term matches the profile's `start_date` |
| PhD Graduate / "(PhD)" in the title | — | Only for a candidate with (or completing) a PhD |
| Minimum qualification "Master's degree" | — | Only if `education.degree` is a Master's or higher |
| An onboarding window that ends before the profile's `start_date` | — | **No** |

Graduate postings say *"Successful candidates must be able to commit to an
onboarding date by the end of the year. Please state your availability and
graduation date clearly in your resume."* Compare that window with the row's
`expected_graduation` and `start_date`; the resume must state the same date.

**Finding them.** The Program filter's "Bachelor/Master Graduates &
Internships" checkbox (DOM id `7499020370281531656`) expands to
`subject_id_list=7602165701485299973,7602165694713678133`. Job type
"Graduates" is `recruitment_id_list=201` and category Technology is
`job_category_id_list=6704215862603155720`. Some US city codes:

- San Jose `CT_1103355`
- Seattle `CT_157`
- Mountain View `CT_243`
- San Francisco `CT_75`
- New York `CT_114`
- Los Angeles `CT_94`
- Austin `CT_247`
- Chicago `CT_221`
- Washington D.C. `CT_233`
- Ashburn `CT_1000001`
- Atlanta `CT_100762`
- Houston `CT_1103554`
- Miami `CT_223`

Those filters returned about 120 US Technology graduate roles when checked,
nearly all in San Jose or Seattle. Pasting an old `subject_id_list` into the
URL returns "not able to find a job match", so click the checkboxes
(Obstacle 5). Pages hold 12 rows, and `limit=` in the URL is ignored. Page
with the numbered buttons.

## URL shapes

| What | TikTok | ByteDance |
|---|---|---|
| Posting | `https://lifeattiktok.com/search/<post_id>` | `https://joinbytedance.com/search/<post_id>` (`jobs.bytedance.com/en/position/<post_id>/detail` redirects here) |
| Apply | `https://careers.tiktok.com/resume/<post_id>/apply` → `https://lifeattiktok.com/resume/<post_id>/apply` | `https://jobs.bytedance.com/en/resume/<post_id>/apply` |
| Sign in | `https://lifeattiktok.com/login?redirect_path=%2Fresume%2F<post_id>%2Fapply` | `https://jobs.bytedance.com/en/login` |
| Create account | `https://lifeattiktok.com/create-account` (`/createaccount` redirects) | "Create account" button on the login page, which opens an in-page panel |
| My applications (verification) | `https://careers.tiktok.com/position/application` → `lifeattiktok.com/login?redirect_path=%2Fposition%2Fapplication` (needs sign-in) | inferred: `jobs.bytedance.com/en/position/application` (the posting page's "Apply" nav links there; not opened) |

`<post_id>` is the 19-digit number. The "Job Code" on the page (e.g.
A56237A) is a different identifier. Use the post id in the queue and in
`sent.jsonl`.

## Account and sign-in

**Keychain services:** `jobbot.tiktok.tiktok` and `jobbot.bytedance.bytedance`
(a big-name careers site is one account per company). Email =
`identity.email`. Run `jobbot.accounts lookup|new|password|record` with the
apply URL, as in accounts.md.

`lookup` states: `exists` (sign in), `partial` (a Keychain entry exists but
the signup never finished, usually at the CAPTCHA), `none`.

**TikTok** (`lifeattiktok.com`)
- The sign-in page has two tabs: "Sign in with Email" (Email + Password) and
  "Sign in with Mobile".
- Social sign-in is offered: Facebook and LinkedIn. Do not use it. It is not
  a `jobbot.accounts` account, and it shares the candidate's profile with a
  third party under a consent nobody gave.
- Create Account page fields:
  - "Enter your email" ← `identity.email`
  - "Set your password" ← `jobbot.accounts password`
  - then the **Create** button
  - The page states: *"Your password must be a combination of numbers and
    English letters or symbols, including at least 8 characters."* The
    24-character `jobbot.accounts` password meets it.
- Clicking **Create** opens a **CAPTCHA** (Obstacle 4). What follows it, an
  emailed code or an immediate sign-in, is unknown.
- An unchecked "I have read and agree to the User Agreement and Applicant
  Privacy Policy" checkbox sits on the sign-in page. Those are the account's
  own terms, so ticking it is authorised (accounts.md).

**ByteDance** (`jobs.bytedance.com`)
- Same sign-in page. Social sign-in is Facebook, LinkedIn and **WeChat**.
- Create account is a **code-first** flow: "Email" → **Get code** → "Enter
  Email Verification Code" → **Continue**. A password step presumably follows
  (inferred).
- Clicking **Get code** opens the same CAPTCHA (Obstacle 4) before any email
  is sent. The code's sender and subject are not yet known.

## Recipe

1. Read the posting. Park the row if the program tag, minimum qualification
   or onboarding window does not fit the row's profile (table above), or if
   `sent.jsonl` already holds two TikTok/ByteDance rows.
2. On `lifeattiktok.com` posting pages, close the "Your AI assistant for
   careers at TikTok" guide dialog first (button `Close guide`), because it
   covers the Apply button (Obstacle 2). Close the cookie banner with
   "Decline all".
3. Open the apply URL (table above) in your own tab, or click "Apply to this
   job". The click **opens a new tab** on the sign-in page; work in that tab.
4. Run `jobbot.accounts lookup "<apply_url>"`:
   - `exists`: sign in with Email + the `password` output, and tick the
     agreement checkbox.
   - `partial` / `none`: **park.** Signup needs a CAPTCHA (Obstacle 4).
5. Run `jobbot.accounts record "<apply_url>" "<job_id>"` the first time the
   portal shows you signed in.
6. **The form is NOT MAPPED.** Before any worker is pointed at these sites,
   fill this step in from a real walk-through:
   - every page and every field, with the `answers.yml` key that answers it
   - the resume upload control, and whether it shows the file size
   - how the dropdowns behave
   - any inputs that ignore programmatic writes
   - whether a resume-parse autofill overwrites typed fields (as Workday
     and Ashby do)
7. Use the row's profile: its `expected_graduation`, `returning_to_school`,
   `start_date`, and `resume_pdf`.
8. Never submit from a mapping run. A real submission spends one of the two
   slots.
9. Confirm a submission by the posting appearing in the portal's own list at
   `/position/application`, or by an employer confirmation email.
   (**Inferred**: the list page exists behind sign-in, but what it shows has
   not been seen.) Never confirm from button state or `browser.wait`.

## Canonical answers

Not yet known: no form fields have been seen. Use `profile/answers.yml`, and
add rows here (field → `answers.yml` key) once the form is mapped.

---

## Obstacles

### Obstacle 1 — `jobbot.accounts` used to refuse TikTok and ByteDance URLs

**Symptom:** `jobbot.accounts lookup` printed `no account tenant for '...'
(portal=tiktok)`, and the same for `portal=bytedance`.

**Cause:** `portals.tenant_of()` returned `''` for everything except Workday.

**Fix:** big-name careers sites are now one account per company:
`jobbot.tiktok.tiktok` and `jobbot.bytedance.bytedance`.

### Obstacle 2 — AI-assistant guide dialog covers "Apply to this job"

**Symptom:** clicking "Apply to this job" on `lifeattiktok.com/search/<id>`
fails because the element is covered by
`div.hire-ai-assistant-guide-tt-mask`.

**Fix:** click the dialog's `Close guide` button (aria-label "Close guide"),
then click Apply. The Apply click opens the sign-in page **in a new tab**, so
list tabs afterwards and continue there.

### Obstacle 3 — "Graduate" postings that are PhD-only, or for an earlier start

**Symptom:** postings labelled "Graduate" whose full titles end
"<year> Start (PhD)", or whose text requires onboarding within a window
already too early for the candidate (one required a start between January
and mid-December of the current year). Others require a Master's as the
minimum.

**Fix:** never pick a role from a truncated title. Read the full title, the
program tag, the minimum qualifications, and the "Successful candidates must
be able to commit..." line.

### Obstacle 4 — CAPTCHA on account creation (both sites)

**Symptom:**
- On `lifeattiktok.com/create-account`, after email + password, **Create**
  opens a modal: *"Select 2 objects that are the same shape:"*. It shows a
  picture of 3D letters and shapes, with Refresh, Report a problem and
  Confirm.
- On `jobs.bytedance.com/en/login` → Create account, after the email,
  **Get code** opens the same modal (DOM `.captcha_container`) before any
  email is sent.
- Neither modal is inside an iframe.

**Cause:** ByteDance's bot check on signup.

**Fix:** none for an agent. AGENT-RULES forbids solving CAPTCHAs. **Park
with reason `captcha`**, and tell the candidate how to create the account by
hand:

1. Open `lifeattiktok.com/create-account`.
2. Enter `identity.email` and the password from
   `.venv/bin/python -m jobbot.accounts password "<apply_url>"`.
3. Click Create, solve the CAPTCHA, and confirm any emailed code.
4. Then run `jobbot.accounts record` to log the account.

Unknown: whether sign-in, or the apply step itself, also shows a CAPTCHA.

### Obstacle 5 — search URLs with a stale `subject_id_list` return nothing

**Symptom:** `lifeattiktok.com/search?subject_id_list=7499020370281531656&...`
(the checkbox's DOM id) shows "Sorry, we're not able to find a job match".
`limit=120` is silently reset to 12. `next.router.push` with a new `offset`
changes the URL but not the rows.

**Fix:** load `/search`, then click the filter checkboxes by DOM id
(`document.getElementById(id).click()`). The program checkbox expands to the
real subject ids (`7602165701485299973,7602165694713678133`). Page with the
numbered `button`s under the results. The app's API
(`api.lifeattiktok.com/api/v1/public/supplier/search/job/posts`) refuses a
plain `fetch` from the page. Fetching the same-origin `/search/<post_id>`
HTML does work, and is a cheap way to read a posting's qualifications in
bulk.
