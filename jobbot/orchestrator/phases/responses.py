"""Phase: read employer replies from Gmail into out/applications/responses.jsonl.

Two uses: stop applying to companies that have already rejected the
candidate, and track what heard back per role. Runs before discover and
apply, so a rejection read tonight keeps that company out of tonight's slices
(`apply._drop_rejected`). Needs the claude.ai Gmail connector in the user's
Claude Code; without it the session fails and the phase is `degraded`.

The session can only READ Gmail -- no Bash, no files, no browser -- and
returns proposals as JSON. `jobbot.responses.record` decides: an item without
a Gmail message id, a known status and a company is refused. Any failure is
`degraded`, never `failed`; a missed scan costs one night of the old
behaviour and nothing else.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from jobbot import responses
from jobbot.orchestrator import agents
from jobbot.orchestrator.contracts import PhaseResult, RunContext

ROLE = "responses"

ALLOWED_TOOLS = [
    "mcp__claude_ai_Gmail__search_threads",
    "mcp__claude_ai_Gmail__get_thread",
    "mcp__claude_ai_Gmail__get_message",
]

DISALLOWED_TOOLS = [
    "Bash", "Write", "Edit", "NotebookEdit", "Read", "Glob", "Grep",
    "mcp__claude_ai_Gmail__send_message", "mcp__claude_ai_Gmail__reply",
    "mcp__claude_ai_Gmail__forward", "mcp__claude_ai_Gmail__create_draft",
]

#: The first scan reaches back to a day before the first application (or this
#: many days when the ledger has no dates); later scans overlap the previous
#: one by a few days (message ids dedupe the overlap).
FIRST_SCAN_DAYS = 90
OVERLAP_DAYS = 3


def deny_unlisted(tool_name: str, tool_input: dict) -> str | None:
    if tool_name in ALLOWED_TOOLS:
        return None
    return f"the responses session may only read Gmail; {tool_name} is not allowed"


def _first_day() -> str:
    """Gmail `after:` date for the first scan: the day before the earliest
    application in sent.jsonl, else FIRST_SCAN_DAYS ago."""
    days = []
    for r in responses.sent_rows():
        try:
            days.append(datetime.fromisoformat(str(r.get("submitted_at") or "")[:10]))
        except ValueError:
            continue
    first = min(days) if days else datetime.now() - timedelta(days=FIRST_SCAN_DAYS - 1)
    return (first - timedelta(days=1)).strftime("%Y/%m/%d")


def _since() -> str:
    """Gmail `after:` date: a few days before the newest recorded response."""
    rows = responses.load()
    stamps = [str(r.get("recorded_at") or "")[:10] for r in rows]
    stamps = [s for s in stamps if s]
    if not stamps:
        return _first_day()
    try:
        newest = datetime.fromisoformat(max(stamps))
    except ValueError:
        return _first_day()
    return (newest - timedelta(days=OVERLAP_DAYS)).strftime("%Y/%m/%d")


def _companies() -> list[str]:
    names: dict[str, str] = {}
    for r in responses.sent_rows():
        c = (r.get("company") or "").strip()
        if c:
            names.setdefault(responses.norm_company(c), c)
    return sorted(names.values(), key=str.lower)


def build_prompt(since: str, companies: list[str]) -> str:
    return (
        "You read the job candidate's Gmail to find employer RESPONSES to job applications "
        "they submitted. Read only: never send, reply, draft, label or delete anything.\n\n"
        f"Search mail after:{since}. A response is an email from an employer or its ATS "
        "(Greenhouse, Ashby, Lever, Workday, ...) that goes beyond the automatic "
        "'we received your application' confirmation. Ignore confirmations, verification "
        "codes, job alerts, newsletters and LinkedIn notifications.\n\n"
        "Run several searches and page through them, for example: "
        f"`after:{since} (unfortunately OR \"not moving forward\" OR \"other candidates\" OR "
        "\"decided not to\" OR \"not to move forward\")`, "
        f"`after:{since} (interview OR \"next steps\" OR \"schedule a call\" OR \"phone screen\")`, "
        f"`after:{since} (assessment OR hackerrank OR codesignal OR \"coding challenge\")`, "
        f"`after:{since} offer`. Any Gmail labels the candidate uses for job mail are a "
        "starting point at most, not a verdict: a thread labelled as a rejection may be only "
        "an application-received confirmation, and real rejections may be unlabelled. "
        "Classify every email by what it says.\n\n"
        "The candidate has applied to these companies (an email may name a variant):\n"
        + ", ".join(companies)
        + "\n\nClassify each response as exactly one of: rejected, interview, assessment, offer, "
        "other_response. An assessment is a real test (HackerRank, CodeSignal, CoderPad, a "
        "take-home); a short screening questionnaire is other_response. Reminders and "
        "reschedules belong to the same process: report them, code counts each process once. Record only what the email itself says. If it does not name the role, "
        "leave role empty: never fill it in from the list above. If you are unsure an email is "
        "a response, leave it out. Finding none is a correct answer.\n\n"
        "End with one ```json block:\n"
        "{\"responses\": [{\"message_id\": \"<gmail message id>\", \"thread_id\": \"...\", "
        "\"date\": \"YYYY-MM-DD\", \"from\": \"<verbatim>\", \"subject\": \"<verbatim>\", "
        "\"company\": \"<employer as the email names it>\", \"role\": \"<as named, or empty>\", "
        "\"status\": \"rejected|interview|assessment|offer|other_response\", "
        "\"evidence\": \"<verbatim quote under 25 words>\"}]}"
    )


async def run(ctx: RunContext) -> PhaseResult:
    started = datetime.now().isoformat(timespec="seconds")

    def done(status: str, notes: list[str], counts: dict | None = None) -> PhaseResult:
        return PhaseResult("responses", status, counts=counts or {}, notes=notes,
                           started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"))

    if ctx.mode == "prepare":
        return done("skipped", ["prepare mode skips the Gmail scan"])
    companies = _companies()
    if not companies:
        return done("skipped", ["nothing submitted yet, so nothing to hear back from"])
    since = _since()
    try:
        res = await agents.run_agent(
            role=ROLE,
            prompt=build_prompt(since, companies),
            system="You read email and report what it says. You never write, send or guess.",
            allowed_tools=ALLOWED_TOOLS,
            disallowed_tools=DISALLOWED_TOOLS,
            max_turns=120,
            deny_hooks=[deny_unlisted],
        )
    except Exception as exc:
        return done("degraded", [f"responses session crashed: {type(exc).__name__}: {exc}"])
    if not getattr(res, "ok", False):
        return done("degraded", [f"responses session failed: {getattr(res, 'error', '') or 'unknown'}"])
    parsed = agents.extract_json(getattr(res, "text", "") or "")
    items = parsed.get("responses") if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        return done("degraded", ["responses session returned no JSON list"])

    before = responses.processes()
    new, refused = responses.record(items, f"orchestrator responses {ctx.run_id}")
    after = responses.processes()
    # Report hiring processes, not emails: three emails about one interview
    # are one interview.
    by_status = {k: after.get(k, 0) - before.get(k, 0) for k in after
                 if after.get(k, 0) != before.get(k, 0)}
    rejected = responses.rejected_companies()
    detail = ", ".join(f"{k} {v:+d}" for k, v in sorted(by_status.items())) or "no change"
    notes = [f"scanned Gmail after {since}: {len(new)} new email(s); processes {detail}; "
             f"{len(rejected)} company(ies) excluded after a rejection"]
    for item, why in refused[:10]:
        notes.append(f"refused {json.dumps(item)[:160]}: {why}")
    counts = {"new": len(new), "refused": len(refused), "rejected_companies": len(rejected),
              **{f"{k}_processes": v for k, v in after.items()}}
    return done("ok", notes, counts)
