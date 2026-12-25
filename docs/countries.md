# Countries: where to search, and how each one is answered

The pipeline can search more than one country, and it answers each country's
work-authorization questions separately: someone can need visa sponsorship in
one country and have the full right to work in another. Supported today:
**US** and **UK**.

## Configure

Two blocks in your profile, one per country.

**`profile/search.yml` `countries`**: what to look for in each country.

```yaml
countries:
  US:
    job_types: [newgrad, internship]
    role_domains: [SWE, AI, DSAE]
  UK:
    job_types: [newgrad]
    role_domains: [SWE, AI, DSAE]
```

- `job_types`: `newgrad` (full-time, early career) and/or `internship`.
- `role_domains`: `SWE` (software), `AI` (ML / AI engineering and research),
  `DSAE` (data science, analytics, data engineering), `Quant`.
- Leave a country out to stop searching it.

**`profile/answers.yml` `work_authorization.<CC>`**: the answers for that
country. Every country in `search.yml` needs one.

| Key | Form question |
|---|---|
| `authorized_to_work` | Are you legally authorized / do you have the right to work in this country? |
| `authorized_any_employer` | ...for any employer, without sponsorship, without restriction? |
| `require_sponsorship_now` | Will you need visa sponsorship to start? |
| `require_sponsorship_future` | Will you need sponsorship later? |
| `collapsed_now_or_future` | The answer to one question that asks "now or in the future" |
| `visa_status` | Your status in one sentence, for free-text boxes |
| `citizen`, `permanent_resident`, `security_clearance` | The literal questions |

`python -m jobbot.profile check` reports a country without a block.
`profile.example/` is a fictional U.S. citizen applying in the US only. The
test fixture `tests/fixtures/profiles/two_countries/` shows two countries: a
U.S. citizen who also applies in the UK, where they would need a sponsored
visa (and `intl_student/` an F-1 student who needs US sponsorship later).

## What happens to a job

1. **Which country a posting is in.** `classifier.job_country(title,
   location)` returns `US`, `UK` or nothing (dropped):
   - A location that names the US outright (", CA", "United States", a state
     name) is US, so "Cambridge, MA" and "Birmingham, AL" stay US.
   - A UK place in the location (`config.UK_LOCATION_MARKERS`: UK, England,
     London, Manchester, Edinburgh, ...) is UK, unless it sits in Canada or
     Australia (`config.UK_LOCATION_VETO`, ", ON").
   - A UK word in the title ("Software Engineer (UK)") with no place in the
     location ("Remote", empty) is UK.
   - Everything else goes through the US location allowlist.
   UK postings are only recognised while UK is one of your countries. The
   Workday crawl does the same with each posting's country field.
2. **Whether you want it.** A row is kept only if its country is in
   `search.yml` `countries`, its job type is in that country's `job_types`,
   and its role domain is in that country's `role_domains`. Market-specific
   titles count: UK "Graduate Software Engineer", "Graduate Programme" and
   "Graduate Scheme" are new-grad (`config.NEWGRAD_KEYWORDS`).
3. **Sponsorship screen.** Only in a country where you need sponsorship
   (`require_sponsorship_now` or `require_sponsorship_future` is true). There,
   a posting whose own text refuses sponsorship or requires citizenship drops
   the row. A company-level label from a community feed never drops a row: it
   is kept with `READ THE POSTING` in `sponsorship_reason`, and the apply
   worker reads the posting. In a country where you need no sponsorship,
   refusals are ignored. A required security clearance you do not hold drops
   the row anywhere.
4. **Ranking.** The ranker is told your status in the row's country, so a
   role is not marked down for sponsorship where you need none.
5. **Apply.** Every slice row carries `work_country`. Its form is answered
   from `work_authorization.<work_country>`. A question about a different
   country (a UK form asking "are you authorized to work in the United
   States?") takes that country's block if you have one, and parks if not.
   Graduation date, start date and resume follow the row's
   `application_profile` in every country.
6. **Pre-submit check.** `python -m jobbot.form_lint <answers.json> --profile
   <p> --country <CC>` checks the work-authorization answers against that
   country's block, so one country's answers can never go out on another
   country's form.

The company cap, freshness rule, do-not-apply list and dedup apply to every
country alike, and every application lands in the same `sent.jsonl` and
tracker.

## Adding a country

This is a code change, not only configuration:

1. Add the code to `profile.SUPPORTED_COUNTRIES` (`jobbot/profile.py`).
2. Teach discovery to recognise it: location markers (and a veto list for
   same-named places elsewhere) in `jobbot/config.py`, and a branch in
   `classifier.job_country`.
3. Add the market's early-career title vocabulary to
   `config.NEWGRAD_KEYWORDS` / `INTERNSHIP_KEYWORDS` if it differs.
4. Let the Workday crawl keep postings in that country
   (`jobbot/workday_source.py`, the posting's country id).
5. Add the country's right-to-work phrasing to `jobbot/form_lint.py`.
6. Add a `work_authorization.<CC>` block to a fixture profile under
   `tests/fixtures/profiles/` (tests switch to it with `tests/profiles.py`),
   and tests alongside `tests/test_countries_discovery.py` and
   `tests/test_countries_apply.py`. Add the country to the questionnaire's
   Section 4 in ONBOARDING.md.
