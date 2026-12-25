"""speedyapply's 2027 college job lists as a discovery source.

The lists are markdown tables in four public repo files: new grad and
internships, for SWE and for AI. Measured 2026-09-22: ~450 target roles on
Greenhouse / Ashby / Lever / Workday that the Simplify index does not have,
272 of them on Workday. The data behind the tables is private, so the tables
are parsed directly:

    | Company | Position | Location | Salary | Posting | Age |

The Company cell is an `<a><strong>` link, the Posting cell holds the apply
link, and Age reads like `4d`.

Every file here is curated as new grad or internship, so a title does not also
need an entry-level keyword (most of these titles have none: "Software
Engineer - Discovery UX"). Senior titles are still dropped, and
`run_personal`'s classifier and ranker judge the rest.

Fail-soft: any network or parse failure yields [] for that file.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

from . import portals

_BASE = "https://raw.githubusercontent.com/speedyapply/"
#: (repo path, program) -- program is informational only.
FILES = (
    ("2027-SWE-College-Jobs/main/NEW_GRAD_USA.md", "new_grad"),
    ("2027-SWE-College-Jobs/main/README.md", "internship"),
    ("2027-AI-College-Jobs/main/NEW_GRAD_USA.md", "new_grad"),
    ("2027-AI-College-Jobs/main/README.md", "internship"),
)
_CACHE_DIR = Path(__file__).resolve().parent.parent / "data"
_CACHE_TTL_SEC = 24 * 3600

_HREF = re.compile(r"""href=["']([^"']+)["']""", re.I)
_MD_LINK = re.compile(r"\]\((https?://[^)\s]+)\)")
_TAGS = re.compile(r"<[^>]+>")
_AGE = re.compile(r"^\s*(\d+)\s*([dhwm]o?)\s*$", re.I)
_ENG = re.compile(r"engineer|software|developer|data|machine learning|\bml\b|\bai\b|research|scien", re.I)
_SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|ii|iii|iv)\b", re.I)
_US = re.compile(
    r",\s*[A-Z]{2}\b|\bUSA?\b|United States|Remote|New York|San Francisco|Seattle|Austin|"
    r"Boston|Chicago|Los Angeles|San Diego",
    re.I,
)
_NON_US = re.compile(r"\b(Canada|India|Bengaluru|Hyderabad|UK|United Kingdom|Germany|London|Toronto|Bangalore|"
                     r"Singapore)\b", re.I)


def _cache_path(rel: str) -> Path:
    return _CACHE_DIR / ("speedyapply_" + rel.replace("/", "_"))


def _fetch_text(rel: str) -> str:
    """Cached 24h like sponsorship._fetch_json. Never raises; "" on failure."""
    path = _cache_path(rel)
    try:
        if path.exists() and (time.time() - path.stat().st_mtime) < _CACHE_TTL_SEC:
            return path.read_text(encoding="utf-8")
    except Exception:
        pass
    try:
        import requests

        resp = requests.get(_BASE + rel, timeout=30)
        resp.raise_for_status()
        text = resp.text
        try:
            _CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except Exception:
            pass
        return text
    except Exception:
        try:
            return path.read_text(encoding="utf-8") if path.exists() else ""
        except Exception:
            return ""


def _cell_text(cell: str) -> str:
    text = _TAGS.sub("", cell)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return unescape(text).replace("**", "").strip()


def _cell_url(cell: str) -> str:
    m = _HREF.search(cell) or _MD_LINK.search(cell)
    return unescape(m.group(1)).strip() if m else ""


def _age_to_iso(age: str, now: datetime) -> str:
    m = _AGE.match(age or "")
    if not m:
        return ""
    n, unit = int(m.group(1)), m.group(2).lower()
    delta = {"h": timedelta(hours=n), "d": timedelta(days=n), "w": timedelta(weeks=n),
             "mo": timedelta(days=30 * n), "m": timedelta(days=30 * n)}.get(unit)
    return (now - delta).isoformat() if delta else ""


def parse_table(markdown: str, now: datetime | None = None) -> list[dict]:
    """Parse every `| Company | Position | ... |` table into raw rows."""
    now = now or datetime.now(timezone.utc)
    rows: list[dict] = []
    header: list[str] | None = None
    for line in markdown.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            header = None
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if cells and cells[0].lower() == "company":
            header = [c.lower() for c in cells]
            continue
        if header is None or set(line.replace("|", "").strip()) <= set("-: "):
            continue
        if len(cells) != len(header):
            continue
        rec = dict(zip(header, cells))
        url = _cell_url(rec.get("posting", ""))
        company = _cell_text(rec.get("company", ""))
        title = _cell_text(rec.get("position", ""))
        if not (url and company and title):
            continue
        rows.append({
            "company": company,
            "title": title,
            "location": _cell_text(rec.get("location", "")),
            "apply_url": url,
            "date_posted": _age_to_iso(_cell_text(rec.get("age", "")), now),
        })
    return rows


def _is_candidate(row: dict) -> bool:
    title, loc = row["title"], row["location"]
    if not _ENG.search(title) or _SENIOR.search(title):
        return False
    if _NON_US.search(loc) and not re.search(r"\bUSA?\b|United States", loc):
        return False
    return bool(_US.search(loc))


def fetch_jobs(files=FILES) -> list[dict]:
    """Rows in simplify_source.fetch_jobs() shape. Never raises."""
    jobs: list[dict] = []
    seen: set[str] = set()
    for rel, _program in files:
        try:
            raw = parse_table(_fetch_text(rel))
        except Exception:
            continue
        for r in raw:
            try:
                url = r["apply_url"]
                if url in seen or not portals.is_admitted(url) or not _is_candidate(r):
                    continue
                seen.add(url)
                jobs.append({
                    "job_id": "speedyapply::" + hashlib.sha1(url.encode()).hexdigest()[:16],
                    "source": "speedyapply",
                    "title": r["title"],
                    "company": r["company"],
                    "apply_url": url,
                    "location": r["location"],
                    "arrangement": "",
                    "description": "",
                    "date_posted": r["date_posted"],
                    "sponsorship": "",
                })
            except Exception:
                continue
    return jobs


if __name__ == "__main__":  # pragma: no cover - manual inspection
    out = fetch_jobs()
    print(json.dumps(out[:3], indent=1))
    print(len(out))
