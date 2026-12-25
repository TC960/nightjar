"""The discovered-row schema and small value objects.

Three classification axes (on every row):
  * company_size   — startup | mid | large | research | unknown
  * company_domain — sector the COMPANY is known for (defense, big_tech, …)
  * role_domain    — what the ROLE is (SWE, AI, DSAE, Quant, …)
"""

from __future__ import annotations

COLUMNS: list[str] = [
    "job_id",
    "source",
    "title",
    "company",
    "apply_url",
    "location",
    "arrangement",
    "sponsorship",
    "date_posted",
    "date_pulled",
    # --- three axes ---
    "company_size",
    "company_domain",
    "role_domain",
    # --- classification ---
    "job_type",
    "needs_review",
]

JOB_TYPE_INTERNSHIP = "internship"
JOB_TYPE_NEWGRAD = "newgrad"

# Company size axis
SIZE_STARTUP = "startup"
SIZE_MID = "mid"
SIZE_LARGE = "large"
SIZE_RESEARCH = "research"
SIZE_UNKNOWN = "unknown"
COMPANY_SIZES = [SIZE_STARTUP, SIZE_MID, SIZE_LARGE, SIZE_RESEARCH, SIZE_UNKNOWN]

# Company domain axis — what the company is known for in tech
DOMAIN_DEFENSE = "defense"
DOMAIN_HARDWARE = "hardware"
DOMAIN_AUTONOMY = "autonomy"
DOMAIN_AI = "ai"
DOMAIN_FINTECH = "fintech"
DOMAIN_CONSULTING = "consulting"
DOMAIN_BIG_TECH = "big_tech"
DOMAIN_ENTERPRISE = "enterprise"  # B2B SaaS / devtools / cloud infra vendors
DOMAIN_CONSUMER = "consumer"  # consumer apps & marketplaces
DOMAIN_HEALTHTECH = "healthtech"
DOMAIN_GAMING = "gaming"
DOMAIN_CYBERSECURITY = "cybersecurity"  # security-vendor companies
DOMAIN_UNKNOWN = "unknown"
COMPANY_DOMAINS = [
    DOMAIN_DEFENSE,
    DOMAIN_HARDWARE,
    DOMAIN_AUTONOMY,
    DOMAIN_AI,
    DOMAIN_FINTECH,
    DOMAIN_CONSULTING,
    DOMAIN_BIG_TECH,
    DOMAIN_ENTERPRISE,
    DOMAIN_CONSUMER,
    DOMAIN_HEALTHTECH,
    DOMAIN_GAMING,
    DOMAIN_CYBERSECURITY,
    DOMAIN_UNKNOWN,
]

# Role domain axis — what the job is
ROLE_AI = "AI"
ROLE_DSAE = "DSAE"
ROLE_QUANT = "Quant"
ROLE_SWE = "SWE"
ROLE_HARDWARE = "Hardware"
ROLE_CYBERSECURITY = "Cybersecurity"
ROLE_PM = "PM"
ROLE_OTHER = "other"
ROLE_DOMAINS = [
    ROLE_AI,
    ROLE_DSAE,
    ROLE_QUANT,
    ROLE_SWE,
    ROLE_HARDWARE,
    ROLE_CYBERSECURITY,
    ROLE_PM,
    ROLE_OTHER,
]

# Niche buckets — dominant match => DROP (not posted)
ROLE_BIOINFORMATICS = "Bioinformatics"
EXCLUDED_ROLE_DOMAINS = [ROLE_BIOINFORMATICS]

# Role domains a job can actually be targeted at (`other` is a catch-all).
REAL_ROLE_DOMAINS = [d for d in ROLE_DOMAINS if d != ROLE_OTHER]

ROLE_ENV_KEY: dict[str, str] = {
    ROLE_AI: "AI",
    ROLE_DSAE: "DSAE",
    ROLE_QUANT: "QUANT",
    ROLE_SWE: "SWE",
    ROLE_HARDWARE: "HARDWARE",
    ROLE_CYBERSECURITY: "CYBERSECURITY",
    ROLE_PM: "PM",
    ROLE_OTHER: "OTHER",
}

# Company-level sponsorship hints (jobbot.sponsorship)
SPONSOR_UNKNOWN = "unknown"
SPONSOR_H1B = "H1B"
SPONSOR_UNLIKELY = "unlikely"
SPONSOR_CITIZENSHIP = "citizenship_required"

# Back-compat aliases
ROLE_AIML = ROLE_AI
ROLE_BA = ROLE_DSAE
CATEGORY_OTHER = ROLE_OTHER
CATEGORY_AIML = ROLE_AI
CATEGORY_SWE = ROLE_SWE
CATEGORY_QUANT = ROLE_QUANT
CATEGORY_HARDWARE = ROLE_HARDWARE
CATEGORY_DSAE = ROLE_DSAE
CATEGORY_BA = ROLE_DSAE
REAL_CATEGORIES = REAL_ROLE_DOMAINS
CATEGORY_ENV_KEY = ROLE_ENV_KEY
EXCLUDED_CATEGORIES = EXCLUDED_ROLE_DOMAINS


def blank_row() -> dict[str, str]:
    return {col: "" for col in COLUMNS}
