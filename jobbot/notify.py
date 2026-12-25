"""The application ledger, `out/applications/sent.jsonl`.

Every verified submission is one line here, written only by the verify phase
(`record_sent`). Dedup reads it, so it is append-only: a crashed run cannot
lose history. Each row carries `notified: false` until the notify phase has
delivered its confirmation (`pending_confirmations`, `mark_notified`), so a
confirmation survives a crashed or interrupted session and is never sent twice.

Delivery itself lives in `jobbot/telegram.py` (optional) and
`orchestrator/phases/notify.py`. There is no separate "pipeline starting"
canary message: nothing is sent when nothing is pending, and the FIRST real
confirmation is the canary -- if it is not confirmed delivered, nothing is
marked and the next run retries.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

#: Where the submission stage records what it sent, so confirmations survive a
#: crashed or interrupted session.
_LEDGER = Path(__file__).resolve().parent.parent / "out" / "applications" / "sent.jsonl"


def _readable_location(raw: str) -> str:
    """Ashby writes "US | Massachusetts | Boston"; a message should read
    "Boston, Massachusetts". Other sources are already human-readable."""
    raw = raw.strip()
    if "|" not in raw:
        return raw
    parts = [x.strip() for x in raw.split("|") if x.strip()]
    if parts and parts[0].upper() in ("US", "USA", "UNITED STATES"):
        parts = parts[1:]
    return ", ".join(reversed(parts))


def record_sent(row: dict, when: datetime | None = None) -> None:
    """Append a submitted application to the ledger. Never raises."""
    when = when or datetime.now()
    try:
        _LEDGER.parent.mkdir(parents=True, exist_ok=True)
        with _LEDGER.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "job_id": row.get("job_id", ""),
                "company": row.get("company", ""),
                "title": row.get("title", ""),
                "apply_url": row.get("apply_url", ""),
                "score": row.get("score"),
                # Persisted because confirmations are built from the ledger, not
                # from the original row -- without it every message read
                # "sponsorship unconfirmed", including for confirmed sponsors.
                "sponsorship_confidence": row.get("sponsorship_confidence", ""),
                # Persisted so the confirmation can say where the role is.
                "location": row.get("location", ""),
                # PDF of the filled form, captured by the worker just before
                # submit. Sent to Telegram with the confirmation.
                "pdf": row.get("pdf", ""),
                "submitted_at": when.isoformat(timespec="seconds"),
                "notified": False,
            }) + "\n")
    except Exception:
        pass


def pending_confirmations() -> list[dict]:
    """Applications recorded as submitted but not yet confirmed. Never raises."""
    try:
        rows = [json.loads(line) for line in _LEDGER.read_text(encoding="utf-8").splitlines() if line.strip()]
    except Exception:
        return []
    return [r for r in rows if not r.get("notified")]


def mark_notified(job_ids: set[str]) -> int:
    """Flag confirmations as delivered so they are not sent twice. Returns the
    count updated. Never raises."""
    try:
        rows = [json.loads(line) for line in _LEDGER.read_text(encoding="utf-8").splitlines() if line.strip()]
    except Exception:
        return 0
    updated = 0
    for r in rows:
        if r.get("job_id") in job_ids and not r.get("notified"):
            r["notified"] = True
            updated += 1
    try:
        _LEDGER.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    except Exception:
        return 0
    return updated
