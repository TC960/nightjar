"""Export the application ledger to a spreadsheet.

## Why this exists

`out/applications/sent.jsonl` is the source of truth -- it is what the dedup
filter in `run_personal` reads, and it is append-only so a crashed run cannot
lose history. But JSONL is not something you can scan on a phone, sort by
company, or annotate when a recruiter replies.

This writes a parallel .xlsx you can open, filter and add notes to. The
spreadsheet is a *view*, never an input: regenerating it overwrites
everything except the Notes and Status columns, which are preserved across
runs by matching on the application link. The Response and Heard on columns
come from employer replies read out of Gmail (jobbot/responses.py).

Run: python -m jobbot.tracker
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

_ROOT = Path(__file__).resolve().parent.parent
_LEDGER = _ROOT / "out" / "applications" / "sent.jsonl"
_XLSX = _ROOT / "out" / "applications" / "applications.xlsx"

#: Columns you own. Regenerating must never clobber these.
_USER_COLS = ("Status", "Notes")

_HEADERS = (
    "Applied", "Company", "Role", "Portal", "Score",
    "H-1B filings", "Sponsorship", "Response", "Heard on", "Status", "Notes", "Link",
)

#: How a response (jobbot/responses.py) reads in the sheet.
_RESPONSE_LABEL = {
    "rejected": "Rejected", "interview": "Interview", "assessment": "Assessment",
    "offer": "Offer", "other_response": "Replied",
}


def _portal(url: str) -> str:
    u = (url or "").lower()
    if "greenhouse" in u:
        return "Greenhouse"
    if "ashby" in u:
        return "Ashby"
    if "lever" in u:
        return "Lever"
    if "myworkdayjobs" in u or "workday" in u:
        return "Workday"
    return "Other"


def _load_ledger() -> list[dict]:
    try:
        lines = _LEDGER.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    rows = []
    for line in lines:
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            continue
    return rows


def _preserve_user_edits() -> dict[str, dict[str, str]]:
    """Read back Status/Notes from an existing workbook, keyed by application link."""
    if not _XLSX.exists():
        return {}
    try:
        wb = load_workbook(_XLSX)
        ws = wb["Applications"]
    except Exception:
        return {}
    header = [c.value for c in ws[1]]
    try:
        link_i = header.index("Link")
        status_i = header.index("Status")
        notes_i = header.index("Notes")
    except ValueError:
        return {}
    kept: dict[str, dict[str, str]] = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or len(row) <= max(link_i, status_i, notes_i):
            continue
        key = str(row[link_i] or "")
        if not key:
            continue
        kept[key] = {
            "Status": row[status_i] or "",
            "Notes": row[notes_i] or "",
        }
    return kept


def build() -> Path:
    from . import h1b, responses

    rows = _load_ledger()
    preserved = _preserve_user_edits()
    try:
        heard = responses.latest_by_job()
    except Exception:
        heard = {}

    wb = Workbook()
    ws = wb.active
    ws.title = "Applications"

    head_fill = PatternFill("solid", fgColor="1F3864")
    head_font = Font(bold=True, color="FFFFFF")
    ws.append(list(_HEADERS))
    for cell in ws[1]:
        cell.fill = head_fill
        cell.font = head_font
        cell.alignment = Alignment(vertical="center")

    for r in rows:
        url = r.get("apply_url", "")
        verdict = h1b.lookup_company(r.get("company", ""))
        filings = verdict.get("filings") or 0
        sponsorship = "Confirmed sponsor" if filings >= 10 else "Unconfirmed"
        when = (r.get("submitted_at") or "")[:16].replace("T", " ")
        prior = preserved.get(url, {})
        reply = heard.get(str(r.get("job_id") or ""), {})
        ws.append([
            when,
            r.get("company", ""),
            r.get("title", ""),
            _portal(url),
            r.get("score") or "",
            filings or "",
            sponsorship,
            _RESPONSE_LABEL.get(reply.get("status", ""), ""),
            (reply.get("date") or "")[:10],
            prior.get("Status", "Applied"),
            prior.get("Notes", ""),
            url,
        ])

    widths = (17, 22, 42, 12, 7, 12, 18, 12, 11, 14, 40, 60)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(_HEADERS))}{ws.max_row}"

    # A second sheet holding the counts worth glancing at.
    s = wb.create_sheet("Summary")
    confirmed = sum(1 for r in rows
                    if (h1b.lookup_company(r.get("company", "")).get("filings") or 0) >= 10)
    by_portal: dict[str, int] = {}
    for r in rows:
        by_portal[_portal(r.get("apply_url", ""))] = by_portal.get(_portal(r.get("apply_url", "")), 0) + 1
    s.append(["Generated", datetime.now().strftime("%Y-%m-%d %H:%M")])
    s.append(["Total applications", len(rows)])
    s.append(["Confirmed H-1B sponsors", confirmed])
    s.append([])
    s.append(["By portal", ""])
    for k, v in sorted(by_portal.items(), key=lambda kv: -kv[1]):
        s.append([k, v])
    s.column_dimensions["A"].width = 26
    s.column_dimensions["B"].width = 20
    for cell in (s["A1"], s["A2"], s["A3"], s["A5"]):
        cell.font = Font(bold=True)

    _XLSX.parent.mkdir(parents=True, exist_ok=True)
    wb.save(_XLSX)
    return _XLSX


def main() -> None:
    path = build()
    print(f"[tracker] wrote {path}")


if __name__ == "__main__":
    main()
