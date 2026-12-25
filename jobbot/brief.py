"""The morning brief: what a run actually did, read from disk.

## Why this is a module and not a print statement

It is deliberately built from the state files -- `sent.jsonl`,
`attempts.jsonl`, `needs-review/` -- and never from an agent's own account of
its night. On the first day this pipeline ran, four agents reported work they
had not done, in confident, well formatted prose. The brief exists to be the
thing that disagrees with them.

It lives here rather than inline in a shell driver because there is more than
one way this pipeline runs (a shell script, the orchestrator, a scheduled
task), and a brief that differs between them is a brief nobody can trust.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


def _rows(path: Path) -> list[dict]:
    try:
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    except Exception:
        return []


def render(today: str | None = None) -> str:
    """Return the brief as text. Never raises."""
    today = today or datetime.date.today().isoformat()
    out: list[str] = []

    sent = _rows(_ROOT / "out/applications/sent.jsonl")
    fresh = [s for s in sent if str(s.get("submitted_at", "")).startswith(today)]
    out.append(f"submitted today: {len(fresh)}  (ledger total {len(sent)})")
    for s in fresh:
        out.append(f"  {str(s.get('company', '?'))[:28]:30} {str(s.get('title', '?'))[:44]}")

    # Count JOBS, not files. Most parked jobs leave a .md note AND a .pdf page
    # capture, so globbing '*' once reported 33 for 19 real jobs.
    parked = sorted((_ROOT / "needs-review").glob("*.md"))
    out.append(f"\nparked for review: {len(parked)} job(s)")
    for p in parked[-15:]:
        out.append(f"  {p.stem}")

    # Uncertain clicks are the only thing here that can become a duplicate
    # application, so they stay listed every morning until someone resolves them.
    try:
        from . import attempts

        unsure = attempts.needs_human()
    except Exception as exc:  # pragma: no cover - defensive
        out.append(f"\ncould not read attempts ledger: {exc}")
        unsure = []

    if unsure:
        out.append(f"\n!! {len(unsure)} UNCERTAIN - clicked submit, could not confirm.")
        out.append("   Check the portal yourself. If it landed, add it to sent.jsonl;")
        out.append("   if it did not, clear the row in out/applications/attempts.jsonl.")
        for r in unsure:
            out.append(
                f"  {str(r.get('attempted_at', ''))[:10]} "
                f"{str(r.get('company', '?'))[:24]:26} {str(r.get('title', '?'))[:34]}"
            )

    return "\n".join(out)


def main() -> None:
    print(render())


if __name__ == "__main__":
    main()
