# Work at a Startup (YC) — `waas`

Y Combinator's job board, `workatastartup.com`. Discovery is automatic and
needs no account; applying needs one YC account, which the pipeline cannot
create yet (Obstacle 4). Until the candidate has created it and signed
BrowserOS neo in, every WaaS row parks at the apply step.

**Read `AGENT-RULES.md` first.** Everything in it binds you here, and two of
its rules do the most work on this portal: never invent an enthusiasm, and
never claim a submission you did not watch succeed. A WaaS application is
usually a note to a founder, which makes it the easiest place in the pipeline
to fabricate.

---

## Discovery is automatic. Applying needs the account.

`jobbot/waas_source.py` is an ordinary Python source, wired into
`run_personal` behind `PERSONAL_USE_WAAS` (on by default). It needs no account
and no browser, so **you do not crawl the board**: the rows are in the queue
when you start.

```bash
.venv/bin/python -m jobbot.waas_source jobs --limit 20   # what discovery will emit
.venv/bin/python -m jobbot.waas_source stats             # the account-gated gap
```

`curl https://www.workatastartup.com/jobs` returns **HTTP 406 with an empty
body**, which reads like a block or a login wall. It is only header rejection
(Obstacle 1). With a browser `User-Agent` and an `Accept: text/html` header
the same URL returns 200, and every page is **server-rendered**, carrying the
whole view as JSON in an Inertia `data-page` attribute.

What that JSON gives, per posting: `id`, `title`, `jobType`, `location`,
`salaryRange`, `equityRange`, `skills`, `minExperience`, `sponsorsVisa`, the
full `descriptionHtml`, `interviewProcessHtml`, the company's batch and
one-liner, and the posting's own `customQuestions`. The source folds the
skills, the experience line, the interview process and the application
questions into `description`, so the ranker and you both see them before a
form is opened.

## What the public slice is, and is not

Each role filter returns ~25–30 postings. The page also reports the true
totals (thousands of engineering roles) and says the rest are "behind a free
account". Crawling the `eng`, `science`, `product` and unfiltered feeds
yields on the order of 100 distinct postings, which the source's filters cut
by about 40%.

So this is a small, honest window: complete postings, but not the board.
`stats` sizes what is behind the wall: of the YC companies hiring, only a
small fraction are on a Greenhouse / Ashby / Lever board that discovery
already reaches. Reaching the rest needs a signed-in account.

## Two posting fields that matter more than the description

**`sponsorsVisa` is not a sponsorship verdict, and never drops a row.** Almost
every public posting says `US citizen/visa only`; a few say `US
citizenship/visa not required`. Read literally, the common value means
*citizen **or** visa holder*. It is neither a refusal to sponsor nor a
citizenship requirement. Only a posting's own refusal / citizenship /
clearance language may drop a row (a company-level label once dropped roles
at an employer with many H-1B filings). The source carries the value through
as `READ THE POSTING (WaaS visa field: …)`. **Read the description before you
decide anything about sponsorship**, and if the description itself refuses
sponsorship where the candidate needs it (`work_authorization.US`), that is a
real `ineligible`.

**`minExperience` is structured, so seniority is filtered before ranking.**
The source drops 4+ years and above and keeps "Any (new grads ok)", "1+" and
"3+". On a typical crawl that removes about a quarter of the rows. This is the
one place the pipeline gets seniority for free; on other portals the same
information costs worker attempts when a form turns out to want "6+ years".
If a posting still turns out to want a senior engineer, park it as usual.

## Profile and resume

A WaaS row is applied with whatever `application_profile` the slice row
carries (usually `full_time`): its `expected_graduation`,
`returning_to_school`, `start_date` and `resume_pdf`, exactly as on any other
portal. If a form and the uploaded resume would disagree on the graduation
date, park.

## The founder note and custom questions

Most applications want a short note to the founders, and many postings add
their own questions (`customQuestions`, already in the row's `description`).

- Use **only** approved text from `profile/free_text_answers.md`, verbatim,
  choosing the answer that fits the question. A candidate who wants WaaS
  applications to go out should keep a general founder note there.
- A custom question that no approved answer fits **parks**, quoting the
  question. Never write a new note and present it as the candidate's.
- "I have used your product since launch", "I have always wanted to work in
  robotics", "I met your founder" are inventions, and they become lies the
  moment the founder replies. These companies are small enough that the
  founder reads every note personally, so an unsourceable claim is likelier
  to be caught here than anywhere else.
- The company's one-liner and description are facts about *them*. They are
  not evidence of anything about the candidate.

## Confirming a submission

WaaS shows the application under **My Applications**, and the role's button
flips to applied.

- Read `body.innerText` after the click. Never `browser.wait(for:"text")`: it
  returns success for text that is not on the page.
- Record every outcome as your worker prompt shows (claims file and attempts
  ledger). Only the verifier promotes a claim to `sent.jsonl`; you cannot
  write it, and a code-enforced hook denies the attempt.
- Evidence for a claim is the My Applications row or the applied state,
  quoted.

## Account

One account, not per company: WaaS is a single YC login.

- Accepting YC's terms is part of signup and is authorised.
- **A CAPTCHA still parks**, mid-signup included.
- An emailed verification code to the candidate's own inbox may be read from
  Gmail and entered. That is the only carve-out.
- Never type an invented password or call `security` by hand (Obstacle 4).

## Tabs

One tab group (`WaaS`, yellow), retitled `WaaS · <Company>` while working and
`WaaS · PARKED <Company>` where you park, with the tab left open. Never touch
another portal's tabs.

## Budget

`PORTAL_BUDGETS["waas"]` in `jobbot/orchestrator/contracts.py` is
deliberately small for a portal that has never landed a submission. Raise it
once a night has.

---

## Obstacles

### Obstacle 1 — HTTP 406 is header rejection, not a block or a login wall

`curl` with no `User-Agent` gets **406 Not Acceptable** and an empty body from
every path on this host. It looks like bot blocking or an auth wall and is
neither. Send a browser `User-Agent` plus
`Accept: text/html,application/xhtml+xml` and the same URL returns 200.
`jobbot.waas_source.HEADERS` is the working set. Do not conclude from a 406
that the board is down, and do not conclude from a 200 on `/companies` that
postings are readable there: that page *is* client-rendered. `/jobs/v2` and
`/jobs/<id>` are not.

### Obstacle 2 — `/api/companies` is not an endpoint, and the mirror has no jobs

`https://www.workatastartup.com/api/companies` returns YC's 404 page. There is
no documented public WaaS API. The only public mirror is
`yc-oss.github.io/api`, which has `companies/*.json` and `tags/*.json` and
**no** jobs endpoint (see its `meta.json`). Job data comes from the rendered
pages' `data-page` JSON.

### Obstacle 3 — parsing `data-page` needs `[^"]*`, not `.*?`

The attribute value is HTML-escaped, so it contains no literal `"` and the
attribute ends at the first one. A lazy `data-page="(.*?)"\s*>` capture runs
past the attribute into later markup and the JSON then fails with
`Extra data: line 1 column 23212`. Use `data-page="([^"]*)"` and
`html.unescape`. There is more than one `data-page` in the document.

### Obstacle 4 — `jobbot.accounts` cannot create a WaaS account

**Symptom:** "Apply to this role" in a logged-out browser redirects to
`account.ycombinator.com/?continue=…/application?signup_job_id=<id>` with a
signup form: first name, last name, email, **username**, password (no CAPTCHA
seen; none attempted past the form). `jobbot.accounts lookup|new` answers
`no account tenant for '<url>' (portal=waas)`, because
`accounts.service_name()` raises when `portals.tenant_of()` is empty, and it
is empty for `waas`.

**Fix needed in code or by the candidate (not by a worker):** either make
`accounts.service_name` return `jobbot.ycombinator.waas` for portal `waas`,
or have the candidate create the YC account and sign BrowserOS neo in. The YC
**username** is also a fact `answers.yml` does not hold today; the candidate
must choose it. Until one of these happens every WaaS row parks at the apply
step, and re-confirming that each night adds nothing: park with the reason
"WaaS: no YC account (workatastartup.md Obstacle 4)" and move on.
