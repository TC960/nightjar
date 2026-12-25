"""Company-level H-1B sponsorship signal from USCIS H-1B petition data.

Source
------
The "real" source of truth for H-1B sponsorship is DOL/OFLC's quarterly
LCA *disclosure* files -- but those ship as multi-hundred-MB XLSX per
quarter and are not practical to download or parse at request time (or to
vendor whole in this repo). An employer can only get an H-1B petition
approved with USCIS *after* filing an LCA with DOL/OFLC, so "has approved
H-1B petitions on file" is a strict, verifiable subset of "has filed H-1B
LCAs" -- a conservative, reliable "this company sponsors" signal.

Instead of the raw DOL disclosure files, this module uses USCIS's own
pre-aggregated per-employer, per-fiscal-year CSVs -- the "H-1B Employer
Data Hub":

    https://www.uscis.gov/sites/default/files/document/data/h1b_datahubexport-<FY>.csv

Each fiscal-year file is a few MB (one row per employer x state, with
initial/continuing approval & denial counts) and downloads in seconds,
unlike the full disclosure data.

`refresh()` downloads the fiscal years listed in `_FISCAL_YEARS`, sums
Initial Approval + Continuing Approval per normalized employer name, and
caches the aggregated index at `data/h1b_index.json` (TTL'd, gitignored --
same convention as `sponsorship.py`).

Because a network isn't guaranteed at runtime (CI, offline dev, USCIS
downtime, URL changes), the module also ships a **pre-built, checked-in
snapshot** at `jobbot/data_h1b.json`: the same pipeline run once (see the
`_meta` block inside that file) over fiscal years 2021-2023, filtered to
employers with >= 15 combined approvals across those years (~8.3k
employers). `lookup_company()` falls back to this snapshot whenever a live
cache isn't available or hasn't been built yet. It reliably covers large
sponsors (Big Tech, IT-services/consulting firms, banks, universities,
etc.) but is NOT exhaustive -- small employers with only a handful of
filings, or brand-new sponsors after FY2023, may be absent. Call
`refresh(force=True)` to pull current data live when a network is
available.

Limitations
-----------
- Petition *approvals*, not raw LCA filings -- a strictly narrower, higher
  -confidence signal than "filed an LCA" (per the module goal: "if a
  company has filed H-1B LCAs, it demonstrably sponsors").
- Employer-name matching, not tax-ID matching, so distinct legal entities
  that share a normalized name could be conflated (rare in practice).
- The bundled snapshot is a point-in-time distillation; re-run `refresh()`
  for current data.

Matching is fuzzy-tolerant: names are lowercased, punctuation-stripped,
and trailing corporate suffixes (Inc, Inc., LLC, Corp, Corporation, Ltd,
Co, L.P., etc.) are dropped from both sides before comparing, so "Stripe"
matches "STRIPE, INC." and "Amazon.com Services LLC" merges with
"AMAZON COM SERVICES LLC" into a single combined-filings entry.

Like `sponsorship.py`, this module never raises to the caller: any
network or parsing failure is swallowed and `lookup_company()` degrades to
the unknown/False result.
"""

from __future__ import annotations

import csv
import io
import json
import re
import sys
import time
from pathlib import Path

import requests

_CACHE_DIR = Path(__file__).resolve().parent.parent / "data"
_CACHE_FILE = _CACHE_DIR / "h1b_index.json"
_CACHE_TTL_SEC = 7 * 24 * 3600  # USCIS republishes quarterly; no need to hit it daily

_BUNDLED_FILE = Path(__file__).resolve().parent / "data_h1b.json"

_DATAHUB_URL = (
    "https://www.uscis.gov/sites/default/files/document/data/h1b_datahubexport-{fy}.csv"
)
_FISCAL_YEARS = (2023, 2022, 2021)  # most recent complete fiscal years at time of writing
_MIN_FILINGS = 15  # matches the threshold baked into the bundled snapshot
_REQUEST_TIMEOUT = 60
_USER_AGENT = "Mozilla/5.0 (compatible; nightjar-h1b-refresh/1.0)"

_UNKNOWN_RESULT = {"sponsors": False, "filings": 0, "last_fy": None, "matched_name": None}

_CORP_SUFFIXES = {
    "inc",
    "incorporated",
    "llc",
    "llp",
    "lp",
    "corp",
    "corporation",
    "co",
    "company",
    "ltd",
    "limited",
    "plc",
    "pllc",
    "pc",
    "pa",
    "usa",
    "us",
    "na",
    "group",
    "holdings",
    "holding",
}

_index: dict[str, dict] | None = None
_loaded_at: float = 0.0

# Dotted initialisms like "L.L.C." or "L.P." would otherwise be shredded into
# single-letter tokens by the generic punctuation strip below (each "." is a
# word boundary). Collapse them first: two-or-more single-letter-dot groups,
# optionally followed by one more bare letter, e.g. "l.l.c." -> "llc",
# "l.p." -> "lp".
_DOTTED_INITIALISM_RE = re.compile(r"\b(?:[a-z]\.){2,}[a-z]?\b")


def _norm(name: str) -> str:
    """Lowercase, strip punctuation, and drop trailing corporate suffixes.

    "Stripe" and "STRIPE, INC." both normalize to "stripe"; "Acme, LLC" and
    "Acme L.L.C" both normalize to "acme". Always keeps at least one token
    (never normalizes a non-empty name down to "").
    """
    s = (name or "").lower()
    s = _DOTTED_INITIALISM_RE.sub(lambda m: m.group(0).replace(".", ""), s)
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    tokens = [t for t in s.split() if t]
    while len(tokens) > 1 and tokens[-1] in _CORP_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _parse_datahub_csv(text: str, fy: int, agg: dict[str, dict]) -> None:
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        raw = (row.get("Employer") or "").strip()
        if not raw:
            continue
        try:
            approvals = int(row.get("Initial Approval") or 0) + int(
                row.get("Continuing Approval") or 0
            )
        except ValueError:
            continue
        key = _norm(raw)
        if not key:
            continue
        entry = agg.setdefault(
            key, {"matched_name": raw, "filings": 0, "last_fy": 0, "_score": -1}
        )
        entry["filings"] += approvals
        if approvals > 0 and fy > entry["last_fy"]:
            entry["last_fy"] = fy
        if approvals > entry["_score"]:
            entry["_score"] = approvals
            entry["matched_name"] = raw


def _download_fy(fy: int) -> str | None:
    try:
        resp = requests.get(
            _DATAHUB_URL.format(fy=fy),
            timeout=_REQUEST_TIMEOUT,
            headers={"User-Agent": _USER_AGENT},
        )
        resp.raise_for_status()
        return resp.text
    except Exception as exc:
        print(f"[h1b] fetch failed (FY{fy}): {exc}", file=sys.stderr)
        return None


def _build_index_live() -> dict[str, dict] | None:
    """Download + aggregate `_FISCAL_YEARS`. Returns None if nothing succeeded."""
    agg: dict[str, dict] = {}
    got_any = False
    for fy in _FISCAL_YEARS:
        text = _download_fy(fy)
        if text is None:
            continue
        got_any = True
        try:
            _parse_datahub_csv(text, fy, agg)
        except Exception as exc:
            print(f"[h1b] parse failed (FY{fy}): {exc}", file=sys.stderr)
    if not got_any:
        return None
    return {
        k: {"matched_name": v["matched_name"], "filings": v["filings"], "last_fy": v["last_fy"]}
        for k, v in agg.items()
        if v["filings"] >= _MIN_FILINGS
    }


def _load_bundled() -> dict[str, dict]:
    try:
        raw = json.loads(_BUNDLED_FILE.read_text(encoding="utf-8"))
        return raw.get("employers", {})
    except Exception as exc:
        print(f"[h1b] bundled snapshot unreadable: {exc}", file=sys.stderr)
        return {}


def _load_fresh_cache() -> dict[str, dict] | None:
    if not _CACHE_FILE.exists():
        return None
    if (time.time() - _CACHE_FILE.stat().st_mtime) >= _CACHE_TTL_SEC:
        return None
    try:
        return json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_cache(index: dict[str, dict]) -> None:
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _CACHE_FILE.write_text(json.dumps(index), encoding="utf-8")
    except Exception as exc:
        print(f"[h1b] cache write failed: {exc}", file=sys.stderr)


def refresh(force: bool = False) -> None:
    """Download/rebuild the cached employer index.

    Pulls the USCIS H-1B Employer Data Hub CSVs for `_FISCAL_YEARS`,
    aggregates approvals per normalized employer name, and writes the
    result to `data/h1b_index.json`. Never raises: on any failure
    (network down, USCIS unreachable, bad response) this is a no-op and
    whatever cache/bundled snapshot already existed keeps being used by
    `lookup_company()`.

    With `force=False`, skips the rebuild if a fresh (< TTL) cache file
    already exists. With `force=True`, always attempts a live rebuild.
    """
    global _index, _loaded_at
    if not force:
        cached = _load_fresh_cache()
        if cached is not None:
            _index = cached
            _loaded_at = time.time()
            return
    try:
        built = _build_index_live()
    except Exception as exc:
        print(f"[h1b] refresh failed: {exc}", file=sys.stderr)
        built = None
    if built is None:
        return
    _write_cache(built)
    _index = built
    _loaded_at = time.time()


def _ensure_loaded() -> dict[str, dict]:
    global _index, _loaded_at
    if _index is not None and (time.time() - _loaded_at) < _CACHE_TTL_SEC:
        return _index
    cached = _load_fresh_cache()
    if cached is not None:
        _index = cached
        _loaded_at = time.time()
        return _index
    _index = _load_bundled()
    _loaded_at = time.time()
    return _index


#: Below this length a token prefix is too generic to match on ("co", "ai").
_MIN_EXTENDED_MATCH_LEN = 4


def _match_extended(index: dict, key: str) -> dict | None:
    """Bridge *name extension* between the job feed and the as-filed entity.

    Suffix stripping already handles "Stripe" vs "STRIPE, INC.". It cannot
    handle the other common shape, where the legal entity carries extra words
    the careers page drops -- ATS says "Robinhood", USCIS says "Robinhood
    Markets". That gap systematically false-negatives large employers, which
    are exactly the ones most likely to sponsor.

    Matching is anchored on whole tokens in both directions, so "robinhood"
    matches "robinhood markets" but "mach" never matches "machine corp". Where
    several candidates qualify, the one with the most filings wins -- the
    ambiguous short query should resolve to the dominant employer.

    Returns None when nothing matches; callers treat that as no evidence.
    """
    if len(key) < _MIN_EXTENDED_MATCH_LEN:
        return None

    best: dict | None = None
    for candidate, entry in index.items():
        # feed name is shorter: "robinhood" -> "robinhood markets"
        # feed name is longer:  "nimbus platform" -> "nimbus"
        if candidate.startswith(key + " ") or (
            len(candidate) >= _MIN_EXTENDED_MATCH_LEN and key.startswith(candidate + " ")
        ):
            if best is None or int(entry.get("filings", 0)) > int(best.get("filings", 0)):
                best = entry
    return best


def lookup_exact(company: str) -> dict | None:
    """The as-filed entry whose normalised name equals this company's, or None.

    No name-extension matching: a caller deciding whether a company is
    established must not let "Harvey" inherit Harvey Nash's filings. Never
    raises.
    """
    try:
        key = _norm(company)
        entry = _ensure_loaded().get(key) if key else None
        if not entry:
            return None
        return {"filings": int(entry.get("filings", 0)), "last_fy": entry.get("last_fy"),
                "matched_name": entry.get("matched_name")}
    except Exception:
        return None


def lookup_company(company: str) -> dict:
    """Return this company's H-1B sponsorship signal.

    {"sponsors": bool, "filings": int, "last_fy": int | None,
    "matched_name": str | None}

    `filings` is the combined USCIS-approved-petition count across the
    indexed fiscal years; `last_fy` is the most recent fiscal year with a
    nonzero approval count; `matched_name` is the as-filed employer name
    that matched. Never raises -- any error degrades to the unknown/False
    result.
    """
    try:
        index = _ensure_loaded()
        key = _norm(company)
        if not key:
            return dict(_UNKNOWN_RESULT)
        entry = index.get(key) or _match_extended(index, key)
        if not entry:
            return dict(_UNKNOWN_RESULT)
        return {
            "sponsors": True,
            "filings": int(entry.get("filings", 0)),
            "last_fy": entry.get("last_fy"),
            "matched_name": entry.get("matched_name"),
        }
    except Exception as exc:
        print(f"[h1b] lookup failed: {exc}", file=sys.stderr)
        return dict(_UNKNOWN_RESULT)
