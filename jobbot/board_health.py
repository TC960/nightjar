"""Which ATS boards keep 404ing, so discovery stops asking every night.

Board slugs are mined from posting URLs (board_discovery), and those URLs
outlive the board: a company deletes its board, is acquired, or moves ATS,
and the slug keeps coming back from the feeds. On 2026-09-27 that was 140 of
the 285 board fetch failures, re-requested every night.

A slug that returns **404 on DEAD_AFTER_NIGHTS separate nights in a row** is
marked dead and skipped. A dead slug is re-checked every RECHECK_DAYS days;
one success brings it straight back. A success clears the streak; a reset,
timeout or 5xx neither adds to it nor clears it (it says nothing about
whether the board exists). Nights, not runs: discovery can run more than once a day, and a board must
not die in one day.

State: data/board_health.json (data/ is gitignored). It also caches each
Greenhouse board's display name, so the per-board meta request is made once a
fortnight instead of every night.

Never raises to its caller: an unreadable or unwritable file means nothing is
skipped, which is exactly the old behaviour.
"""
from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path

PATH = Path(__file__).resolve().parent.parent / "data" / "board_health.json"
DEAD_AFTER_NIGHTS = 3
RECHECK_DAYS = 7
NAME_TTL_DAYS = 14


def _log(msg: str) -> None:
    print(f"[ats] {msg}", file=sys.stderr)


def _today() -> str:
    return _dt.date.today().isoformat()


def _days(a: str, b: str) -> int:
    try:
        return (_dt.date.fromisoformat(b) - _dt.date.fromisoformat(a)).days
    except (TypeError, ValueError):
        return 10 ** 6


def key(kind: str, slug: str) -> str:
    return f"{kind}:{slug.lower()}"


class Health:
    """Load once per run, update per board, save once at the end."""

    def __init__(self, path: Path | None = None, today: str | None = None):
        self.path = Path(path or PATH)
        self.today = today or _today()
        self.data: dict[str, dict] = {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.data = {k: v for k, v in (raw.get("boards") or {}).items() if isinstance(v, dict)}
        except FileNotFoundError:
            pass
        except Exception as exc:
            _log(f"board health file unreadable ({exc}); nothing skipped this run")
        self.newly_dead: list[str] = []
        self.revived: list[str] = []

    # -- decisions ---------------------------------------------------------

    def is_dead(self, kind: str, slug: str) -> bool:
        return bool((self.data.get(key(kind, slug)) or {}).get("dead_since"))

    def should_skip(self, kind: str, slug: str) -> bool:
        """Dead and not due for its periodic recheck."""
        e = self.data.get(key(kind, slug)) or {}
        if not e.get("dead_since"):
            return False
        return _days(e.get("last_checked") or e["dead_since"], self.today) < RECHECK_DAYS

    def cached_name(self, kind: str, slug: str) -> str:
        e = self.data.get(key(kind, slug)) or {}
        if e.get("name") and _days(e.get("name_at", ""), self.today) < NAME_TTL_DAYS:
            return str(e["name"])
        return ""

    # -- updates -----------------------------------------------------------

    def _entry(self, kind: str, slug: str) -> dict:
        return self.data.setdefault(key(kind, slug), {"kind": kind, "slug": slug})

    def set_name(self, kind: str, slug: str, name: str) -> None:
        if name:
            e = self._entry(kind, slug)
            e["name"], e["name_at"] = name, self.today

    def record_ok(self, kind: str, slug: str) -> None:
        e = self._entry(kind, slug)
        if e.get("dead_since"):
            self.revived.append(key(kind, slug))
        e.update({"last_ok": self.today, "last_checked": self.today, "streak_404": 0,
                  "dead_since": None})
        e.pop("last_404", None)

    def record_404(self, kind: str, slug: str) -> None:
        e = self._entry(kind, slug)
        if e.get("last_404") != self.today:  # one per night, however many runs
            e["streak_404"] = int(e.get("streak_404") or 0) + 1
            e["last_404"] = self.today
        e["last_checked"] = self.today
        if not e.get("dead_since") and e["streak_404"] >= DEAD_AFTER_NIGHTS:
            e["dead_since"] = self.today
            self.newly_dead.append(key(kind, slug))

    def record_transient(self, kind: str, slug: str) -> None:
        """A reset / timeout / 5xx says nothing about whether the board exists,
        so the 404 streak is left exactly as it was."""
        e = self._entry(kind, slug)
        e["last_transient"] = self.today

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"updated": self.today, "dead_after_nights": DEAD_AFTER_NIGHTS,
                                       "recheck_days": RECHECK_DAYS, "boards": self.data},
                                      indent=1, sort_keys=True) + "\n", encoding="utf-8")
            tmp.replace(self.path)
        except Exception as exc:
            _log(f"could not write board health ({exc})")

    def dead(self) -> list[str]:
        return sorted(k for k, e in self.data.items() if e.get("dead_since"))
