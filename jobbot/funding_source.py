"""Optional discovery source: startups that just raised money (SEC Form D).

Startups that just got funding are likely to be hiring. If you keep an SEC
Form D export in the folder FUNDING_RADAR_DIR names (a separate tool, not part
of this repo), it holds one row per issuer in `data/filings.jsonl`, with the
issuer's classification (operating company or fund), the round, and -- after
enrichment -- a Greenhouse / Ashby / Lever board slug with a confidence. This
module reads that file (it never writes to funding-radar) and:

* `load_companies()` -- the operating companies (not a fund, REIT, bank...;
  radar's `excluded` is false), optionally only those filed in the last N days.
* `fetch_jobs()` -- for those filed in the last FUNDING_DAYS (30) days with a
  board at confidence >= FUNDING_MIN_BOARD_CONFIDENCE (medium), fetch the
  board with the existing `ats_client.fetch_boards` (same fetchers, same
  per-host limits, one board fetch each) and return rows in the shape every
  other source returns, `source: "funding"`, plus `funding_amount`,
  `funding_filed`, `funding_region` (and `funding_cik`, `funding_form`,
  `funding_sec_url`).
* `annotate(jobs)` -- tags rows from ANY source whose board or company is a
  just-funded issuer with the same funding_* fields, so the apply ordering
  bonus (personal_config.FUNDING_BONUS) follows the company, not the source
  that happened to find the posting first.

Boards that the regular ATS crawl already fetched this run are not fetched a
second time (`crawled=`); their rows are tagged by `annotate` instead.

Fail-soft by contract: a missing or malformed file yields [] with one log
line, a bad row is skipped, and nothing here raises. Optional: inert unless that project's export exists.
"""
from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

#: No default: the source is off unless FUNDING_RADAR_DIR names an export folder.
DEFAULT_RADAR_DIR = Path("/nonexistent/funding-radar")

#: Fields copied onto every row from a just-funded company.
FUNDING_FIELDS = ("funding_amount", "funding_filed", "funding_region", "funding_form",
                  "funding_cik", "funding_sec_url")

_PORTAL_KIND = {"greenhouse": "gh", "ashby": "as", "lever": "lv"}
_CONFIDENCE = {"low": 0, "medium": 1, "high": 2}

#: A company name this short (after normalising) only matches by board, never
#: by name: "Eco" or "Arc" collide with unrelated companies.
MIN_NAME_KEY = 4

_LEGAL_TAIL = re.compile(
    r"(?:[,\s]+(?:inc|incorporated|corp|corporation|co|company|llc|l\.l\.c|ltd|limited|"
    r"pbc|p\.b\.c|lp|l\.p|plc)\.?)+\s*$", re.I)

#: What the last fetch_jobs() saw, for the discovery log line.
last_stats: dict[str, int] = {}


#: Corporate noise dropped before comparing names: "DoorDash USA" ->
#: "doordash", "Scale AI" -> "scale", "Acme Platform Inc" -> "acme".
_CORP_NOISE = (" inc", " inc.", " llc", " ltd", " corp", " corporation", " company",
               " technologies", " technology", " labs", " ai", " usa", " us", " platform")


def company_key(name: str) -> str:
    """A company name normalised for joins across sources: lowercased,
    corporate suffixes dropped, everything but letters and digits removed."""
    n = (name or "").strip().lower()
    changed = True
    while changed:
        changed = False
        for suffix in _CORP_NOISE:
            if n.endswith(suffix):
                n = n[: -len(suffix)].strip()
                changed = True
    return re.sub(r"[^a-z0-9]+", "", n)


def _under_test_runner() -> bool:
    return "unittest" in sys.modules or "_pytest" in sys.modules


def radar_dir() -> Path:
    """FUNDING_RADAR_DIR, else a directory that does not exist (the source is
    off). Under a test runner FUNDING_RADAR_DIR is ignored unless a test sets
    it, so tests never read a machine's real export."""
    env = os.environ.get("FUNDING_RADAR_DIR")
    if env:
        return Path(env).expanduser()
    if _under_test_runner():
        return Path("/nonexistent/funding-radar")
    return DEFAULT_RADAR_DIR


def filings_path() -> Path:
    return radar_dir() / "data" / "filings.jsonl"


def display_name(name: str) -> str:
    """"ANDROMEDA ROBOTICS, INC." -> "Andromeda Robotics"; "Summer, PBC" ->
    "Summer". All-caps names are title-cased; mixed case is kept."""
    n = _LEGAL_TAIL.sub("", (name or "").strip()).strip(" ,.")
    if n and n.upper() == n and any(c.isalpha() for c in n):
        n = n.title()
    return n


@dataclass
class Company:
    name: str                       # as filed with the SEC
    display: str                    # legal tail dropped, for humans and joins
    cik: str
    file_date: str                  # YYYY-MM-DD of the latest filing
    form: str                       # "D" or "D/A"
    amount: int                     # total amount sold (offering amount if none sold yet)
    region: str                     # radar's region label, "" when outside its regions
    sec_url: str
    board: tuple[str, str] | None = None     # (kind, slug), kind in gh/as/lv
    board_confidence: str = ""
    board_name: str = ""            # the board's own company name, when it gave one
    website: str = ""
    website_confidence: str = ""
    hiring_signal: str = ""
    related_persons: list = field(default_factory=list)
    raw: dict = field(default_factory=dict, repr=False)

    def name_keys(self) -> set[str]:
        keys = {company_key(self.display), company_key(self.name), company_key(self.board_name)}
        return {k for k in keys if len(k) >= MIN_NAME_KEY}

    def fields(self) -> dict:
        return {
            "funding_amount": self.amount,
            "funding_filed": self.file_date,
            "funding_region": self.region,
            "funding_form": self.form,
            "funding_cik": self.cik,
            "funding_sec_url": self.sec_url,
        }


def _amount(row: dict) -> int:
    for k in ("total_amount_sold", "total_offering_amount"):
        try:
            v = int(float(row.get(k) or 0))
        except (TypeError, ValueError):
            v = 0
        if v > 0:
            return v
    return 0


def _parse_date(s) -> date | None:
    try:
        return datetime.strptime(str(s or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _company(row: dict) -> Company | None:
    if not isinstance(row, dict) or row.get("excluded") is not False:
        return None  # funds, REITs, banks ... and rows radar never classified
    name = str(row.get("name") or "").strip()
    filed = _parse_date(row.get("file_date"))
    if not name or filed is None:
        return None
    enr = row.get("enrichment") if isinstance(row.get("enrichment"), dict) else {}
    board = None
    b = enr.get("board") if isinstance(enr.get("board"), dict) else {}
    kind = _PORTAL_KIND.get(str(b.get("portal") or "").lower())
    slug = str(b.get("slug") or "").strip()
    if kind and slug:
        board = (kind, slug)
    return Company(
        name=name, display=display_name(name) or name, cik=str(row.get("cik") or ""),
        file_date=filed.isoformat(), form=str(row.get("form") or "D"),
        amount=_amount(row), region=str(row.get("region_label") or row.get("region") or ""),
        sec_url=str(row.get("sec_filing_url") or ""), board=board,
        board_confidence=str(enr.get("board_confidence") or "").lower(),
        board_name=str(b.get("company_name") or ""),
        website=str(enr.get("website") or ""),
        website_confidence=str(enr.get("website_confidence") or "").lower(),
        hiring_signal=str(enr.get("hiring_signal") or ""),
        related_persons=list(row.get("related_persons") or []), raw=row,
    )


def load_companies(path: Path | str | None = None, days: int | None = None,
                   today: date | None = None, quiet: bool = False) -> list[Company]:
    """Operating companies in the radar file, newest filing first. `days`
    keeps only those filed within that many days of `today`; None keeps all.
    Missing or unreadable file: [] and one log line. Never raises."""
    p = Path(path) if path else filings_path()
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        if not quiet:
            print(f"[funding] {p} not found; no funding-radar rows (run funding-radar scan)",
                  file=sys.stderr)
        return []
    except Exception as exc:
        if not quiet:
            print(f"[funding] {p} unreadable, skipped: {exc}", file=sys.stderr)
        return []
    cutoff = None
    if days is not None and days > 0:
        cutoff = (today or date.today()) - timedelta(days=days)
    by_cik: dict[str, Company] = {}
    for line in lines:
        if not line.strip():
            continue
        try:
            c = _company(json.loads(line))
        except Exception:
            continue
        if c is None:
            continue
        if cutoff is not None and c.file_date < cutoff.isoformat():
            continue
        k = c.cik or c.name.lower()
        prev = by_cik.get(k)
        if prev is None or c.file_date > prev.file_date:
            by_cik[k] = c
    return sorted(by_cik.values(), key=lambda c: c.file_date, reverse=True)


def eligible(companies: list[Company], min_confidence: str | None = None) -> list[Company]:
    """Companies whose board is good enough to crawl."""
    from . import personal_config

    floor = _CONFIDENCE.get((min_confidence or personal_config.FUNDING_MIN_BOARD_CONFIDENCE).lower(), 1)
    return [c for c in companies
            if c.board and _CONFIDENCE.get(c.board_confidence, -1) >= floor]


def board_of_row(row: dict) -> tuple[str, str] | None:
    """(kind, lowercase slug) of a row's apply URL on Greenhouse/Ashby/Lever."""
    from .ats_keywords import board_of

    b = board_of(str(row.get("apply_url") or ""))
    if not b or b[0] not in _PORTAL_KIND:
        return None
    return _PORTAL_KIND[b[0]], b[1].lower()


def boards_in(jobs: list[dict]) -> set[tuple[str, str]]:
    """Every board some row already came from -- not fetched again."""
    out = set()
    for j in jobs:
        b = board_of_row(j)
        if b:
            out.add(b)
    return out


def fetch_jobs(path: Path | str | None = None, days: int | None = None,
               min_confidence: str | None = None, crawled: set | None = None,
               today: date | None = None) -> list[dict]:
    """Rows from the boards of just-funded companies. Never raises."""
    global last_stats
    from . import personal_config

    last_stats = {}
    try:
        window = personal_config.FUNDING_DAYS if days is None else days
        recent = load_companies(path, days=window, today=today)
        ok = eligible(recent, min_confidence)
        crawled_l = {(k, s.lower()) for k, s in (crawled or set())}
        todo: dict[tuple[str, str], Company] = {}
        skipped = 0
        for c in ok:
            kind, slug = c.board
            if (kind, slug.lower()) in crawled_l:
                skipped += 1
                continue
            todo.setdefault((kind, slug), c)
        last_stats = {"companies": len(recent), "eligible": len(ok),
                      "already_crawled": skipped, "boards": len(todo), "rows": 0}
        if not todo:
            return []
        from . import ats_client

        out = []
        # One fetch_boards call per board, so every row it returns is known to
        # belong to that company even when the posting URL is a custom careers
        # page. The per-host gates in ats_client are global, so the existing
        # rate limits hold; there are only a handful of boards a night.
        for (kind, slug), c in todo.items():
            jobs, _counts = ats_client.fetch_boards([(kind, slug)])
            for j in jobs:
                if not j.get("job_id") or not j.get("apply_url"):
                    continue
                row = dict(j)
                row["source"] = "funding"
                # Lever has no company name; the fetcher prettifies the slug
                # ("Multiplylabs"). The SEC name is better.
                if not row.get("company") or row.get("company") == ats_client._prettify(slug):
                    row["company"] = c.board_name.strip() or c.display
                row.update(c.fields())
                out.append(row)
        last_stats["rows"] = len(out)
        return out
    except Exception as exc:  # fail-soft: discovery never fails on this source
        print(f"[funding] failed, skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return []


def match(row: dict, companies: list[Company]) -> Company | None:
    """The just-funded company a row belongs to: board first, then an exact
    normalised name of at least MIN_NAME_KEY characters."""
    b = board_of_row(row)
    if b:
        for c in companies:
            if c.board and (c.board[0], c.board[1].lower()) == b:
                return c
    k = company_key(str(row.get("company") or ""))
    if len(k) < MIN_NAME_KEY:
        return None
    for c in companies:
        if k in c.name_keys():
            return c
    return None


def annotate(jobs: list[dict], path: Path | str | None = None, days: int | None = None,
             today: date | None = None) -> int:
    """Tag rows (any source) from a company filed in the last FUNDING_DAYS with
    the funding_* fields, in place. Returns how many were tagged. Never raises."""
    from . import personal_config

    try:
        window = personal_config.FUNDING_DAYS if days is None else days
        companies = load_companies(path, days=window, today=today, quiet=True)
        if not companies:
            return 0
        n = 0
        for j in jobs:
            if j.get("funding_filed"):
                continue
            c = match(j, companies)
            if c is not None:
                j.update(c.fields())
                n += 1
        return n
    except Exception as exc:
        print(f"[funding] annotate failed, rows left untagged: {exc}", file=sys.stderr)
        return 0


def summary(path: Path | str | None = None, days: int | None = None,
            today: date | None = None) -> dict:
    """Offline counts (no network): what discovery would crawl tonight."""
    from . import personal_config

    window = personal_config.FUNDING_DAYS if days is None else days
    every = load_companies(path, today=today)
    recent = load_companies(path, days=window, today=today, quiet=True)
    ok = eligible(recent)
    return {
        "operating_companies": len(every),
        f"filed_last_{window}_days": len(recent),
        "with_any_board": sum(1 for c in recent if c.board),
        "eligible_boards": len(ok),
        "boards": [{"company": c.display, "filed": c.file_date, "amount": c.amount,
                    "region": c.region, "board": f"{c.board[0]}:{c.board[1]}",
                    "confidence": c.board_confidence} for c in ok],
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m jobbot.funding_source",
                                 description="Just-funded companies from funding-radar (optional; FUNDING_RADAR_DIR)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("summary", help="eligible boards, offline (no board fetch)")
    s.add_argument("--days", type=int)
    s.add_argument("--path")
    a = ap.parse_args(argv)
    if a.cmd == "summary":
        print(json.dumps(summary(a.path, a.days), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
