# Direct Workday discovery

`jobbot/workday_source.py`, added 2026-09-27. Read-only: it never signs in,
applies or submits.

## Why

Until 2026-09-27 a Workday job reached the pipeline only through a community
list (Simplify, SpeedyApply, zshah): company, title, link, **no description**.
The ranker scored those on the title alone, so a new-grad req at NVIDIA or
Adobe came back at 0-25 "cannot verify". Workday postings are, if anything,
the more reliable ones (large established employers); they must not be ranked
low for want of text, and ranking happens only **after** the full posting has
been read.

So discovery now reads Workday career sites directly, and every Workday row
that reaches `ranker.score_jobs` carries its full posting whenever one is
obtainable.

## The API (verified live 2026-09-27)

Every career site `https://{tenant}.wd{N}.myworkdayjobs.com/{site}` is served by
two public, unauthenticated JSON endpoints:

| Call | Request | Response |
|---|---|---|
| search | `POST https://{host}/wday/cxs/{tenant}/{site}/jobs` with `{"appliedFacets":{}, "limit":20, "offset":n, "searchText":"..."}` | `total` (**first page only**, 0 on later pages; capped at 2000), `jobPostings[]`: `title`, `externalPath`, `locationsText` ("US, CA, Santa Clara" or "3 Locations"), `postedOn` ("Posted 4 Days Ago"), `bulletFields[0]` = req id |
| detail | `GET https://{host}/wday/cxs/{tenant}/{site}{externalPath}` | `jobPostingInfo`: `title`, `jobDescription` (HTML), `location`, `additionalLocations`, `startDate` (ISO), `timeType`, `jobReqId`, `externalUrl`, `country.id` |

- `limit` is capped at 20. Results are relevance-ordered when `searchText` is set.
- A wrong **site** answers 404 (a few tenants answer 401); a wrong **tenant or
  data-centre host** answers 422.
- The other host shape, `wd5.myworkdaysite.com/recruiting/{tenant}/{site}`, uses
  the same API at `https://wd5.myworkdaysite.com/wday/cxs/{tenant}/{site}`.
- Site names are case-insensitive (`external_experienced` works for Adobe).
- `country.id == bc33aa3152ec42d4995f4791a106ed09` is the United States on every tenant.

## The registry: `jobbot/workday_tenants.json`

Versioned (it is in git, unlike `data/`). One entry per **(host, site)**; a
tenant with several career sites (Salesforce: `External_Career_Site`,
`Futureforce_Internships`, `Futureforce_NewGradRoles`) has several entries.

```json
{"version": 1, "about": "...", "tenants": [
  {"tenant": "nvidia",
   "host": "nvidia.wd5.myworkdayjobs.com",
   "site": "NVIDIAExternalCareerSite",
   "company": "NVIDIA",
   "source": "queue",
   "added": "2026-09-27",
   "status": "ok",
   "checked": "2026-09-27",
   "jobs_total": 2000}
]}
```

| Field | Meaning |
|---|---|
| `tenant` | First host label, or the path segment after `/recruiting/` on myworkdaysite hosts. Lower case. The account boundary (`portals.tenant_of`). |
| `host` | Full host, lower case: `{tenant}.wd{N}.myworkdayjobs.com` or `wd{N}.myworkdaysite.com`. |
| `site` | The career-site path segment, as the employer spells it. |
| `company` | Display name used on rows. It is also the sponsorship-lookup key, so use the name the H-1B data uses. |
| `source` | Where the entry came from. Free text; the known values set the crawl order: `accounts`/`sent`/`attempts` (0) < `queue` (1) < `curated` and **anything unknown** (2) < `speedyapply`/`zshah`/`ambicuity` (3) < `simplify` (4). |
| `status` | `ok`, `dead` (404/422 when verified; never crawled), or `unchecked` (crawled). |
| `jobs_total` | Postings when last verified. `0` = empty site, skipped until re-verified; `null` = never checked, crawled. |
| `enabled` | Optional. `false` skips the entry without deleting it. |

### Adding tenants (for the company-universe agent and anyone else)

Programmatically, merge without clobbering existing entries:

```python
from jobbot import workday_source as wd
e = wd.make_entry("https://acme.wd1.myworkdayjobs.com/en-US/External/job/x/y_R1",
                  company="Acme Corp", source="h1b-sponsors")   # any posting or site URL
# or: wd.make_entry("acme.wd1.myworkdayjobs.com", site="External", company="Acme Corp", source="fortune500")
wd.verify([e], only_unchecked=False)      # optional: sets status/jobs_total with one request
wd.add_tenants([e])                       # dedupes on (host, site), case-insensitive; saves
```

From the shell:

```bash
.venv/bin/python -m jobbot.workday_source add acme.wd1.myworkdayjobs.com External "Acme Corp" --source h1b-sponsors
.venv/bin/python -m jobbot.workday_source probe acme "Acme Corp" --add   # finds host + site by probing
.venv/bin/python -m jobbot.workday_source seed --repo . --verify  # re-mine Workday URLs found on disk
.venv/bin/python -m jobbot.workday_source verify [--all]
```

`probe` finds the data centre with one request per host (422 → wrong host,
404/401 → right host) and then tries common site names. Most large employers'
site names are not guessable (`NVIDIAExternalCareerSite`, `WalmartExternal`);
a URL from the employer's careers page is always better than a probe.

### What the seed contains

The committed registry was mined from every Workday URL in the community
feeds (Simplify, SpeedyApply, zshah, ambicuity), a curated check of large US
employers and an earlier seed list (`source: seed`), then verified live: about 1,750 sites across 1,500 tenants, of
which a few dozen were dead. `seed --repo .` re-mines URLs from your own files
on disk (the queue, `sent.jsonl`, the attempts ledger, `accounts.jsonl`, the
raw feed data) and merges anything new. Probing guessed tenant names finds
little: most large employers either are not on Workday under their brand slug
or use a site name that cannot be guessed (a tenant can exist on wd5 under no
common site name). Add those from a real careers-page URL.

## The crawl

Per registry entry (`status != dead`, `jobs_total != 0`), in priority order
with a daily rotation inside each priority (so a budget cut does not starve
the same tenants every night):

1. `POST /jobs` with an empty search: proves the site is up, gives its size.
2. Site with ≤ `WORKDAY_LIST_ALL_MAX` (100) postings: list it in full (≤ 5
   pages). Larger: one search per `WORKDAY_SEARCH_TERMS` term, up to
   `WORKDAY_MAX_PAGES` (3) pages, stopping a term at the first page that adds
   no new candidate. Deduped by `externalPath`.
3. **Title prefilter** (`title_rank`): 2 = an intern/new-grad keyword AND a
   target role domain (so "Merchandising Intern" is not fetched); 1 = an
   engineering/data title in a target domain with no seniority marker that
   names the entry level ("Software Engineer I", "Associate Data Scientist",
   "... New College Grad"). An unlevelled "Software Engineer" at a large
   employer is usually a mid-level req and is not fetched. Listing location
   must be in one of your countries (`search.yml` `countries`) or undecided
   ("3 Locations").
4. **Detail fetch** for candidates, labelled ones first, up to
   `WORKDAY_MAX_DETAILS_PER_TENANT` (40). Country check on `country.id`
   (`country.id == bc33aa3152ec42d4995f4791a106ed09` is the US; the UK is
   matched on its alpha-2 code `GB` / "United Kingdom"), falling back to
   `additionalLocations`. Cached in `data/workday_cache.jsonl` (keyed
   by `portals.job_key`), reused for `WORKDAY_CACHE_DAYS` (7); a posting
   outside your countries is cached as such and not re-fetched.
5. Postings whose start date is older than `WORKDAY_POSTED_WITHIN_DAYS` (60)
   are dropped. Wider than the ATS 30 days: large employers keep new-grad and
   intern reqs open for months.

Politeness reuses `ats_client`'s machinery: its `_HostGate` (at most
`WORKDAY_PER_HOST` = 2 requests in flight per host, 0.2-0.6 s jittered gap
between starts), its `_backoff` (exponential, full jitter, honours
`Retry-After`) and retry set (connection errors, timeouts, 408/425/429, 5xx),
and its User-Agent and no-cookie policy. `WORKDAY_WORKERS` (16) tenants run at
once. The one thing not shared is the `requests.Session` object: ats_client's
is pooled for its three API hosts (`pool_connections=8`), and ~1,600 Workday
hosts through an 8-pool LRU would pay a fresh TLS handshake on almost every
request. The crawl stops starting new work at `WORKDAY_TIME_BUDGET_SEC`
(1500 s).

Dead sites: a site answering 404/422 is recorded in `data/board_health.json`
(kind `wd`, slug `host/site`) exactly like a dead Greenhouse slug: dead after
404s on 3 separate nights, skipped, rechecked weekly, revived by one success.

One summary line per run:

```
[workday] tenants <ok> ok / <failed> failed / <n> skipped (budget) of <live>; <n> searches,
          <n> postings seen, <n> candidates, <n> details fetched, <n> cached;
          <n> row(s) with descriptions in <s>s
```

## Rows

Same shape as `ats_client`'s normalized jobs, so `discover_rows` treats them
like any other source:

| Field | Value |
|---|---|
| `job_id` | `wd::{tenant}::{jobReqId}` |
| `source` / `portal` | `workday` / `workday` |
| `apply_url` | the public posting (`externalUrl`), which the Workday apply workers already handle |
| `date_posted` | ISO date (`startDate`, else derived from "Posted N Days Ago") |
| `description` | the full posting as plain text; `description_source` = `workday_cxs` |
| `commitment` | `timeType` ("Full time") |
| `req_id`, `workday_tenant` | for dedup against community copies |

## In `run_personal`

- `discover_rows` merges the direct rows after the community lists and first
  **drops every community copy of a directly crawled posting** (same
  `portals.job_key`, or same tenant + req id parsed from the URL), so the row
  with the description always wins.
- Direct Workday rows with a level-one title but no intern/new-grad keyword
  are admitted by `early_career.admit` (source `workday` only; community
  Workday rows are unchanged). They are marked `unlabeled_level`, and the
  ranker applies its ">2 years of experience → ≤20" rule to the description.
- **Scrape, then rank.** `ranker.fill_descriptions(kept)` runs right before
  `ranker.score_jobs`. Greenhouse / Ashby / Lever rows go to the public boards
  as before; every Workday row still without a description goes to
  `workday_source.fill_descriptions` (one CXS detail request per posting,
  sharing the crawl's cache). `description_source` ends up `workday_cxs` for
  both direct and filled Workday rows. Only a posting that genuinely cannot be
  fetched (closed, unparseable URL, timeout) keeps `description_source:
  "none"` and is scored on the ranker's no-description neutral prior.

Off switch: `PERSONAL_USE_WORKDAY=0`. Tests: `tests/test_workday_source.py`
(mocked HTTP; `_http` refuses the network under any test runner).
