"""Last phase, always runs: the brief, built from files -- never from agent text."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime

from .. import contracts as C

#: Set by the runner before this phase so alerts reach the brief.
ALERTS: list[str] = []
#: False for the watcher's fast-lane runs (orchestrator --fast).
SEND_TELEGRAM = True


def verifications(run_id: str) -> dict[str, C.Verification]:
    path = C.run_dir(run_id) / "verified.jsonl"
    out: dict[str, C.Verification] = {}
    if not path.exists():
        return out
    known = set(C.Verification.__dataclass_fields__)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            d = json.loads(line)
            v = C.Verification(**{k: d[k] for k in d if k in known})
        except Exception:
            continue
        out[v.job_id] = v
    return out


def counts(run_id: str) -> dict[str, dict[str, int]]:
    """portal -> {verified, unverified, parked, ineligible, uncertain, skipped}."""
    ver = verifications(run_id)
    table: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for c in C.read_claims(run_id):
        row = table[c.portal or "?"]
        if c.outcome == "submitted":
            v = ver.get(c.job_id)
            row["verified" if v and v.verdict == "verified" else "unverified"] += 1
        else:
            row[c.outcome] += 1
    return {p: dict(r) for p, r in table.items()}


def _handoff_section(ctx: C.RunContext) -> list[str]:
    """Forms a worker filled and left open for the candidate to submit
    (contracts.HANDOFF_PORTALS, e.g. Lever's hCaptcha)."""
    rows = [c for c in C.read_claims(ctx.run_id) if (c.reason or "").startswith(C.HANDOFF_PREFIX)]
    if not rows:
        return []
    out = ["", f"## Ready for you to submit: {len(rows)}",
           "Filled and verified, tab left open; the agents cannot submit these "
           "(e.g. Lever's hCaptcha)."]
    out += [f"- {c.company} — {c.title}: {c.apply_url}" for c in rows]
    return out


def _ats_section(ctx: C.RunContext) -> list[str]:
    """ATS keyword tailoring (docs/ats-keywords.md), read from the run's
    ats_keywords.json. Absent when tailoring did not run."""
    try:
        data = json.loads((C.run_dir(ctx.run_id) / "ats_keywords.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = [e for e in data.get("entries", []) if isinstance(e, dict)]
    if not entries:
        return []
    by: dict[str, int] = defaultdict(int)
    unmatched: dict[str, int] = defaultdict(int)
    for e in entries:
        by[str(e.get("status"))] += 1
        for u in e.get("unmatched") or []:
            unmatched[u] += 1
    out = ["", "## ATS keywords",
           f"Resumes built: {by['tailored']} tailored · {by['unchanged']} already in order · "
           f"{by['no_match']} no match · {by['skipped']} skipped · {by['fallback']} fell back "
           "(those send the base resume). Per job: `python -m jobbot.ats_keywords show <job_id>`."]
    gates: dict[str, int] = defaultdict(int)
    for e in entries:
        if e.get("status") != "tailored":
            for g in e.get("gates_failed") or []:
                gates[g] += 1
    if gates:
        out.append("Format gates that sent the base resume instead (1 page, no new wraps, same "
                   "positions/fonts/margins): " + ", ".join(
                       f"{k} ×{n}" for k, n in sorted(gates.items(), key=lambda kv: (-kv[1], kv[0]))))
    swapped = [e for e in entries if e.get("status") == "tailored" and e.get("dropped")]
    if swapped:
        out.append(f"{len(swapped)} tailored resume(s) swapped out optional skills the posting did "
                   "not mention (core skills are never removed).")
    for e in entries:
        if e.get("status") == "fallback":
            out.append(f"- fell back: {e.get('company')} — {e.get('reason')}")
    top = sorted(unmatched.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    if top:
        out.append("Posting keywords **not** in your skills pool, never added: "
                   + ", ".join(f"{k} ×{n}" for k, n in top))
        out.append("If you have one: `python -m jobbot.ats_keywords approve \"<skill>\"`.")
    return out


def _rescued_section(ctx: C.RunContext, summary: dict | None = None) -> list[str]:
    """Jobs the ranker dropped and the reviewer put back (jobbot/drop_review.py).

    Read from data/drop_review_last.json; shown only when that pass ran during
    this run (a stale file from an earlier night says nothing about tonight).
    """
    try:
        from jobbot import drop_review
        summary = summary if summary is not None else drop_review.last_summary()
        if not isinstance(summary, dict):
            return []
        try:
            run_start = datetime.strptime(ctx.run_id, "%Y%m%d-%H%M%S").astimezone()
            if datetime.fromisoformat(str(summary.get("at"))) < run_start:
                return []
        except ValueError:
            pass
        rescues = [r for r in summary.get("rescues") or [] if isinstance(r, dict)]
        out = ["", f"## Rescued by review: {len(rescues)}",
               f"The ranker dropped these; a second Haiku pass judged the drop wrong and put them "
               f"back in the queue. Reviewed {summary.get('reviewed', 0)}, agreed "
               f"{summary.get('agreed', 0)}, rescues over the nightly cap "
               f"{summary.get('rescue_capped', 0)}, failed {summary.get('failed', 0)}."]
        out += [f"- {r.get('company')} — {r.get('title')}: {r.get('original_score')} → "
                f"{r.get('score')} ({r.get('reason', '')})" for r in rescues]
        demotions = [r for r in summary.get("demotions") or [] if isinstance(r, dict)]
        if demotions:
            out.append(f"Taken out of the queue: {len(demotions)} job(s) the ranker kept although "
                       "its own reason said you are ineligible, confirmed by the reviewer.")
            out += [f"- {r.get('company')} — {r.get('title')}: {r.get('original_score')} → "
                    f"{r.get('score')} ({r.get('reason', '')})" for r in demotions]
        return out
    except Exception:
        return []


def _accounts_section(ctx: C.RunContext) -> list[str]:
    """Accounts created in the candidate's name during this run.

    Five Workday accounts were once created overnight and the brief said
    nothing about them. Anything created in the candidate's name belongs in
    the brief, whether or not it led to a submission.
    """
    try:
        from jobbot import accounts
        run_start = datetime.strptime(ctx.run_id, "%Y%m%d-%H%M%S")
        rows = [r for r in accounts.ledger_rows()
                if datetime.fromisoformat(r.get("created_at", "1970-01-01")) >= run_start]
    except Exception:
        return []
    if not rows:
        return []
    out = ["", f"## Accounts created in your name this run: {len(rows)}"]
    out += [f"- {r.get('portal')} · {r.get('tenant')} (Keychain `{r.get('keychain_service')}`)" for r in rows]
    return out


def render(ctx: C.RunContext, alerts: list[str]) -> str:
    lines = [f"# Run {ctx.run_id} ({ctx.mode})", ""]
    lines.append("## Phases")
    for r in ctx.results:
        lines.append(f"- {r.phase}: {r.status}" + (f" — {r.notes[0]}" if r.notes else ""))
    lines += ["", "## Applications by portal",
              "| portal | submitted (verified) | submitted (UNVERIFIED) | not submitted: filled or unsure | parked | ineligible |",
              "|---|---|---|---|---|---|"]
    table = counts(ctx.run_id)
    tot = defaultdict(int)
    for portal in sorted(table):
        r = table[portal]
        # `uncertain` claims are NOT submissions: in prepare mode they are
        # filled forms left open; in clean mode the worker itself could not
        # tell whether its click landed. Counting them as unverified
        # submissions (as the first version did) made a prepare run with
        # zero clicks read as "3 claimed submissions had no evidence".
        cells = [r.get("verified", 0), r.get("unverified", 0), r.get("uncertain", 0),
                 r.get("parked", 0), r.get("ineligible", 0)]
        for k, n in zip(("v", "u", "c", "p", "i"), cells):
            tot[k] += n
        lines.append(f"| {portal} | " + " | ".join(str(n) for n in cells) + " |")
    lines.append(f"| **total** | {tot['v']} | {tot['u']} | {tot['c']} | {tot['p']} | {tot['i']} |")
    if tot["u"]:
        lines.append("")
        lines.append(f"**{tot['u']} claimed submission(s) had no evidence.** Check them yourself; "
                     "see needs-review/UNCERTAIN-*.md.")
    if tot["c"]:
        lines.append("")
        lines.append(
            f"{tot['c']} form(s) filled but not submitted — prepared in prepare mode, or the "
            "worker could not tell whether its click landed. Their tabs are left open."
            if ctx.mode == "prepare" else
            f"**{tot['c']} job(s) where the worker clicked but could not confirm.** Check the "
            "portal before re-applying; they are blocked from retry.")
    lines += ["", "## Alerts"]
    lines += [f"- {a}" for a in alerts] or ["- none"]
    lines += _handoff_section(ctx)
    lines += _rescued_section(ctx)
    lines += _ats_section(ctx)
    lines += _accounts_section(ctx)
    try:
        from jobbot import brief as legacy
        lines += ["", "## Standing state", "", legacy.render()]
    except Exception as e:
        lines += ["", f"(standing-state brief unavailable: {e})"]
    return "\n".join(lines) + "\n"


def _refresh_trackers() -> list[str]:
    """Rebuild applications.xlsx after verify, so it includes tonight's
    submissions and replies. nightly.sh's rebuild runs in discover, a night
    behind. Never raises; skipped under a test runner so no test overwrites
    the real file."""
    import sys
    if "unittest" in sys.modules or "_pytest" in sys.modules:
        return []
    try:
        from jobbot import tracker
        tracker.build()
    except Exception as e:
        return [f"tracker rebuild failed: {type(e).__name__}: {e}"]
    return []


#: Telegram's per-message cap. The phone summary must fit in one message.
TELEGRAM_LIMIT = 4096


def _clip_line(text: str, n: int = 160) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 3] + "..."


def _big_names_lines(shown: int = 5) -> list[str]:
    """Queued jobs at curated big employers on their own sites (jobbot/big_names.json).

    No worker applies there, so the candidate does: the best few, with links.
    """
    from jobbot import portals

    rows = []
    try:
        for line in C.QUEUE.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if portals.is_manual(r.get("apply_url", "")):
                rows.append(r)
    except OSError:
        return []
    if not rows:
        return []
    rows.sort(key=lambda r: -float(r.get("score") or 0))
    companies = len({(r.get("company") or "").strip().lower() for r in rows})
    out = ["", f"Big names to apply to yourself: {len(rows)} in the queue at {companies} companies"]
    for r in rows[:shown]:
        name = _clip_line(f"{r.get('company', '?')} — {r.get('title', '?')}", 80)
        score = r.get("score")
        out.append(f"- {name}" + (f" ({score:g})" if isinstance(score, (int, float)) else ""))
        out.append(f"  {r.get('apply_url', '')}")
    if len(rows) > shown:
        out.append(f"- +{len(rows) - shown} more in the tracker")
    return out


def telegram_summary(ctx: C.RunContext, alerts: list[str]) -> str:
    """The run as ONE Telegram message.

    The full brief.md can run to ~90 KB, which Telegram splits into ~22
    messages. This keeps what is acted on from a phone: tonight's
    applications as one group, problems, and what needs the candidate.
    brief.md keeps the rest.
    """
    when = ctx.run_id
    try:
        when = datetime.strptime(ctx.run_id, "%Y%m%d-%H%M%S").strftime("%a %b %-d, %H:%M")
    except ValueError:
        pass
    lines = [f"Run {when} ({ctx.mode})"]

    ver = verifications(ctx.run_id)
    claims = C.read_claims(ctx.run_id)
    applied = [c for c in claims if c.outcome == "submitted"
               and (v := ver.get(c.job_id)) and v.verdict == "verified"]
    table = counts(ctx.run_id)
    tot = defaultdict(int)
    for r in table.values():
        for k, n in r.items():
            tot[k] += n
    by_portal = ", ".join(f"{p} {table[p].get('verified', 0)}" for p in sorted(table)
                          if table[p].get("verified"))
    head = f"Applied: {len(applied)} verified" + (f" ({by_portal})" if by_portal else "")
    extra = [f"{tot[k]} {label}" for k, label in (("parked", "parked"), ("ineligible", "ineligible"))
             if tot[k]]
    lines += ["", " · ".join([head] + extra)]
    shown = 15
    lines += [f"- {_clip_line(f'{c.company} — {c.title}', 90)}" for c in applied[:shown]]
    if len(applied) > shown:
        lines.append(f"- +{len(applied) - shown} more (tracker)")
    if tot["unverified"]:
        lines.append(f"⚠ {tot['unverified']} claimed submission(s) had no evidence: needs-review/UNCERTAIN-*.md")
    if tot["uncertain"] and ctx.mode != "prepare":
        lines.append(f"⚠ {tot['uncertain']} clicked but unconfirmed; check the portal before re-applying")

    lines += _big_names_lines()

    bad = [r for r in ctx.results if r.status not in ("ok", "skipped")]
    if bad or alerts:
        lines += ["", "Problems:"]
        lines += [f"- {r.phase} {r.status}" + (f": {_clip_line(r.notes[0], 140)}" if r.notes else "")
                  for r in bad]
        lines += [f"- {_clip_line(a)}" for a in alerts[:3]]
        if len(alerts) > 3:
            lines.append(f"- +{len(alerts) - 3} more alerts in brief.md")

    needs: list[str] = []
    handoffs = [c for c in claims if (c.reason or "").startswith(C.HANDOFF_PREFIX)]
    if handoffs:
        needs.append(f"- Submit {len(handoffs)} filled form(s) yourself: "
                     + ", ".join(c.company for c in handoffs[:8]))
    acct = _accounts_section(ctx)
    if acct:
        needs.append(f"- {len(acct) - 2} account(s) created in your name (brief.md)")
    if needs:
        lines += ["", "Needs you:"] + needs

    lines += ["", f"Full brief: out/runs/{ctx.run_id}/brief.md"]
    text = "\n".join(lines)
    if len(text) > TELEGRAM_LIMIT:
        text = text[: TELEGRAM_LIMIT - 40].rsplit("\n", 1)[0] + "\n… (cut; see brief.md)"
    return text


async def run(ctx: C.RunContext) -> C.PhaseResult:
    started = datetime.now().isoformat(timespec="seconds")
    tracker_notes = _refresh_trackers()
    text = render(ctx, ALERTS)
    path = C.run_dir(ctx.run_id) / "brief.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    print(text)
    notes: list[str] = list(tracker_notes)
    # One short summary per run on the optional Telegram channel, so a night
    # with nothing submitted still says so. In prepare mode the dry-run
    # captures ride along. brief.md on disk is the record either way.
    try:
        from jobbot import telegram
        if not SEND_TELEGRAM:
            notes.append("fast lane: no Telegram summary (the watcher sends its own one line)")
        elif not telegram.configured():
            notes.append("Telegram not configured (optional); brief written to disk only")
        else:
            try:
                run_start = datetime.strptime(ctx.run_id, "%Y%m%d-%H%M%S").timestamp()
            except ValueError:
                run_start = None
            rows: list[dict] = []
            for sl in sorted(C.slices_dir(ctx.run_id).glob("*.jsonl")):
                for line in sl.read_text(encoding="utf-8").splitlines():
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            short = telegram_summary(ctx, ALERTS)
            if not telegram.send_run_brief(short, ctx.mode, since_ts=run_start, rows=rows):
                notes.append("Telegram did not accept the whole brief")
    except Exception as e:
        notes.append(f"Telegram brief failed: {e}")
    return C.PhaseResult(phase="brief", status="ok", artifacts={"brief": str(path)}, notes=notes,
                         started_at=started, ended_at=datetime.now().isoformat(timespec="seconds"))
