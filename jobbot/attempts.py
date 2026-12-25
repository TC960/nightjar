"""What the overnight agent tried, and what came of it.

## Why this exists

`sent.jsonl` records successes. Dedup reads it, so a submitted job never comes
back. That covers the happy path and nothing else.

Two cases fall straight through it, and both get worse every night the
pipeline runs unattended:

  * **Uncertain clicks.** The agent clicks submit and cannot confirm the
    outcome. AGENT-RULES is explicit that it must NOT record this to
    `sent.jsonl`, because a false ledger row breaks dedup permanently. But
    then nothing records it at all, the job stays in the queue, and tomorrow
    night the agent applies again. "Two applications to one opening is worse
    than none" -- and this is the path that produces exactly that.

  * **Parked jobs.** A CAPTCHA, a required account, a missing free text
    answer. These park correctly, stay in the queue, and get retried every
    single night forever. A CAPTCHA will not have resolved by tomorrow. The
    agent spends its budget re-deriving the same wall.

An agent cannot fix either of these by remembering, because it has no memory
between runs -- each night is a fresh agent session. So the memory lives here,
on disk.

## What an outcome means

  submitted   went to sent.jsonl too; this row is just the audit trail
  uncertain   clicked, could not verify. NEVER retried automatically.
              Only a person can resolve it, by checking the portal.
  parked      a STOP AND ASK condition fired. Retried after a cooling period,
              because some of these (a missing "why this company" answer) do
              get resolved by the candidate, while others (a CAPTCHA) never
              will.
  ineligible  the candidate cannot hold this job, and no amount of waiting
              changes that: a citizenship or security clearance requirement
              they do not meet, or a start date they cannot make. Blocked
              permanently.

## Why `ineligible` is separate from `parked`

Found during the first supervised dry run. A machine-learning internship
scored 92 and sat near the top of the queue. The sponsorship filter passed it,
"sponsorship unlabeled and no H-1B filing evidence found", because the filter
reads the *posting*, and the posting said nothing. The blocker was in the
application *form*:

    "Are you a US citizen? Eligibility for a US security clearance is
     required for this role, and that requires US citizenship."

For a candidate who is not a US citizen no amount of waiting changes that, and
a 14-day cooldown would have re-surfaced the job forever. Clearance and citizenship requirements routinely appear only
in form questions, so this will not be the last one.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_ATTEMPTS = _ROOT / "out" / "applications" / "attempts.jsonl"
_SENT = _ROOT / "out" / "applications" / "sent.jsonl"

#: Terminal outcomes. Anything else is rejected rather than silently stored.
#: `unparked` lifts an earlier park once the candidate has supplied what it was
#: waiting on, so the next run retries it instead of waiting out the cooldown.
#: It only ever cancels `parked`; submitted, uncertain and ineligible keep
#: blocking.
OUTCOMES = ("submitted", "uncertain", "parked", "ineligible", "unparked")

#: How long a parked job waits before the agent tries it again. Long enough
#: that a CAPTCHA-blocked posting is not retried nightly, short enough that a
#: question the candidate has since answered comes back around.
PARK_COOLDOWN_DAYS = 14


def _read() -> list[dict]:
    try:
        lines = _ATTEMPTS.read_text(encoding="utf-8").splitlines()
    except Exception:
        return []
    out: list[dict] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def attempts() -> list[dict]:
    return _read()


def record_attempt(
    job_id: str,
    company: str,
    title: str,
    outcome: str,
    reason: str = "",
    *,
    when: datetime | None = None,
    apply_url: str = "",
) -> bool:
    """Append one attempt. Returns False on a bad outcome. Never raises."""
    if outcome not in OUTCOMES:
        return False
    when = when or datetime.now()
    try:
        _ATTEMPTS.parent.mkdir(parents=True, exist_ok=True)
        with _ATTEMPTS.open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "job_id": (job_id or "").strip(),
                "company": (company or "").strip(),
                "title": (title or "").strip(),
                "outcome": outcome,
                "reason": reason,
                "apply_url": (apply_url or "").strip(),
                "attempted_at": when.isoformat(timespec="seconds"),
            }) + "\n")
        return True
    except Exception:
        return False


_ASHBY_JID = re.compile(r"^as-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
_GH_JID = re.compile(r"^gh-(\d+)$")


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def _portal_key(row: dict) -> str:
    """The job board's own id for the posting, from the URL or the job_id."""
    from . import portals

    key = portals.job_key(row.get("apply_url") or "")
    if key:
        return key
    jid = (row.get("job_id") or "").strip().lower()
    m = _ASHBY_JID.match(jid)
    if m:
        return f"ashby:{m.group(1)}"
    m = _GH_JID.match(jid)
    if m:
        return f"gh:{m.group(1)}"
    return ""


def keys_for(row: dict) -> set[str]:
    """Every identity a queue row or attempt row can be matched on.

    Match the redundancy of run_personal's dedup keys: the same posting
    arrives spelled differently across boards, so matching on one field alone
    silently lets a duplicate through. Two internships once parked for the
    candidate to choose between (the company capped applications) came back
    the next night from another source with new job_ids and "Engineer - Fleet
    Platform" for "Engineer, Fleet Platform", matched neither key, and were
    submitted. The portal-native id (`pk::`) and the punctuation-blind title
    (`rolen::`) close that gap.
    """
    keys: set[str] = set()
    company = (row.get("company") or "").strip().lower()
    title = (row.get("title") or "").strip().lower()
    jid = (row.get("job_id") or "").strip().lower()
    if jid:
        keys.add(f"jid::{jid}")
    if company and title:
        keys.add(f"role::{company}|{title}")
        keys.add(f"rolen::{_norm_title(company)}|{_norm_title(title)}")
    pk = _portal_key(row)
    if pk:
        keys.add(f"pk::{pk}")
    return keys


_keys = keys_for


def blocked_keys(now: datetime | None = None) -> set[str]:
    """Keys the overnight agent must not attempt tonight.

    Uncertain attempts are blocked forever -- until a human removes the row --
    because retrying one risks the duplicate application the uncertainty was
    about in the first place. Parked attempts are blocked for the cooldown.
    """
    now = now or datetime.now()
    cutoff = now - timedelta(days=PARK_COOLDOWN_DAYS)
    blocked: set[str] = set()
    parked: set[str] = set()
    for row in _read():
        outcome = row.get("outcome")
        if outcome == "unparked":
            parked -= _keys(row)
            continue
        # `submitted` blocks too.
        #
        # It used to not, on the reasoning that sent.jsonl already dedups.
        # It does -- but only when run_personal REBUILDS the queue. The queue
        # on disk is written before that night's submissions happen, so the
        # jobs submitted that night are still sitting in it, unblocked and
        # near the top by score. Any run of the apply phase without a fresh
        # discovery pass would apply to them a second time.
        if outcome in ("uncertain", "ineligible", "submitted"):
            blocked |= _keys(row)
        elif outcome == "parked":
            try:
                when = datetime.fromisoformat(row.get("attempted_at", ""))
            except Exception:
                # An unparseable timestamp is treated as recent. Skipping a job
                # wrongly costs one opening; retrying one wrongly can double
                # apply.
                parked |= _keys(row)
                continue
            if when > cutoff:
                parked |= _keys(row)
    return blocked | parked


def unpark(job_id: str, company: str, title: str, reason: str, *, apply_url: str = "") -> bool:
    """Lift a park so the next run retries the job (the candidate answered what it needed)."""
    return record_attempt(job_id, company, title, "unparked", reason, apply_url=apply_url)


def is_blocked(row: dict, now: datetime | None = None) -> bool:
    return bool(_keys(row) & blocked_keys(now))


def needs_human() -> list[dict]:
    """Uncertain attempts, which only a person can resolve.

    Each of these means: the agent clicked submit and could not confirm.
    Someone has to look at the portal and either confirm it landed (then add
    it to sent.jsonl) or clear the row so it can be retried.

    A job whose posting was verified since -- a `submitted` attempt, or a
    sent.jsonl row -- is resolved and left out, and a job claimed on two
    nights is listed once. The brief once listed about a hundred uncertain rows when most of
    those jobs were already verified, burying the few that were not.

    Resolution matches the posting only (job_id or the portal's own id),
    never company + title: two postings can share a title, and verifying one
    says nothing about the other. Blocking is unchanged -- `blocked_keys`
    still blocks every uncertain row.
    """
    rows = _read()
    verified: set[str] = set()
    for r in rows:
        if r.get("outcome") == "submitted":
            verified |= _posting_keys(r)
    try:
        sent_lines = _SENT.read_text(encoding="utf-8").splitlines()
    except Exception:
        sent_lines = []
    for line in sent_lines:
        try:
            verified |= _posting_keys(json.loads(line))
        except Exception:
            continue
    out: list[dict] = []
    seen: set[str] = set()
    for r in rows:
        if r.get("outcome") != "uncertain":
            continue
        keys = _posting_keys(r)
        if keys & verified or keys & seen:
            continue
        seen |= keys
        out.append(r)
    return out


def _posting_keys(row: dict) -> set[str]:
    """The posting-identity subset of `keys_for`: job_id and portal id."""
    return {k for k in keys_for(row) if k.startswith(("jid::", "pk::"))}
