"""Central config: env, discovery tunables and the classifier's keyword lists.

The keyword lists below are the *tuning surface*: edit THIS block to change
what roles land in what category, not the classifier code. The classifier
just reads these lists.

Nothing here is about the applicant. Which countries, job types and role
domains to keep comes from the profile (``jobbot.profile``, search.yml).
"""

from __future__ import annotations

import os

from .models import (
    DOMAIN_AI,
    DOMAIN_AUTONOMY,
    DOMAIN_BIG_TECH,
    DOMAIN_CONSUMER,
    DOMAIN_CONSULTING,
    DOMAIN_CYBERSECURITY,
    DOMAIN_DEFENSE,
    DOMAIN_ENTERPRISE,
    DOMAIN_FINTECH,
    DOMAIN_GAMING,
    DOMAIN_HARDWARE,
    DOMAIN_HEALTHTECH,
    ROLE_AI,
    ROLE_BIOINFORMATICS,
    ROLE_CYBERSECURITY,
    ROLE_DSAE,
    ROLE_HARDWARE,
    ROLE_PM,
    ROLE_QUANT,
    ROLE_SWE,
    SIZE_LARGE,
    SIZE_MID,
    SIZE_STARTUP,
)

# Load a local .env if present (searches upward from CWD, so a .env in the repo
# parent works too). In CI this is a harmless no-op — secrets come from the env.
try:
    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True))
except Exception:  # pragma: no cover - dotenv optional at runtime
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int_env(name: str, default: int) -> int:
    try:
        return int(_env(name) or default)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    try:
        return float(_env(name) or default)
    except ValueError:
        return default


def _bool_env(name: str, default: bool = False) -> bool:
    raw = _env(name).lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    return default


# ---------------------------------------------------------------------------
# Discovery tunables
# ---------------------------------------------------------------------------

# Discovery reads the FREE public ATS APIs directly (Greenhouse/Lever/Ashby):
# no token, no per-result cost. The company lists below seed the crawl.


def _csv_env(name: str, default: str) -> list[str]:
    # Use default when the var is unset OR blank (CI passes "" for unset repo vars).
    raw = _env(name) or default
    return [s.strip() for s in raw.split(",") if s.strip()]


# ***THE COMPANY TUNING SURFACE*** — which boards we watch. Slugs come from the
# company careers URL: boards.greenhouse.io/{slug}, jobs.lever.co/{slug},
# jobs.ashbyhq.com/{Slug} (Ashby is case-SENSITIVE). Add/remove freely; if a slug
# returns nothing the company likely moved ATS — check its careers page URL.
# All slugs below were validated live against the public ATS APIs (they returned
# open roles). Refresh periodically — companies migrate ATS over time.
_DEFAULT_GREENHOUSE = (
    "databricks,stripe,datadog,mongodb,anthropic,samsara,verkada,brex,cloudflare,"
    "roblox,airbnb,elastic,janestreet,reddit,pinterest,scaleai,affirm,figma,"
    "instacart,lyft,asana,gitlab,robinhood,coinbase,flexport,sofi,nuro,faire,"
    "gusto,vercel,chime,twitch,peloton,discord,dropbox,amplitude,airtable,"
    "betterment,gemini,squarespace,calendly,baselayer"
)
_DEFAULT_ASHBY = (
    "OpenAI,Harvey,Sierra,Notion,ElevenLabs,Zip,Cohere,Ramp,Decagon,Cursor,Vanta,"
    "Replit,Perplexity,Baseten,Suno,Watershed,Modal,Linear,Substack,Browserbase,"
    # Slugs taken from live jobs.ashbyhq.com URLs, not guessed. Candid Health
    # is `candidhealth`: Greenhouse `candid` is a different company.
    "firecrawl,aiuc,candidhealth,openevidence"
)
_DEFAULT_LEVER = "spotify,ro,gopuff,swordhealth,mistral,palantir,matchgroup"

ATS_GREENHOUSE_BOARDS = _csv_env("ATS_GREENHOUSE_BOARDS", _DEFAULT_GREENHOUSE)
ATS_ASHBY_BOARDS = _csv_env("ATS_ASHBY_BOARDS", _DEFAULT_ASHBY)
ATS_LEVER_BOARDS = _csv_env("ATS_LEVER_BOARDS", _DEFAULT_LEVER)

# Union curated lists with slugs mined from Simplify public JSON.
ASHBY_DISCOVER_BOARDS = _bool_env("ASHBY_DISCOVER_BOARDS", True)
# GH discovery pulls hundreds of industrial/non-tech boards from Simplify — off by default.
GREENHOUSE_DISCOVER_BOARDS = _bool_env("GREENHOUSE_DISCOVER_BOARDS", False)
LEVER_DISCOVER_BOARDS = _bool_env("LEVER_DISCOVER_BOARDS", True)
# SmartRecruiters / Workable public job APIs (2026-09-27). Discovery only and
# OFF by default: portals.APPLYABLE has no playbook or apply worker for either,
# so their rows could be ranked but never submitted. Turn on once a worker
# exists (docs/company-universe.md lists what each needs).
SMARTRECRUITERS_DISCOVER_BOARDS = _bool_env("SMARTRECRUITERS_DISCOVER_BOARDS", False)
WORKABLE_DISCOVER_BOARDS = _bool_env("WORKABLE_DISCOVER_BOARDS", False)
ATS_SMARTRECRUITERS_BOARDS = _csv_env("ATS_SMARTRECRUITERS_BOARDS", "")
ATS_WORKABLE_BOARDS = _csv_env("ATS_WORKABLE_BOARDS", "")

# Strict ingest: drop unclassified roles, description-only guesses, non-tech titles.
STRICT_CLASSIFY = _bool_env("STRICT_CLASSIFY", True)

# Recency window in days (default 30). Set 0 for no limit.
ATS_POSTED_WITHIN_DAYS = _int_env("ATS_POSTED_WITHIN_DAYS", 30)

# ---------------------------------------------------------------------------
# OPTIONAL PAID sources via Apify (OFF by default). LinkedIn and Workday have no
# free public API, so they run through Apify actors. Each is gated by BOTH its own
# enable flag AND a token — leave a flag off (or the token empty) and that source
# is skipped, keeping the bot 100% free by default.
# ---------------------------------------------------------------------------

APIFY_TOKEN = _env("APIFY_TOKEN") or _env("APIFY_API_KEY")

# --- LinkedIn: fantastic-jobs/advanced-linkedin-job-search-api (PAY-PER-RESULT ~$1.50/1k) ---
LINKEDIN_ENABLED = _bool_env("LINKEDIN_ENABLED", False)
APIFY_LINKEDIN_ACTOR_ID = _env("APIFY_LINKEDIN_ACTOR_ID", "fantastic-jobs~advanced-linkedin-job-search-api")
LINKEDIN_TIME_RANGE = _env("LINKEDIN_TIME_RANGE", "24h")   # 1h/24h/7d/6m — align with cron
LINKEDIN_LIMIT = _int_env("LINKEDIN_LIMIT", 100)           # hard result cap == cost ceiling
LINKEDIN_TITLE_SEARCH = _csv_env("LINKEDIN_TITLE_SEARCH", "")      # optional title prefixes ('' = none)
LINKEDIN_LOCATIONS = _csv_env("LINKEDIN_LOCATIONS", "United States")

# --- Workday: fantastic-jobs/workday-jobs-scraper (PAY-PER-USAGE / compute — cheap) ---
WORKDAY_ENABLED = _bool_env("WORKDAY_ENABLED", False)
APIFY_WORKDAY_ACTOR_ID = _env("APIFY_WORKDAY_ACTOR_ID", "fantastic-jobs~workday-jobs-scraper")
# The Workday tuning surface: full board URLs, e.g.
#   https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite
WORKDAY_START_URLS = _csv_env("WORKDAY_START_URLS", "")
WORKDAY_MAX_JOBS = _int_env("WORKDAY_MAX_JOBS", 300)

# When set, run discovery + filtering but write no output files.
DRY_RUN = _bool_env("DRY_RUN", False)

# Pull company sponsorship hints from public datasets (Simplify + ambicuity).
SPONSORSHIP_LOOKUP_ENABLED = _bool_env("SPONSORSHIP_LOOKUP_ENABLED", True)
# Back-compat alias
SIMPLIFY_SPONSORSHIP_ENABLED = SPONSORSHIP_LOOKUP_ENABLED

# ---------------------------------------------------------------------------
# Classification keyword lists  ***THIS IS THE TUNING BLOCK***
# All matching is case-insensitive (the classifier lowercases before comparing).
# ---------------------------------------------------------------------------

# Step 0 — hard title drops (non-tech / recruiting / grad-school). Checked on the
# TITLE ONLY before job_type — description boilerplate must not resurrect these.
DROP_TITLE_KEYWORDS = [
    "recruiter",
    "recruiting",
    "talent acquisition",
    "people operations",
    "people ops",
    "people team",
    "human resources",
    "hr coordinator",
    "hr generalist",
    "hr business partner",
    "campus recruiter",
    "campus leader",
    "community lead",
    "university relations",
    "employer brand",
    "sourcer",
    "staffing",
    "global sourcing",
    "customer experience",
    "customer operations",
    "technical support",
    "support engineer",
    "network strategy",
    "account executive",
    "customer success",
    "account manager",
    "sales:",
    "sales project manager",
    "future opportunities",
    "sales talent",
    "early career sales",
    "privacy and civil liberties",
    "privacy & civil liberties",
    "civil liberties",
    "civil liberties engineer",
    "legal intern",
    "inside sales",
    "people strategy",
    "global trade compliance",
    "trade compliance intern",
    "deployment strategist",
    # Non-tech / industrial / ops (not SWE/AI/quant audience)
    "manufacturing",
    "machinist",
    "pilot",
    "flight test",
    "flight operations",
    "subject matter expert",
    "warehouse",
    "forklift",
    "assembly operator",
    "production operator",
    "production technician",
    "field technician",
    "maintenance technician",
    "service technician",
    "quality inspector",
    "supply chain",
    "logistics",
    "procurement",
    "facilities",
    "custodian",
    "security officer",
    "truck driver",
    "delivery driver",
    "nurse",
    "clinical",
    "pharmacist",
    "paralegal",
    "copywriter",
    "graphic designer",
    "communications manager",
    "marketing coordinator",
    "brand ambassador",
    "campus ambassador",
    "retail",
    "store associate",
    "barista",
    "food service",
    "construction",
    "carpenter",
    "electrician apprentice",
    "mechanic",
    "automotive technician",
    "hvac",
    "welder",
    "cnc operator",
    "quality engineer",  # manufacturing QA, not SWE
    "process engineer",  # chemical/manufacturing process
    "industrial engineer",
    "packaging",
    "material handler",
]

# Non-US region markers in the TITLE => drop (e.g. "China Subject Matter Expert Intern").
NON_US_TITLE_MARKERS = [
    "china",
    "chinese",
    "emea",
    "apac",
    "latam",
    "japan",
    "korea",
    "india",
    "bangalore",
    "bengaluru",
    "hyderabad",
    "pune",
    "chennai",
    "mumbai",
    "gurgaon",
    "gurugram",
    "noida",
    "new delhi",
    "singapore",
    "hong kong",
    "taiwan",
    "europe",
    "european",
    "united kingdom",
    " uk,",
    " uk ",
    "canada only",
    "mexico",
    "brazil",
    "australia",
    "germany",
    "france",
    "italy",
    "spain",
    "netherlands",
]

# Seniority / leadership in the TITLE => drop (undergrad intern/new-grad audience).
# "Member of Technical Staff" is fine — we match whole tokens, not "staff" alone.
SENIOR_TITLE_KEYWORDS = [
    "senior",
    "sr.",
    "sr ",
    "principal",
    "distinguished",
    "director",
    "vice president",
    " vp ",
    "head of",
    "chief ",
]

# PhD / postdoc roles — audience is overwhelmingly undergrad.
PHD_TITLE_KEYWORDS = [
    "phd",
    "postdoc",
    "post-doc",
    "postdoctoral",
    "doctorate",
]

# Step 1 — job_type (also the filter). Neither match in the TITLE => DROP.
# (Description-only intern/new-grad signals are ignored — too much ATS boilerplate.)
INTERNSHIP_KEYWORDS = [
    "intern",
    "internship",
    "co-op",
    "coop",
    "summer 2026",
    "summer 2027",
]

NEWGRAD_KEYWORDS = [
    "new grad",
    "new graduate",
    "recent graduate",
    "early career",
    "entry level",
    "entry-level",
    "university graduate",
    "campus",
    "class of 2026",
    "class of 2027",
    "2026 grad",
    "2027 grad",
    # UK new-grad titles (2026-12-16, UK roles): "Graduate Software Engineer",
    # "2027 Graduate Programme", "Technology Graduate Scheme". Never a bare
    # "graduate", which would admit "Graduate Research Assistant".
    "graduate software",
    "graduate engineer",
    "graduate developer",
    "graduate data",
    "graduate machine learning",
    "graduate ml",
    "graduate ai",
    "graduate analyst",
    "graduate technologist",
    "graduate programme",
    "graduate scheme",
    "grad scheme",
    "2027 graduate",
]

# Location filter — ALLOWLIST (GEO_US_ONLY=0 to disable).
# We keep a role only when it positively resolves to the US (state suffix,
# US marker, US state name, or a known US city) or the location is a bare
# workplace token / omitted. Everything else is dropped. This replaces the old
# "enumerate every foreign city" denylist — foreign cities can no longer leak
# in just because we forgot to ban them. Countries are still listed (bounded,
# stable) as a veto to resolve ambiguous names like "Ontario, Canada".
GEO_US_ONLY = _bool_env("GEO_US_ONLY", True)

US_LOCATION_MARKERS = [
    "united states",
    "usa",
    "u.s.a",
    "u.s.",
    "us-remote",
    "remote - us",
    "remote, us",
    "remote (us)",
    "remote-us",
    "us only",
    "us-only",
]

# Foreign country / region veto — whole-token match. Bounded and rarely grows
# (unlike a city list). Checked AFTER the US state-suffix so "Athens, GA" stays.
# "georgia"/"washington" are intentionally omitted (US state name collisions).
NON_US_COUNTRY_MARKERS = [
    "canada", "united kingdom", "uk", "u.k.", "england", "scotland", "wales",
    "ireland", "germany", "france", "netherlands", "spain", "portugal", "italy",
    "switzerland", "sweden", "norway", "finland", "denmark", "poland", "austria",
    "belgium", "luxembourg", "czech", "czechia", "slovakia", "romania",
    "bulgaria", "greece", "hungary", "croatia", "serbia", "bosnia", "albania",
    "kosovo", "slovenia", "estonia", "latvia", "lithuania", "ukraine", "russia",
    "iceland", "india", "pakistan", "bangladesh", "sri lanka", "singapore",
    "bangalore", "bengaluru", "hyderabad", "pune", "chennai", "mumbai",
    "gurgaon", "gurugram", "noida", "new delhi",
    "malaysia", "indonesia", "thailand", "vietnam", "philippines", "japan",
    "korea", "china", "hong kong", "taiwan", "israel", "united arab emirates",
    "u.a.e", "saudi arabia", "qatar", "turkey", "türkiye", "australia",
    "new zealand", "mexico", "brazil", "argentina", "chile", "colombia", "peru",
    "costa rica", "south africa", "nigeria", "kenya", "egypt", "morocco",
    "europe", "european union", "eu", "emea", "apac", "latam", "latin america",
]

# US states — full names (abbreviation suffix like ", CA" handled by a regex in
# the classifier). "washington" and "georgia" included (US); country collisions
# are handled by check order (state suffix first, country veto before city).
US_STATE_NAMES = [
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho",
    "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire", "new jersey",
    "new mexico", "new york", "north carolina", "north dakota", "ohio",
    "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina",
    "south dakota", "tennessee", "texas", "utah", "vermont", "virginia",
    "washington", "west virginia", "wisconsin", "wyoming",
    "district of columbia", "washington dc", "washington, d.c.", "d.c.",
    "puerto rico", "guam", "u.s. virgin islands",
]

# Known US cities — whole-token match, safety net for city-only strings that
# carry no state suffix. Commonwealth-ambiguous bare names (london, ontario,
# richmond, cambridge, birmingham, hamilton, windsor, victoria) are deliberately
# omitted; their US forms carry a ", ST" suffix and are kept by that.
US_CITIES = [
    "new york", "brooklyn", "manhattan", "queens", "bronx",
    "los angeles", "san francisco", "san jose", "santa clara", "sunnyvale",
    "mountain view", "palo alto", "menlo park", "cupertino", "san mateo",
    "redwood city", "oakland", "berkeley", "san diego", "sacramento", "irvine",
    "santa monica", "pasadena", "culver city", "el segundo", "playa vista",
    "long beach", "anaheim", "fremont", "san bruno", "burlingame", "emeryville",
    "seattle", "redmond", "bellevue", "kirkland", "tacoma", "spokane",
    "portland", "beaverton", "hillsboro", "eugene",
    "chicago", "evanston", "boston", "somerville", "waltham", "burlington",
    "austin", "dallas", "houston", "san antonio", "fort worth", "plano",
    "denver", "boulder", "fort collins", "colorado springs",
    "atlanta", "miami", "orlando", "tampa", "jacksonville",
    "arlington", "alexandria", "reston", "mclean", "herndon", "tysons",
    "bethesda", "baltimore", "philadelphia", "pittsburgh",
    "detroit", "ann arbor", "minneapolis", "st. paul", "st paul",
    "st. louis", "st louis", "kansas city", "columbus", "cleveland",
    "cincinnati", "indianapolis", "nashville", "memphis", "charlotte",
    "raleigh", "durham", "chapel hill", "phoenix", "tempe", "scottsdale",
    "tucson", "chandler", "mesa", "gilbert", "las vegas", "henderson", "reno",
    "salt lake city", "provo", "lehi", "sandy", "boise", "honolulu",
    "anchorage", "new orleans", "louisville", "milwaukee", "madison", "omaha",
    "oklahoma city", "tulsa", "albuquerque", "el paso", "fresno",
    "princeton", "jersey city", "newark", "hoboken", "stamford", "hartford",
    "providence", "buffalo", "rochester", "albany", "syracuse", "brooklyn",
    "greensboro", "winston-salem", "virginia beach", "norfolk", "charleston",
    "columbia", "savannah", "greenville", "huntsville", "des moines",
    "cedar rapids", "salem", "remote us", "remote (usa)",
]

# ---------------------------------------------------------------------------
# United Kingdom. UK postings are recognised when "UK" is one of the
# profile's countries (search.yml `countries`); run_personal.region_of then
# keeps only the job types and role domains listed for the UK there.
# GEO_INCLUDE_UK=1 / 0 in the environment overrides the profile either way.
# ---------------------------------------------------------------------------
#: None = follow the profile (include_uk()). Tests patch this to True / False.
GEO_INCLUDE_UK: bool | None = (
    _bool_env("GEO_INCLUDE_UK") if _env("GEO_INCLUDE_UK").lower() in
    ("1", "true", "yes", "on", "0", "false", "no", "off") else None)


def include_uk() -> bool:
    """Whether UK postings are recognised at all: the GEO_INCLUDE_UK override
    when set, else "UK" in the profile's countries. Read at call time."""
    if GEO_INCLUDE_UK is not None:
        return bool(GEO_INCLUDE_UK)
    try:
        from . import profile

        return "UK" in profile.countries()
    except Exception:
        return False


# Whole-token match on the LOCATION. Checked only after the US signals (state
# suffix, US markers, US state names), so "Cambridge, MA", "Birmingham, AL",
# "Manchester, NH" and "Reading, PA" stay US. "york" is left out on purpose
# ("New York"); so is "jersey" ("New Jersey").
UK_LOCATION_MARKERS = [
    "united kingdom", "uk", "u.k.", "great britain", "britain", "england",
    "scotland", "wales", "northern ireland", "gb",
    "london", "manchester", "edinburgh", "glasgow", "cambridge", "oxford",
    "bristol", "birmingham", "leeds", "belfast", "cardiff", "reading",
    "newcastle", "newcastle upon tyne", "sheffield", "nottingham", "liverpool",
    "bath", "brighton", "milton keynes", "guildford", "southampton",
    "coventry", "leicester", "aberdeen", "dundee", "slough", "harwell",
    "basingstoke", "farnborough", "stevenage", "warrington", "exeter",
    "norwich", "canary wharf", "shoreditch",
]

# A UK city name in a location that is really elsewhere ("London, ON",
# "London, Ontario, Canada", "Perth, Australia"): never UK.
UK_LOCATION_VETO = [
    "canada", "ontario", "australia", "new south wales", "nsw", "new zealand",
    "south africa",
]

# UK markers in a TITLE ("Software Engineer (UK)", "Graduate Data Scientist -
# London"). Used when the location says nothing ("Remote", empty).
UK_TITLE_MARKERS = [
    "united kingdom", "uk", "u.k.", "london", "england", "scotland", "wales",
    "edinburgh", "manchester",
]

# The NON_US_TITLE_MARKERS entries that mean the UK. While UK postings are
# recognised (include_uk()) they no longer drop a title outright; the country
# check decides instead.
UK_TITLE_DROP_MARKERS = ["united kingdom", " uk,", " uk "]

# Step 2 — role_domain. PRECEDENCE MATTERS (first match wins).
ROLE_DOMAIN_KEYWORDS: list[tuple[str, list[str]]] = [
    (ROLE_PM, [
        "product manager", "product management", "product owner", "technical product manager",
        "associate product manager", "apm",
    ]),
    (ROLE_QUANT, [
        "quant", "quantitative", "trading", "trader", "systematic", "hft",
        "market maker", "market making", "portfolio manager",
    ]),
    (ROLE_AI, [
        "machine learning", "ml engineer", "ai engineer", "applied scientist",
        "deep learning", "nlp", "natural language", "computer vision", "genai",
        "llm", "ai/ml", "mlops", "research scientist", "research engineer",
        "applied researcher", "ai researcher", "ai builder",
    ]),
    (ROLE_DSAE, [
        "data scientist", "data science", "data engineer", "data analyst",
        "analytics engineer", "business analyst", "product analyst",
        "operations analyst", "ops analyst", "strategy analyst",
        "business intelligence", "bi engineer", "statistician",
    ]),
    (ROLE_HARDWARE, [
        "hardware", "embedded", "firmware", "electrical engineer", "robotics", "fpga", "asic",
        "pcb", "chip design", "silicon",
    ]),
    (ROLE_CYBERSECURITY, [
        "cybersecurity", "cyber security", "information security", "infosec",
        "security engineer", "security analyst", "penetration test", "pentest",
        "appsec", "soc analyst", "threat analyst",
    ]),
    (ROLE_BIOINFORMATICS, [
        "bioinformatics", "computational biology", "genomics", "biostatistician",
        "biostatistics",
    ]),
    (ROLE_SWE, [
        "software engineer", "software developer", "software development engineer",
        "software dev engineer", "swe", "sde", "backend", "back-end",
        "frontend", "front-end", "full stack", "full-stack", "fullstack",
        "platform engineer", "systems engineer", "web developer", "devops", "sre",
        "site reliability", "cloud engineer", "infrastructure", "qa engineer", "sdet",
        "mobile", "ios", "android", "forward deployed", "fde", "member of technical staff",
        "mots", "founding engineer", "product engineer",
    ]),
]

# Company name sets for domain inference (normalized lowercase). Checked after COMPANY_PROFILES.
COMPANIES_BIG_TECH = {
    "amazon", "aws", "apple", "google", "alphabet", "meta", "facebook", "microsoft",
    "netflix", "nvidia", "oracle", "salesforce", "adobe", "intel", "ibm", "cisco",
    "linkedin", "snap", "snapchat", "uber", "lyft", "twitter", "x corp",
}
COMPANIES_CONSULTING = {
    "mckinsey", "bain", "bain & company",
    "pwc", "pricewaterhousecoopers", "ey", "ernst & young", "deloitte", "kpmg",
    "accenture", "capgemini",
}
COMPANIES_FINTECH = {
    "stripe", "affirm", "robinhood", "coinbase", "plaid", "brex", "ramp",
    "jane street", "janestreet", "two sigma", "citadel", "citadel securities",
    "de shaw", "d.e. shaw", "hudson river trading", "hrt", "jump trading",
    "goldman sachs", "jpmorgan", "jp morgan", "morgan stanley",
}
COMPANIES_DEFENSE = {
    "palantir", "anduril", "anduril industries", "verkada", "shield ai",
    "skydio", "lockheed martin", "raytheon", "northrop grumman", "general atomics",
}
COMPANIES_AUTONOMY = {
    "nuro", "waymo", "cruise", "aurora", "zoox", "motional", "argo ai",
}
COMPANIES_AI = {
    "openai", "anthropic", "scale ai", "scale", "perplexity", "mistral", "cohere",
    "hugging face", "stability ai", "runway", "character.ai", "inflection",
    "elevenlabs", "together ai", "databricks",  # ML platform — company domain ai/enterprise overlap
}
COMPANIES_ENTERPRISE = {
    "cloudflare", "datadog", "snowflake", "mongodb", "elastic", "confluent",
    "hashicorp", "splunk", "servicenow", "workday", "atlassian", "twilio",
    "okta", "zscaler", "crowdstrike", "palo alto networks", "fortinet",
}
COMPANIES_CONSUMER = {
    "airbnb", "doordash", "instacart", "pinterest", "spotify", "reddit",
    "discord", "roblox", "tiktok", "bytedance",
}
COMPANIES_HEALTHTECH = {
    "tempus", "veeva", "ro", "ro health", "color health", "devoted health",
}
COMPANIES_GAMING = {
    "riot games", "epic games", "unity", "roblox", "valve", "blizzard",
}
COMPANIES_CYBERSECURITY = {
    "crowdstrike", "palo alto networks", "fortinet", "sentinelone", "okta",
    "zscaler", "rapid7", "tenable",
}
COMPANIES_HARDWARE = {
    "apple", "nvidia", "intel", "amd", "qualcomm", "broadcom", "tesla",
    "spacex", "anduril", "verkada",
}

# Explicit overrides — normalized lowercase company name -> size, domain.
COMPANY_PROFILES: dict[str, dict[str, str]] = {
    "palantir": {"size": SIZE_LARGE, "domain": DOMAIN_DEFENSE},
    "verkada": {"size": SIZE_LARGE, "domain": DOMAIN_DEFENSE},
    "anduril industries": {"size": SIZE_LARGE, "domain": DOMAIN_DEFENSE},
    "anduril": {"size": SIZE_LARGE, "domain": DOMAIN_DEFENSE},
    "cloudflare": {"size": SIZE_LARGE, "domain": DOMAIN_ENTERPRISE},
    "nuro": {"size": SIZE_MID, "domain": DOMAIN_AUTONOMY},
    "openai": {"size": SIZE_LARGE, "domain": DOMAIN_AI},
    "anthropic": {"size": SIZE_LARGE, "domain": DOMAIN_AI},
    "scale ai": {"size": SIZE_MID, "domain": DOMAIN_AI},
    "perplexity": {"size": SIZE_STARTUP, "domain": DOMAIN_AI},
    "mistral": {"size": SIZE_STARTUP, "domain": DOMAIN_AI},
    "cohere": {"size": SIZE_MID, "domain": DOMAIN_AI},
    "stripe": {"size": SIZE_LARGE, "domain": DOMAIN_FINTECH},
    "figma": {"size": SIZE_LARGE, "domain": DOMAIN_ENTERPRISE},
    "notion": {"size": SIZE_MID, "domain": DOMAIN_ENTERPRISE},
    "databricks": {"size": SIZE_LARGE, "domain": DOMAIN_ENTERPRISE},
    "gemini": {"size": SIZE_LARGE, "domain": DOMAIN_FINTECH},
    "gusto, inc.": {"size": SIZE_MID, "domain": DOMAIN_ENTERPRISE},
    "gusto": {"size": SIZE_MID, "domain": DOMAIN_ENTERPRISE},
}
