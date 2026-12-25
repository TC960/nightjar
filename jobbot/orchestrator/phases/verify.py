"""Phase 3: verify every claimed submission before it counts.

Workers never write `sent.jsonl`; they write claims. This phase is the only
path from a claim to the ledger, and **the code decides, not the model**: the
verifier session proposes a verdict with evidence, and a claim is promoted
only when that evidence also passes checks the model cannot talk its way
past -- a Gmail message id, or page text that matches a success pattern on
the portal's own host. A verifier that fails outright leaves every claim
unverified, which records `uncertain` and blocks a retry; it never records a
submission.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import urlparse

from jobbot import attempts, notify, portals, telegram
from jobbot.orchestrator import agents, contracts
from jobbot.orchestrator.contracts import Claim, PhaseResult, RunContext, Verification

ROLE = "verifier"

ALLOWED_TOOLS = [
    "mcp__browseros-neo__tabs",
    "mcp__browseros-neo__read",
    "mcp__browseros-neo__grep",
    "mcp__browseros-neo__screenshot",
    "mcp__claude_ai_Gmail__search_threads",
    "mcp__claude_ai_Gmail__get_thread",
    "mcp__claude_ai_Gmail__get_message",
]

DISALLOWED_TOOLS = [
    "Bash", "Write", "Edit", "NotebookEdit",
    "mcp__browseros-neo__act", "mcp__browseros-neo__run", "mcp__browseros-neo__evaluate",
    "mcp__browseros-neo__navigate", "mcp__browseros-neo__upload",
    "mcp__claude_ai_Gmail__send_message", "mcp__claude_ai_Gmail__reply",
    "mcp__claude_ai_Gmail__forward", "mcp__claude_ai_Gmail__create_draft",
]

#: What a real confirmation page says. Deliberately requires a success
#: phrase; a bare page load, a redirect or a disabled button never matches.
_SUCCESS = re.compile(
    r"thank(?:s| you)[^.\n]{0,60}(?:appl|interest|submi)"
    r"|application (?:has been |was )?(?:received|submitted|sent)"
    r"|we(?:'ve| have) received your application"
    r"|successfully (?:submitted|applied)"
    r"|submission (?:received|complete)"
    r"|you(?:'ve| have) (?:successfully )?applied",
    re.I,
)

#: Form-error text wins over any success phrase on the same page. One form
#: read "Your form needs corrections" while an agent reported it submitted.
_FAILURE = re.compile(
    r"needs? corrections|this field is required|please (?:fix|complete|correct)"
    r"|there (?:was|were) (?:an )?errors?|could not be submitted",
    re.I,
)

_EVIDENCE_CHARS = 1500


def deny_unlisted(tool_name: str, tool_input: dict) -> str | None:
    """Deny hook: anything outside ALLOWED_TOOLS."""
    if tool_name in ALLOWED_TOOLS:
        return None
    return f"verifier may only read the browser and Gmail; {tool_name} is not allowed"


def page_evidence_ok(claim: Claim) -> bool:
    """Code-side check on page evidence. Independent of the model."""
    text = claim.evidence_text or ""
    if not text or _FAILURE.search(text) or not _SUCCESS.search(text):
        return False
    ev_url, apply_url = claim.evidence_url or "", claim.apply_url or ""
    if not ev_url:
        return False
    ev_portal, apply_portal = portals.portal_of(ev_url), portals.portal_of(apply_url)
    if apply_portal != "other":
        return ev_portal == apply_portal
    ev_host = (urlparse(ev_url).hostname or "").lower()
    apply_host = (urlparse(apply_url).hostname or "").lower()
    return bool(ev_host) and ev_host == apply_host


def decide(claim: Claim, proposal: dict | None) -> Verification:
    """Combine the model's proposal with the code-side checks."""
    if not proposal or proposal.get("verdict") != "verified":
        notes = (proposal or {}).get("notes", "") or "verifier did not verify this claim"
        return Verification(claim.job_id, claim.company, "unverified", notes=str(notes)[:500])
    kind = str(proposal.get("evidence_kind", "")).strip().lower()
    ref = str(proposal.get("evidence_ref", "")).strip()
    notes = str(proposal.get("notes", ""))[:500]
    if kind == "email" and ref:
        return Verification(claim.job_id, claim.company, "verified", "email", ref, notes)
    if kind == "page" and page_evidence_ok(claim):
        ref = ref or f"{claim.evidence_url} :: {(claim.evidence_text or '')[:200]}"
        return Verification(claim.job_id, claim.company, "verified", "page", ref, notes)
    return Verification(
        claim.job_id, claim.company, "unverified", kind, ref,
        f"model said verified but evidence failed code checks ({kind or 'no kind'}). {notes}"[:500],
    )


def _prompt(claims: list[Claim]) -> str:
    items = []
    for c in claims:
        items.append({
            "job_id": c.job_id, "company": c.company, "title": c.title,
            "apply_url": c.apply_url, "evidence_url": c.evidence_url,
            "evidence_text": (c.evidence_text or "")[:_EVIDENCE_CHARS],
        })
    return (
        "You verify job applications that other agents CLAIM they submitted. "
        "A claim is not evidence. For each claim below, find independent proof "
        "that the application was received:\n"
        "1. Gmail: search the company name with newer_than:2d for an application "
        "confirmation. If found, evidence_kind is \"email\" and evidence_ref is the "
        "Gmail message id.\n"
        "2. Otherwise judge evidence_text, captured from the page right after the "
        "click. It counts only if it plainly says the application was received or "
        "submitted; a form with errors or a bare job page does not. Then "
        "evidence_kind is \"page\".\n"
        "If you find neither, the verdict is \"unverified\". Never guess. You may "
        "read browser tabs but must not click, type or navigate.\n\n"
        f"Claims:\n{json.dumps(items, indent=1)}\n\n"
        "End your reply with one ```json block: a list of objects "
        "{job_id, verdict: \"verified\"|\"unverified\", evidence_kind, evidence_ref, notes}."
    )


def _sent_job_ids() -> set[str]:
    try:
        text = notify._LEDGER.read_text(encoding="utf-8")
    except Exception:
        return set()
    ids = set()
    for line in text.splitlines():
        if line.strip():
            try:
                ids.add(str(json.loads(line).get("job_id", "")))
            except Exception:
                continue
    return ids


def _queue_row(ctx: RunContext, job_id: str) -> dict:
    for row in ctx.queue_rows:
        if str(row.get("job_id")) == job_id:
            return row
    return {}


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")[:40] or "unknown"


def _write_uncertain_note(claim: Claim, v: Verification) -> None:
    d = contracts.NEEDS_REVIEW
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"UNCERTAIN-{_slug(claim.company)}-{_slug(claim.job_id)}.md"
    path.write_text(
        f"# UNCERTAIN: {claim.company} - {claim.title}\n\n"
        f"A worker claimed it submitted this application; the verifier found no "
        f"evidence. It is recorded `uncertain`, which blocks any retry until you "
        f"resolve it. Check the portal yourself: if it landed, add it to "
        f"`sent.jsonl`; if not, clear the row in `attempts.jsonl`.\n\n"
        f"- job_id: `{claim.job_id}`\n- apply_url: {claim.apply_url}\n"
        f"- evidence_url: {claim.evidence_url or '(none)'}\n"
        f"- claimed_at: {claim.claimed_at}\n- verifier notes: {v.notes}\n\n"
        f"## Page text the worker captured\n\n```\n{(claim.evidence_text or '(none)')[:2000]}\n```\n",
        encoding="utf-8",
    )


async def run(ctx: RunContext) -> PhaseResult:
    started = datetime.now().isoformat(timespec="seconds")
    claims = [c for c in contracts.read_claims(ctx.run_id) if c.outcome == "submitted"]
    if not claims:
        return PhaseResult("verify", "ok", counts={"claimed": 0, "verified": 0, "unverified": 0},
                           started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"))

    proposals: dict[str, dict] = {}
    notes: list[str] = []
    try:
        res = await agents.run_agent(
            role=ROLE,
            prompt=_prompt(claims),
            system="You are a strict, read-only verifier. Evidence or nothing.",
            allowed_tools=ALLOWED_TOOLS,
            disallowed_tools=DISALLOWED_TOOLS,
            max_turns=60,
            deny_hooks=[deny_unlisted],
        )
        if res.ok:
            parsed = agents.extract_json(res.text or "")
            if isinstance(parsed, list):
                for p in parsed:
                    if isinstance(p, dict) and p.get("job_id"):
                        proposals[str(p["job_id"])] = p
            else:
                notes.append("verifier returned no JSON list; every claim is unverified")
        else:
            notes.append(f"verifier session failed: {res.error}; every claim is unverified")
    except Exception as exc:  # the runtime itself broke
        notes.append(f"verifier crashed: {exc}; every claim is unverified")

    verifications = [decide(c, proposals.get(c.job_id)) for c in claims]

    out = ctx.dir / "verified.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as f:
        for v in verifications:
            f.write(json.dumps(v.__dict__) + "\n")

    already = _sent_job_ids()
    promoted = duplicates = unverified = 0
    for claim, v in zip(claims, verifications):
        if v.verdict == "verified":
            if claim.job_id in already:
                duplicates += 1
                continue
            row = _queue_row(ctx, claim.job_id)
            notify.record_sent({
                "job_id": claim.job_id,
                "company": claim.company,
                "title": claim.title,
                "apply_url": claim.apply_url,
                "score": claim.score if claim.score is not None else row.get("score"),
                "sponsorship_confidence": claim.sponsorship_confidence
                or row.get("sponsorship_confidence", ""),
                # The confirmation says where the role is.
                "location": row.get("location", ""),
                "pdf": telegram.pdf_for(claim.job_id),
            })
            attempts.record_attempt(claim.job_id, claim.company, claim.title, "submitted",
                                    f"verified by {v.evidence_kind}: {v.evidence_ref[:120]}",
                                    apply_url=claim.apply_url)
            already.add(claim.job_id)
            promoted += 1
        else:
            unverified += 1
            attempts.record_attempt(claim.job_id, claim.company, claim.title, "uncertain",
                                    "worker claimed submit; verifier found no evidence",
                                    apply_url=claim.apply_url)
            _write_uncertain_note(claim, v)

    status = "degraded" if unverified else "ok"
    return PhaseResult(
        "verify", status,
        counts={"claimed": len(claims), "verified": promoted, "unverified": unverified,
                "already_sent": duplicates},
        artifacts={"verified": str(out)},
        notes=notes,
        started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"),
    )
