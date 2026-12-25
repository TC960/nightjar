# LinkedIn Jobs — searching and applying

This covers the **Jobs tab** (`linkedin.com/jobs/`), not the feed. Feed
scanning is low yield: two scans once produced one marginal posting. Use the
Jobs tab.

LinkedIn is read-only for agents except Easy Apply. Never message, connect,
follow or post as the candidate (AGENT-RULES).

## The most important thing

**Most LinkedIn postings are not LinkedIn applications.** Read the job header:

| Header text | What it means | What to do |
|---|---|---|
| `Easy Apply` | Submits through LinkedIn | See "Easy Apply" below |
| `Responses managed off LinkedIn` | Redirects to the company's real ATS | **Follow the link and use the ATS playbook** |

Agents have recorded postings as "LinkedIn Easy Apply" whose Apply link
actually resolved to a company careers page carrying `gh_jid=<id>`, which is
a **Greenhouse** posting with a full playbook.

### Always unwrap the Apply link before deciding anything

The Apply control is an `<a>`, not a button, and its href is a LinkedIn
safety redirect. Extract the real destination:

```js
const a = [...document.querySelectorAll('a')].find(e =>
  /^Apply\b/i.test((e.textContent||'').trim()) && e.textContent.trim().length < 30);
decodeURIComponent(new URL(a.href).searchParams.get('url'));
```

Then classify the destination:

- contains `gh_jid=<id>` or `greenhouse.io` → Greenhouse. Open the public
  form `https://job-boards.greenhouse.io/<board>/jobs/<id>` and follow
  `greenhouse.md` (the old `my.greenhouse.io/jobs/...` shortcut no longer
  renders a form). The board slug is usually the company name lowercased;
  confirm with `https://boards-api.greenhouse.io/v1/boards/<slug>/jobs`
  returning 200.
- `jobs.ashbyhq.com` → follow `ashby.md`
- `jobs.lever.co` → follow `lever.md`
- `*.myworkdayjobs.com` → Workday; needs an account for that tenant, which the
  agent creates per `accounts.md`
- anything else → new portal: copy `_template.md` and write a playbook.

**This is the point of searching LinkedIn at all:** it is a better index than
the board crawl, but the application itself should almost always happen on an
ATS we already know.

## Searching

Filters live in the UI: Date posted, Experience level, Location.

**Do not put a year in the query.** "software engineer new grad <year>" with a
past-week filter returned **0 results** three times in a row. Postings rarely
carry the year in the title. Filter by Experience level instead and read the
term from the posting body.

Query terms that work:

    software engineer intern
    software engineer new grad
    machine learning intern
    data science intern
    AI engineer intern
    new grad software

Set: Date posted = Past week · Experience level = Internship and/or Entry
level (per the countries' `job_types` in `search.yml`) · Location = each
country in `search.yml` `countries`.

**Then filter the results by relevance yourself.** A broad search returns
noise: one run produced a school district data coordinator, a fashion
retailer's fall intern, a GTM partnerships role, and three senior or
principal positions, out of 21 recorded. Only 3 were usable. Check the title
matches the role domains in `search.yml` and the level is intern or new grad
before recording anything.

## Easy Apply

Only for postings that genuinely say `Easy Apply`.

**What it sends is different.** Easy Apply submits the candidate's LinkedIn
profile plus whatever resume is attached in the flow. It does NOT go through
the tailored per-job pipeline. Attach the row's `resume_pdf` explicitly at the
resume step rather than letting LinkedIn reuse an older upload.

Flow: click `Easy Apply`, a modal opens with one to four steps
(contact → resume → screening questions → review), each with `Next`, ending
in `Submit application`.

Screening questions are the risk. They are often numeric ("years of
experience with Python") or yes/no about authorization, and they carry the
same rules as any other form:

- work authorization: from `answers.yml` `work_authorization.<country>` for
  the posting's country
- never select "authorized for any employer" unless `authorized_any_employer`
  is true
- years of experience: answer from the resume, never inflate
- anything you cannot source: STOP, do not guess

**Verify before submitting** that the modal's resume step shows the row's
resume file. LinkedIn silently reuses the last resume uploaded to the
account, which may be an old version.

---

## Obstacles

### Obstacle 1 — the job page renders empty on first load

`document.body.innerText.length` is under 600 for several seconds while the
React app boots. Poll until it exceeds ~800 before reading anything, or you
will conclude the posting does not exist.

### Obstacle 2 — "Apply" is a link, not a button

`querySelectorAll('button')` filtered on "apply" returns an empty list on a
job page. The control is an `<a>`. Query both.

### Obstacle 3 — agents mislabel external postings as Easy Apply

Seen across several postings in one session: the agent recorded "LinkedIn
Easy Apply" without checking the header or unwrapping the link, and at least
one was really Greenhouse.

**Never record the portal from the search results card.** Open the posting,
read the header line, unwrap the Apply href, and record what the destination
actually is.
