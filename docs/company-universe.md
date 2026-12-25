# Company universe — established companies and H-1B sponsors

Written 2026-09-27. Code: `jobbot/lca.py`, `jobbot/company_universe.py`.
Data: `jobbot/company_universe.json`, `jobbot/company_lists.json`,
`jobbot/universe_slugs.json`; Workday sites go into `jobbot/workday_tenants.json`.

## Why

Board discovery had two inputs: job URLs in community feeds (Simplify,
SpeedyApply, zshah, ambicuity) and VC / accelerator portfolios. Both lean to
startups and to companies that already post where the feeds look. Large and
established employers were under-covered, and nothing in discovery asked the
question that matters most for a US candidate who will need visa sponsorship:
**who actually files H-1B paperwork for software, data and ML roles?**

The DOL LCA disclosure file answers that directly. Every H-1B petition needs a
certified Labor Condition Application first, and the LCA carries the SOC
occupation code, the wage level and whether the worker is placed at a client.
So the employer list doubles as sponsorship evidence.

## Sources

| Source | What | Where it lives |
|---|---|---|
| `dol_lca_fy2026q3` | DOL OFLC LCA disclosure, FY2026 Q1–Q3 (Oct 2025 – Jun 2026, cumulative), 1,032,735 rows. Certified H-1B LCAs (incl. "Certified - Withdrawn") in tech SOC codes 15-11xx, 15-12xx, 15-2051, 15-2041, 15-2031. Employers with **>= 3** such LCAs (`MIN_LCA`) after merging legal entities by brand. | aggregated by `jobbot.lca`; counts are fields on each company |
| `sp500` | S&P 500 constituents, Wikipedia, fetched 2026-09-27 | `jobbot/company_lists.json` |
| `curated:*` | Hand list with domains: big tech, large tech / AI, fintech + banks, quant / trading | `jobbot/company_lists.json` |
| USCIS | Petition approvals FY2021–23 (`jobbot/data_h1b.json`), attached as `uscis_approvals_fy21_23`; not a source of companies | existing snapshot |

Not used: the Nasdaq-100 Wikipedia page no longer carries a constituents
table (and nearly all of it is in the S&P 500); Fortune 500 has no free
machine-readable list; Built In / Levels.fyi lists are client-rendered.

### Getting a fresh LCA file

dol.gov is behind Akamai and returns 403 to scripted clients even with a
browser User-Agent (checked 2026-09-27). Download through a real browser
(BrowserOS works): <https://www.dol.gov/agencies/eta/foreign-labor/performance>
→ "LCA Programs" → `LCA_Disclosure_Data_FY<year>_Q<n>.xlsx`. Then:

```bash
.venv/bin/python -m jobbot.lca ~/Downloads/LCA_Disclosure_Data_FY2026_Q4.xlsx \
    --out data/lca_FY2026Q4.json --label FY2026Q4          # ~4 min, streams 1.6 GB of XML
.venv/bin/python -m jobbot.company_universe build --lca data/lca_FY2026Q4.json
.venv/bin/python -m jobbot.company_universe detect          # cached 14 days in data/universe_probe_cache.json
.venv/bin/python -m jobbot.company_universe report
```

`build` keeps earlier detection results for companies whose key did not
change. `detect` is resumable: it saves the probe cache every 200 companies.

## Per-company fields

| Field | Meaning |
|---|---|
| `name`, `key`, `aliases` | Display name; brand key (legal suffixes and entity words such as "Services", "Platforms", "America" stripped, d/b/a trade name preferred); keys of index/curated names joined onto this employer |
| `legal_names` | Up to 3 LCA employer names merged into it (Amazon.com Services + AWS + Amazon Development Center …) |
| `domain` | Curated domain, else the LCA point-of-contact email domain when it plausibly belongs to the employer (law-firm and free-mail domains are dropped) |
| `h1b_lca_tech` | Certified H-1B LCAs in tech SOC codes, FY2026 Q1–Q3 |
| `h1b_lca_level12` | Of those, prevailing-wage level I or II — the entry-level / new-grad signal |
| `third_party_share`, `staffing_like` | Share placed at a client site; `staffing_like` when >= 0.35 (IT staffing / outsourcing) |
| `uscis_approvals_fy21_23` | From the older USCIS snapshot |
| `ats`, `board`, `ats_evidence`, `ats_jobs`, `already_crawled` | Detection result (below) |

## Detection

Cheapest evidence first, every request through one polite client (<= 3
concurrent per host, 50–300 ms jitter, back-off on 429/503, results cached):

1. **feed** — the company's own postings in the local feeds name the ATS.
   When that ATS is not Greenhouse/Ashby/Lever, no API probes are spent.
2. **api** — Greenhouse, Ashby and Lever public APIs with slug candidates from
   the name and domain. A board is accepted only when it identifies as the
   company: Ashby's `publicWebsite` must equal the company domain when both
   are known; otherwise the board's name must have the same brand key (or an
   alias), or be a distinctive leading word that is also the domain label
   ("Crusoe" for Crusoe Energy Systems / crusoe.ai). Lever needs the slug to be
   the company's name, the name to appear in posting text, and a known
   domain's label to equal the slug.
   This is stricter than `portfolio_discovery.name_matches` on purpose: the
   first pass accepted Ashby's "genesis" board for Genesis Corp, a staffing
   firm.
3. **careers** — the careers page (`/careers`, `careers.`, `/jobs`, `jobs.`) is
   scanned for ATS links. A Greenhouse/Ashby/Lever board found there is
   trusted (it is the company's own page) once it has jobs; a Workday site is
   confirmed through its public CXS endpoint
   (`POST https://<host>/wday/cxs/<tenant>/<site>/jobs`).
4. **known** — nine custom career sites of the largest sponsors (Amazon,
   Google, Meta, Apple, Microsoft, Tesla, ByteDance, TikTok, Netflix) are
   recorded by hand; a careers scan cannot classify them (Microsoft's
   `/careers` redirects to Bing).

Staffing-like employers are probed and scanned like everyone else, last in the queue (their careers pages are slow).

## How it reaches the pipeline

- `board_discovery.greenhouse_boards()` / `lever_boards()` / `ashby_boards()`
  now also merge `jobbot/universe_slugs.json` (after the Simplify caches and
  `data/portfolio_slugs.json`; the dead-board list still applies). Only boards
  with at least one open job are written.
- Workday sites are merged into the direct Workday discovery's registry,
  `jobbot/workday_tenants.json` (docs/workday-discovery.md), with
  `workday_source.add_tenants`: source `company_universe:careers` or
  `company_universe:feed`, status `ok` + `jobs_total` when the CXS endpoint
  answered with postings during detection, otherwise `unchecked` for the
  crawler to verify. Sites already in the registry are skipped entirely, so
  no existing entry is changed.

## LCA data is for finding companies, never for filtering them

Cast the net wide, then let each posting decide. The LCA counts decide which
employers enter the universe (>= MIN_LCA filings) and order the report.
Nothing in the pipeline (classify, rank, the queue, apply) reads
`h1b_lca_tech`, `staffing_like` or any other universe field. Staffing-like
employers are probed and scanned like everyone else. Sponsorship is still
decided only by the posting's own text: a company-level signal never drops a
job (`docs/countries.md`, "Sponsorship screen").

## New portals: SmartRecruiters and Workable (discovery only)

`ats_client` now fetches two more public APIs, through the same pooled
session, per-host limits, retries and `board_health` dead-slug tracking as
Greenhouse / Lever / Ashby:

| Kind | Endpoint | Notes |
|---|---|---|
| `sr` SmartRecruiters | `GET api.smartrecruiters.com/v1/companies/{id}/postings?limit=100&offset=N`, then `/postings/{postingId}` for the text | Listing has no description. Only US / remote postings with a tech-ish title are kept; descriptions are fetched for at most 80 per board, early-career titles first. Company id is case-sensitive (`LinkedIn3`, `BoschGroup`). |
| `wk` Workable | `GET apply.workable.com/api/v1/widget/accounts/{account}?details=true` | One request per board, descriptions included. |

Boards come from the feeds (`board_discovery._PATTERNS["sr"|"wk"]`, cached in
`data/sr_slugs.json` / `data/wk_slugs.json`) plus `universe_slugs.json`
(`"sr"`, `"wk"`), and `ATS_SMARTRECRUITERS_BOARDS` / `ATS_WORKABLE_BOARDS`.

**Both are OFF by default** (`SMARTRECRUITERS_DISCOVER_BOARDS=1`,
`WORKABLE_DISCOVER_BOARDS=1` turn them on). `portals.portal_of` now labels
their URLs `smartrecruiters` / `workable`, but neither is in
`portals.APPLYABLE` or `orchestrator.contracts.PORTALS`: with the flags on, the
rows would be ranked and queued and then sit there, because no worker is
started for them. Turn a flag on together with the apply support below.

iCIMS and Jobvite were **not** implemented: neither has a clean public JSON
feed. iCIMS portals (`careers-<co>.icims.com/jobs/search?in_iframe=1`) are
paginated HTML; Jobvite's XML feed needs a per-company numeric id that is not
in the public URL, otherwise `jobs.jobvite.com/<co>/jobs` is HTML.

### What applying on each new portal needs

Discovery alone submits nothing. For each portal, before its flag is turned on:

| Portal | Account? | Needs |
|---|---|---|
| SmartRecruiters | No (guest apply) | a playbook, `docs/playbooks/smartrecruiters.md`, not written yet (one-click form at `jobs.smartrecruiters.com/oneclick-ui/...`, resume upload + parse, screening questions, occasional reCAPTCHA → park); add to `portals.APPLYABLE` and `orchestrator.contracts.PORTALS` so a smartrecruiters worker + tab group runs; verifier evidence rule (confirmation email from smartrecruiters.com, or the post-submit page text); `portals.job_key` for `jobs.smartrecruiters.com/<co>/<id>`; `early_career.PORTALS` if unlabeled roles should be admitted |
| Workable | No | a playbook, `docs/playbooks/workable.md`, not written yet (`apply.workable.com/j/<code>/apply`, resume autofill, custom questions, Cloudflare/hCaptcha → park); same APPLYABLE / PORTALS / worker / verifier (confirmation from workablemail.com) / job_key changes |
| iCIMS | Yes, per tenant (like Workday) | an HTML discovery source first; `jobbot.accounts` tenant support (`jobbot.<tenant>.icims` in the Keychain), multi-page wizard playbook, verifier rule |
| Jobvite | No | an HTML discovery source first; playbook, worker, verifier rule |
| Workday | Yes, per tenant | already applyable and directly discovered (`workday_source`); this work only adds sites to its registry |

## Results, first run (2026-09-27, LCA FY2026 Q1–Q3, MIN_LCA 3)

**10,122 companies.** By source (a company can have several): DOL LCA 9,804 ·
S&P 500 500 · curated 308 (tech 142, big tech 59, fintech 54, quant 53).
1,464 of them are named somewhere in the community feeds; **8,537 are new to
the pipeline** (in no feed, on no board the crawl already reads).

ATS detection, all 10,122:

| ATS | Companies | Tech LCAs at those companies |
|---|---:|---:|
| unknown (no domain, no board found) | 4,633 | 78,129 |
| careers page answered, no ATS link (custom / JS-rendered) | 2,970 | 48,900 |
| Workday | 813 | 32,264 |
| known custom sites (Amazon, Google, Meta, Apple, Tesla, ByteDance, TikTok) | 7 | 30,344 |
| Greenhouse | 568 | 9,489 |
| Oracle Cloud HCM | 145 | 8,263 |
| Eightfold (incl. Microsoft, Netflix) | 32 | 6,763 |
| iCIMS | 147 | 3,668 |
| Ashby | 303 | 3,209 |
| SmartRecruiters | 73 | 3,032 |
| SuccessFactors | 74 | 2,585 |
| Avature | 16 | 1,656 |
| Lever | 95 | 1,176 |
| Taleo 36 · ADP 43 · UltiPro 46 · Workable 24 · Jobvite 23 · Rippling 25 · BambooHR 22 · Paylocity 18 · Dayforce 9 | | 2,428 |

Added to the crawl (`jobbot/universe_slugs.json`, boards with >= 1 open job):
Greenhouse 543 (**247 new**), Ashby 285 (**119 new**), Lever 87 (**35 new**)
against the current 1,082 / 1,076 / 403 lists; SmartRecruiters 69 and
Workable 24 (all new, crawled only when their flags are on).
Workday: 749 sites detected (719 with open postings); **113 were new to
`jobbot/workday_tenants.json`** (registry had 1,748) and were added, 112 of
them verified with open postings — 108 found on company careers pages.

Examples of new crawlable boards (LCA count): Riot Games 56 (gh riotgames),
CoreWeave 53, BILL 49, Roku 42, Moloco 42, Fireworks.ai 37 (ashby), Luma AI 32,
Toast 28, Reflection AI 26, Thinking Machines Lab 24, ZoomInfo 23, Akuna
Capital 21, Wayve 21, Tower Research 17, AQR 11, Jump Trading, Squarepoint.

### Known gaps

- 4,633 "unknown" are mostly small LCA filers with no usable domain (the
  point-of-contact email was a law firm or free mail) and no board under a
  guessable slug. Guessing `<name>.com` was rejected: a wrong domain would
  attach someone else's ATS to the company.
- Big employers still unknown (no domain or a bot-blocked careers page):
  Deloitte, Citibank, PwC, CVS, GEICO, FedEx, SAP, Charter, Optum. Adding
  their domains to `company_lists.json` and re-running `detect` would fix
  most.
- Brand merging is by name: distinct legal entities that share a brand are
  summed (Amazon.com Services + AWS + Amazon Development Center), and a few
  real matches stay split (Comcast Cable Communications vs Comcast).
- `MIN_LCA` 3 covers 9,804 employers; the LCA file has 24,982 with at least
  one certified tech LCA. `build --min-lca 1` then `detect` would roughly
  double detection time (~1 h per 5,000 companies with 16 workers).

## Next integrations, by value

1. **Workday** — 813 universe companies, 32k tech LCAs, and already
   applyable. Direct discovery (`workday_source`) now crawls it, with the
   113 sites added here.
2. **Oracle Cloud HCM (Candidate Experience)** — 145 companies / 8.3k LCAs
   (JPMorgan, Goldman, Oracle, Uber, Hexaware). A public JSON endpoint exists
   (`<host>/hcmRestApi/resources/latest/recruitingCEJobRequisitions`), same
   shape across tenants — the best next discovery source by LCA weight.
3. **Eightfold** (Microsoft, PayPal, Netflix: 6.8k LCAs from 32 companies) —
   `<tenant>.eightfold.ai/api/apply/v2/jobs` is public per tenant.
4. SmartRecruiters and Workable are implemented (above) but are worth less
   by this measure (3.0k and 0.3k LCAs); iCIMS (3.7k) needs HTML scraping.
5. The custom career sites of Amazon / Google / Meta / Apple (30k LCAs, more
   than every non-Workday ATS combined) each need their own client; Amazon's
   `amazon.jobs/en/search.json` is the cheapest.
