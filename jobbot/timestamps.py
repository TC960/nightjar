"""Shared datetime parsing for Sheet strings and Discord timestamps."""

from __future__ import annotations

from datetime import datetime, timezone


def parse_dt(value: str) -> datetime | None:
    """Best-effort parse of an ISO-ish datetime/date string to an aware datetime."""
    raw = (value or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y"):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def date_posted_epoch(value: str) -> int | None:
    """UNIX epoch (seconds) for a date_posted string, or None if unparseable."""
    dt = parse_dt(value)
    return int(dt.timestamp()) if dt else None


def date_posted_iso(value: str) -> str | None:
    """ISO-8601 timestamp for Discord embed `timestamp`, or None."""
    dt = parse_dt(value)
    return dt.isoformat().replace("+00:00", "Z") if dt else None
