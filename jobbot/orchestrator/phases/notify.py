"""Phase 4: confirmations to Telegram, with the application PDF and screenshots.

Telegram is optional. Its Bot API is a plain HTTPS call, so this phase sends
from code with no agent session and no MCP tool: nothing here can relay
anything other than what `jobbot.telegram` builds. Without
TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID the phase is `skipped` and every row
stays pending in sent.jsonl, so nothing is lost; the first run after Telegram
is set up reports the backlog in one message.

A row is marked notified only when Telegram accepted its message AND every
attachment. When nothing is pending, nothing is sent. Otherwise the FIRST
message is the canary: if it did not land, nothing is marked and the next run
retries everything. `mark_notified` rewrites `sent.jsonl`, so this phase runs
after every apply worker and the verifier have finished -- the orchestrator's
ordering.
"""
from __future__ import annotations

from datetime import datetime

from jobbot import notify, personal_config, telegram
from jobbot.orchestrator.contracts import PhaseResult, RunContext


def _today(row: dict) -> bool:
    return str(row.get("submitted_at", "")).startswith(datetime.now().date().isoformat())


def digest_summary(rows: list[dict]) -> str:
    """One message covering every pending confirmation.

    Used when `TELEGRAM_DIGEST_AT` is set: a single update at a milestone
    instead of a message per application.
    """
    lines = [f"{len(rows)} applications submitted and verified.", ""]
    for r in rows:
        company = (r.get("company") or "?").strip()
        title = (r.get("title") or "").strip()
        lines.append(f"- {company} — {title}" if title else f"- {company}")
    return "\n".join(lines)


def backlog_summary(rows: list[dict]) -> str:
    """One message for confirmations older than today.

    They predate PDF capture, so there is nothing to attach, and 80 separate
    messages for last week's applications would bury tonight's.
    """
    companies: list[str] = []
    for r in rows:
        c = (r.get("company") or "").strip()
        if c and c not in companies:
            companies.append(c)
    return (f"Earlier applications, {len(rows)} confirmed and not yet reported:\n"
            + "\n".join(f"- {c}" for c in companies))


async def run(ctx: RunContext) -> PhaseResult:
    started = datetime.now().isoformat(timespec="seconds")

    def done(status: str, counts: dict, notes: list[str]) -> PhaseResult:
        return PhaseResult("notify", status, counts=counts, notes=notes, started_at=started,
                           ended_at=datetime.now().isoformat(timespec="seconds"))

    if ctx.mode == "prepare":
        return done("skipped", {}, ["prepare mode submits nothing, so there is nothing to confirm"])

    pending = notify.pending_confirmations()
    if not pending:
        return done("ok", {"pending": 0, "messages": 0, "sent": 0, "marked": 0},
                    ["nothing pending; no message sent"])

    if not telegram.configured():
        # Optional channel: not set up is not a problem with the run.
        return done("skipped", {"pending": len(pending), "messages": 0, "sent": 0, "marked": 0},
                    [f"Telegram not configured (optional: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID "
                     f"in .env); {len(pending)} confirmation(s) stay pending in sent.jsonl"])

    # Digest mode: stay silent until the milestone, then send exactly one
    # message. Holding is `ok`, not `degraded` -- nothing failed and nothing
    # is lost; the rows stay pending and are released when the threshold is
    # reached or lowered.
    threshold = personal_config.TELEGRAM_DIGEST_AT
    if threshold > 0:
        if len(pending) < threshold:
            return done("ok", {"pending": len(pending), "messages": 0, "sent": 0, "marked": 0},
                        [f"digest mode: holding {len(pending)} confirmation(s), "
                         f"sending one update at {threshold}"])
        text = digest_summary(pending)
        ok = False
        try:
            ok = bool(telegram.send_text(text))
        except Exception as exc:  # jobbot.telegram never raises; belt and braces
            notes = [f"telegram send crashed: {exc}"]
        if not ok:
            return done("degraded",
                        {"pending": len(pending), "messages": 1, "sent": 0, "marked": 0},
                        ["digest not delivered; marked nothing so the next run retries"])
        marked = notify.mark_notified({str(r.get("job_id", "")) for r in pending
                                       if r.get("job_id")})
        return done("ok", {"pending": len(pending), "messages": 1, "sent": 1, "marked": marked},
                    [f"digest mode: one update sent covering {len(pending)} application(s)"])

    today = [r for r in pending if _today(r)]
    older = [r for r in pending if not _today(r)]
    # (send, job_ids it covers), in order. Message 0 is the canary.
    plan: list[tuple] = [((lambda r=r: telegram.announce_application(r)), [str(r.get("job_id", ""))])
                         for r in today]
    if older:
        text = backlog_summary(older)
        plan.append(((lambda: telegram.send_text(text)), [str(r.get("job_id", "")) for r in older]))

    notes: list[str] = []
    delivered: list[bool] = []
    for send, _ in plan:
        try:
            delivered.append(bool(send()))
        except Exception as exc:  # jobbot.telegram never raises; belt and braces
            notes.append(f"telegram send crashed: {exc}")
            delivered.append(False)
        if not delivered[0]:
            break  # the canary failed: the channel may be broken, stop here

    sent = sum(delivered)
    if not delivered[0]:
        notes.append("first message not delivered; marked nothing so the next run retries")
        return done("degraded", {"pending": len(pending), "messages": len(plan), "sent": sent, "marked": 0},
                    notes)

    to_mark = {j for (_, ids), ok in zip(plan, delivered) if ok for j in ids if j}
    marked = notify.mark_notified(to_mark) if to_mark else 0
    failed = len(plan) - sent
    if failed:
        notes.append(f"{failed} message(s) not delivered; their rows stay pending")
    return done("degraded" if failed else "ok",
                {"pending": len(pending), "messages": len(plan), "sent": sent, "marked": marked}, notes)
