"""Second look at the jobs the ranker threw away.

Dropped jobs are stored, and a Haiku reviewer looks at them again just in
case. A re-score of 60 dropped jobs once found the ranker dropping good roles
for reasons that were not in the posting: a listing date read as a start
date, a past cycle guessed from it, "cannot verify" scored as a 0. The
ranker's prompt is fixed (jobbot/ranker.py), and this is the safety net for
whatever it still gets wrong.

After ranking, every row scored below the threshold is reviewed by
claude-haiku-5-5 (ranker._MODEL) through the Batch API, except:

  * rows the policy layer dropped -- sponsorship refusal, citizenship,
    clearance, role domain. Those never reach the ranker, so never reach here.
  * rows dropped on a requirement the ranker quoted and that really is in the
    posting -- checked in code: the quoted words must appear in the title or
    description -- when either the ranker called it ineligible (score below
    REVIEW_FLOOR) or the quote is a hard requirement (3+ years, citizenship,
    clearance, no sponsorship, a graduate degree). A quote naming one of the
    candidate's own years (the years in search.yml application_profiles) is
    a graduation window or term, which the ranker misreads, so it is always
    reviewed.

The reviewer sees the full description, the ranker's score and reason, and
the same candidate rules the ranker uses (ranker.candidate_rules()), and is
asked one thing: was this drop WRONG? It answers {verdict, corrected_score,
reason}. A "rescue" with corrected_score >= the threshold goes back into the
queue with `rescued_by_review`, `original_score` and `review_reason`, at most
MAX_RESCUES a night so a bad review pass cannot flood the queue.

Fail soft: any failure returns the rows as they were. The reviewer can only
ADD rows to a night's queue; it never removes one and never touches the
overwrite guard in run_personal.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import personal_config, ranker

_REPO_ROOT = Path(__file__).resolve().parent.parent
#: Every row dropped on score, with its description, so it can be re-read and
#: re-scored fairly later. Merged by job_id across nights, 30 days. Gitignored.
DROPPED_PATH = _REPO_ROOT / "data" / "dropped_jobs.jsonl"
DROPPED_KEEP_DAYS = 30
#: The last review pass, for the run brief.
SUMMARY_PATH = _REPO_ROOT / "data" / "drop_review_last.json"

#: 30 until 2026-10-07. That night the reviewer found 129 wrong drops and the
#: cap turned 98 of them away, while 771 of 847 unsent queue rows were already
#: blocked by earlier attempts: the cap, not the budgets, was what limited
#: submissions.
MAX_RESCUES = 150
#: Most reviews one night (a night drops ~2,000 of ~2,650 ranked rows);
#: `_priority` picks which. About $0.003 each at batch prices.
MAX_REVIEWS = 800
#: Below this, a drop that quotes a requirement the posting really states is
#: left alone -- the ranker read the posting and it said no.
REVIEW_FLOOR = 10
#: The reviewer reads more of the posting than the ranker does.
_REVIEW_DESCRIPTION_CHARS = 6000
#: The JSON verdict is ~150 tokens; the rest is room for Haiku 5.5's adaptive
#: thinking, which shares max_tokens (see ranker._MAX_TOKENS).
_MAX_TOKENS = 2500
#: The reviewer is a safety net, not worth the ranker's 30-minute wait: on a
#: night the Batch API stalls (2026-09-22, and 0/151 for 15 minutes on
#: 2026-09-27) it cancels after 10 and reviews the rest with direct calls.
REVIEW_MAX_POLL_SEC = 10 * 60

_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["rescue", "agree"]},
        "corrected_score": {"type": "integer"},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "corrected_score", "reason"],
    "additionalProperties": False,
}

def _full_time_window_example() -> str:
    """'(for a full-time role, "graduated by December 2026" excludes May 2027)'
    from the profile's full-time graduation; empty when it cannot be parsed."""
    try:
        from . import profile

        grad = profile.application_profile("full_time").get("expected_graduation") or ""
    except Exception:
        return ""
    my = ranker._month_year(grad)
    if not my:
        return ""
    y = my[2]
    return (f" (for a full-time role, \"graduate by December {y - 1}\" or \"December {y - 1} "
            f"graduates\" excludes {grad})")


def review_preamble(threshold: float | None = None) -> str:
    """The reviewer's system prompt, before the candidate profile. Built from
    the profile at call time (ranker.candidate_rules())."""
    threshold = personal_config.SCORE_THRESHOLD if threshold is None else threshold
    t = int(threshold)
    return (
        "You audit a job-fit scorer's rejections for one candidate. Each request is "
        f"one job posting the scorer rejected (score under {t}), with the scorer's "
        "score and reason. Your only job is to catch WRONG rejections, so the "
        "candidate does not miss a role they should apply to. Do not re-litigate "
        "close calls: if the rejection is defensible from the posting's own words, "
        "agree.\n\n"
        "Rejections that are WRONG and should be rescued:\n"
        "  - Date logic: treating when a job was listed as its start date or term, "
        "comparing a listing date with a graduation date, or guessing a past cycle "
        "(\"likely last summer's\", \"already started\") that the posting never states.\n"
        "  - Missing-information penalties: a low score because the description "
        "was missing or thin, or because something \"cannot be verified\". Missing "
        "information is not a disqualifier; with no description a clearly relevant "
        "new-grad / entry-level / intern title in the candidate's targets deserves 55-65.\n"
        "  - Misread level: calling an entry-level, new-grad or unlabeled startup "
        "role senior when the posting asks for 2 years or fewer, or states nothing.\n"
        "  - A misstated candidate profile (a graduation date other than the ones "
        "below), or an eligibility requirement the posting does not actually state.\n\n"
        "Rejections that are RIGHT (agree): a stated term or date the candidate cannot "
        "take (per the rules below); a stated graduation window that excludes them"
        + _full_time_window_example() + "; a stated requirement of 3 or more years of "
        "professional experience, even for a founding or startup role; a stated "
        "citizenship or security-clearance requirement the candidate does not meet, or a "
        "no-sponsorship statement where they need sponsorship (per the work authorization "
        "below); a required graduate degree the candidate will not hold; a clearly senior "
        "title; or a domain outside the candidate's targets.\n"
        "Rescue only when you can name the scorer's specific mistake. When unsure, "
        "agree.\n\n"
        + ranker.candidate_rules() +
        "Answer with verdict \"rescue\" only when the rejection is wrong; give "
        "corrected_score as the score the posting deserves under the rules above "
        f"({t} or more if it should be in the candidate's queue). Otherwise verdict "
        "\"agree\" and corrected_score equal to the scorer's score or your own if lower. "
        "One sentence of reason that names the scorer's mistake, or why it was right.\n\n"
        "Respond with ONLY the requested JSON.\n\n"
        "--- CANDIDATE PROFILE ---\n"
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log(msg: str) -> None:
    print(f"[drop_review] {msg}", file=sys.stderr)


_QUOTED = re.compile(r"[\"'‘’“”]([^\"'‘’“”]{4,160})[\"'‘’“”]")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def confirmed_quotes(row: dict) -> list[str]:
    """The quotes in the ranker's reason that really are in the posting.

    The ranker is told to quote the requirement that makes the candidate
    ineligible. A quote found verbatim (ignoring case and punctuation) in the
    description is a real requirement, not an inference. A quote found only in
    the title is not: titles classify ("Staff Research Scientist Intern",
    "Northeastern Co-op") and the ranker over-reads them. A term in the title
    names one of the candidate's own years, and those are always reviewed
    anyway.
    """
    description = _norm(ranker._html_to_text(row.get("description") or ""))
    out = []
    for m in _QUOTED.finditer(row.get("score_reason") or ""):
        q = _norm(m.group(1))
        if len(q) >= 4 and q in description:
            out.append(m.group(1))
    return out


def quoted_requirement_confirmed(row: dict) -> bool:
    return bool(confirmed_quotes(row))


def own_years() -> re.Pattern:
    """A quote naming one of the candidate's own years (any year in search.yml
    application_profiles: graduation or start) is a graduation window or term,
    and reading those is exactly where the ranker errs (2026-09-27 proof: two
    graduation windows that included the candidate both read as excluding
    them). Those drops are always reviewed."""
    years: set[str] = set()
    try:
        from . import profile

        for spec in profile.application_profiles().values():
            for key in ("expected_graduation", "start_date"):
                years |= set(re.findall(r"\b(20\d\d)\b", str(spec.get(key) or "")))
    except Exception:
        pass
    if not years:
        return re.compile(r"(?!x)x")  # matches nothing
    alts = sorted(years) + [f"'{y[2:]}" for y in sorted(years)]
    return re.compile(r"(?<!\w)(" + "|".join(re.escape(a) for a in alts) + r")\b")
#: Requirements that are hard whatever the score: citizenship, clearance, no
#: sponsorship, a required graduate degree -- and 3+ years of experience,
#: judged on the LOWER bound ("0-3 years" and "1-5 years" are not hard).
_HARD = re.compile(r"citizen|clearance|permanent resident|sponsor|master'?s|ph\.?\s?d"
                   r"|graduate (degree|student|program)", re.I)
_YEARS = re.compile(r"(\d+)\s*(?:\+|(?:[-\u2013]|to)\s*\d+|or more)?\s*(?:years?|yrs)\b", re.I)


def _is_hard(quote: str) -> bool:
    if _HARD.search(quote):
        return True
    return any(int(m.group(1)) >= 3 for m in _YEARS.finditer(quote))


def is_confirmed_hard_drop(row: dict) -> bool:
    """A drop resting on a confirmed quote that is not about the candidate's
    own dates, and either scored ineligible (< REVIEW_FLOOR) or a hard
    requirement."""
    years = own_years()
    quotes = [q for q in confirmed_quotes(row) if not years.search(q)]
    if not quotes:
        return False
    return (row.get("score") or 0) < REVIEW_FLOOR or any(_is_hard(q) for q in quotes)


#: A reason that declares the candidate ineligible (the model may write "him",
#: "her", "them" or "the candidate"). Proof run: "co-op with explicit January
#: start dates makes the candidate ineligible" came back scored 75.
_WHO = r"(him|her|them|the candidate)"
_SAYS_INELIGIBLE = re.compile(
    r"(^\s*ineligible\b|\b(is|are|makes? " + _WHO + r"|renders? " + _WHO + r"|"
    r"leaves? " + _WHO + r")\s+ineligible\b)", re.I)
_NEGATED = re.compile(r"(\b(not|never|no longer)|n't)\s+(\w+\s+){0,2}ineligible\b"
                      r"|\b(nothing|none|no)\b[^.;]{0,40}\bineligible\b", re.I)


def is_contradictory_keep(row: dict, threshold: float | None = None) -> bool:
    """Kept on score, but the ranker's own reason says the candidate is ineligible."""
    threshold = personal_config.SCORE_THRESHOLD if threshold is None else threshold
    if "score" not in row or row.get("score") is None or row["score"] < threshold:
        return False
    reason = row.get("score_reason") or ""
    return bool(_SAYS_INELIGIBLE.search(reason)) and not _NEGATED.search(reason)


def needs_review(row: dict, threshold: float | None = None) -> bool:
    """A scored row below the threshold, not a quoted-and-confirmed hard drop."""
    threshold = personal_config.SCORE_THRESHOLD if threshold is None else threshold
    if "score" not in row or row.get("score") is None:
        return False  # ranking was unavailable; nothing was dropped on score
    if row["score"] >= threshold:
        return False
    if (row.get("score_reason") or "") == "scoring unavailable for this job":
        return True
    return not is_confirmed_hard_drop(row)


#: Reasons that carry the 2026-09-27 failure patterns: a listing date used as
#: a start date, a guessed cycle, missing information scored as a no.
_SUSPECT = re.compile(r"\b(dated|posted|listed|already (past|started)|likely|probably|assum\w*"
                      r"|cannot (be )?verif\w*|unverif\w*|unknown|unclear|not (specified|stated|available)"
                      r"|no description|scoring unavailable)\b", re.I)


def _priority(row: dict) -> tuple:
    """Review order when there are more drops than MAX_REVIEWS: reasons with
    a known failure pattern first, then low-confidence scores, then the
    closest calls (highest score)."""
    suspect = bool(_SUSPECT.search(row.get("score_reason") or ""))
    low = (row.get("score_confidence") or "") in ("low", "")
    return (not suspect, not low, -(row.get("score") or 0))


def _review_request(row: dict, system: list, contradictory: bool = False) -> dict:
    ranker_view = (
        f"--- SCORER'S VERDICT ---\n"
        f"Score: {row.get('score')}\n"
        f"Confidence: {row.get('score_confidence') or 'not given'}\n"
        f"Reason: {row.get('score_reason', '')}\n"
    )
    if contradictory:
        ranker_view += (
            "\nThe scorer KEPT this job, but its own reason says the candidate is ineligible, "
            "so the score and reason contradict each other and it is treated as a rejection. "
            "\"rescue\" = the candidate is eligible and it belongs in their queue; \"agree\" "
            "= the reason is right and it should be dropped.\n")
    return dict(
        model=ranker._MODEL,
        max_tokens=_MAX_TOKENS,
        system=system,
        messages=[{
            "role": "user",
            "content": "Review this rejection:\n\n"
                       + ranker._job_summary(row, max_chars=_REVIEW_DESCRIPTION_CHARS)
                       + "\n\n" + ranker_view,
        }],
        output_config={"format": {"type": "json_schema", "schema": _REVIEW_SCHEMA},
                       "effort": ranker._EFFORT},
    )


def _parse_review(text: str) -> dict:
    data = json.loads(text)
    verdict = str(data["verdict"]).lower()
    if verdict not in ("rescue", "agree"):
        raise ValueError(f"verdict {verdict!r}")
    score = max(0, min(100, int(data["corrected_score"])))
    return {"verdict": verdict, "corrected_score": score, "reason": str(data.get("reason", ""))[:500]}


def review_dropped(scored: list[dict], threshold: float | None = None,
                   max_rescues: int = MAX_RESCUES) -> list[dict]:
    """Review the rows the ranker dropped; return all rows, rescues re-scored.

    Every reviewed row gains `review_verdict`, `review_score`, `review_reason`.
    A rescue at or above the threshold (the best `max_rescues` of them) also
    gains `rescued_by_review: True` and `original_score`, and its `score`
    becomes the corrected score so the queue orders it fairly. Rows come back
    sorted by score, descending. Never raises; on any failure returns the
    input rows unchanged.
    """
    threshold = personal_config.SCORE_THRESHOLD if threshold is None else threshold
    try:
        rows = [dict(r) for r in scored]
        todo = [i for i, r in enumerate(rows) if needs_review(r, threshold)]
        skipped = sum(1 for r in rows if "score" in r and r["score"] < threshold) - len(todo)
        todo.sort(key=lambda i: _priority(rows[i]))
        # Kept rows whose reason says "ineligible" go first: an agree drops them.
        contra = [i for i, r in enumerate(rows) if is_contradictory_keep(r, threshold)]
        todo = (contra + todo)[:MAX_REVIEWS]
        contra_set = set(contra)
        summary = {"at": _now(), "reviewed": 0, "rescued": 0, "rescue_capped": 0,
                   "rescue_under_threshold": 0, "agreed": 0, "skipped_confirmed": skipped,
                   "failed": 0, "demoted": 0, "rescues": [], "demotions": []}
        if not todo:
            _log(f"nothing to review ({skipped} confirmed hard drop(s) skipped)")
            _write_summary(summary)
            return rows
        if not personal_config.PERSONAL_RANKING_ENABLED or not os.environ.get("ANTHROPIC_API_KEY"):
            _log("ranking disabled or ANTHROPIC_API_KEY unset; review skipped")
            return rows
        profile = ranker.load_resume()
        if not profile.strip():
            _log("candidate profile unavailable; review skipped")
            return rows
        system = [{"type": "text", "text": review_preamble(threshold) + profile,
                   "cache_control": dict(ranker.CACHE_CONTROL)}]
        results = ranker.run_batch([_review_request(rows[i], system, i in contra_set) for i in todo],
                                   _parse_review, tag="drop_review", max_poll_sec=REVIEW_MAX_POLL_SEC)

        candidates: list[int] = []
        for k, i in enumerate(todo):
            hit = results.get(k)
            if hit is None:
                summary["failed"] += 1
                continue
            r = rows[i]
            r["review_verdict"] = hit["verdict"]
            r["review_score"] = hit["corrected_score"]
            r["review_reason"] = hit["reason"]
            summary["reviewed"] += 1
            if i in contra_set:
                # Already in the queue; a rescue leaves it there, anything else drops it.
                if hit["verdict"] == "rescue" and hit["corrected_score"] >= threshold:
                    summary["agreed"] += 1  # agreed with keeping it
                    continue
                r["original_score"] = r["score"]
                r["score"] = min(hit["corrected_score"], int(threshold) - 1)
                r["demoted_by_review"] = True
                summary["demoted"] += 1
                summary["demotions"].append({
                    "job_id": r.get("job_id", ""), "company": r.get("company", ""),
                    "title": r.get("title", ""), "original_score": r["original_score"],
                    "score": r["score"], "reason": r["review_reason"]})
                continue
            if hit["verdict"] == "rescue" and hit["corrected_score"] >= threshold:
                candidates.append(i)
            elif hit["verdict"] == "rescue":
                summary["rescue_under_threshold"] += 1
            else:
                summary["agreed"] += 1
        candidates.sort(key=lambda i: rows[i]["review_score"], reverse=True)
        for n, i in enumerate(candidates):
            r = rows[i]
            if n >= max_rescues:
                r["rescue_capped"] = True
                summary["rescue_capped"] += 1
                continue
            r["original_score"] = r["score"]
            r["score"] = r["review_score"]
            r["rescued_by_review"] = True
            summary["rescued"] += 1
            summary["rescues"].append({
                "job_id": r.get("job_id", ""), "company": r.get("company", ""),
                "title": r.get("title", ""), "apply_url": r.get("apply_url", ""),
                "original_score": r["original_score"], "score": r["score"],
                "reason": r["review_reason"],
            })
        _log(f"reviewed {summary['reviewed']} row(s): rescued {summary['rescued']} "
             f"(over cap {summary['rescue_capped']}), demoted {summary['demoted']} "
             f"self-contradicting keep(s), agreed {summary['agreed']}, "
             f"failed {summary['failed']}, skipped {skipped} confirmed hard drop(s)")
        _write_summary(summary)
        rows.sort(key=lambda r: r.get("score", 0), reverse=True)
        return rows
    except Exception as exc:
        _log(f"review failed ({exc}); keeping the ranker's scores")
        return list(scored)


def _write_summary(summary: dict, path: Path | None = None) -> None:
    if path is None and ranker._under_test_runner():
        return  # tests never write the real data/ files
    try:
        path = Path(path or SUMMARY_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    except Exception as exc:
        _log(f"could not write the review summary ({exc})")


def last_summary(path: Path | None = None) -> dict | None:
    """The last review pass, or None (tests read the real file only by path)."""
    if path is None and ranker._under_test_runner():
        return None
    try:
        data = json.loads(Path(path or SUMMARY_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def store_dropped(rows: list[dict], threshold: float | None = None,
                  path: Path | None = None) -> int:
    """Merge this run's dropped rows, WITH descriptions, into data/dropped_jobs.jsonl.

    Keyed by job_id; a row kept or rescued this run leaves the file; entries
    older than DROPPED_KEEP_DAYS are pruned. Never raises. Returns rows stored.
    """
    if path is None and ranker._under_test_runner():
        return 0
    threshold = personal_config.SCORE_THRESHOLD if threshold is None else threshold
    path = Path(path or DROPPED_PATH)
    try:
        existing: dict[str, dict] = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and r.get("job_id"):
                    existing[str(r["job_id"])] = r
        except OSError:
            pass
        now = _now()
        fields = ("job_id", "company", "title", "apply_url", "portal", "location", "country", "job_type",
                  "role_domain", "source", "unlabeled_level", "score", "score_reason",
                  "score_confidence", "description_source", "review_verdict", "review_score",
                  "review_reason", "rescue_capped", "description")
        for r in rows:
            jid = str(r.get("job_id") or "")
            if not jid or "score" not in r:
                continue
            if r["score"] >= threshold:
                existing.pop(jid, None)
                continue
            entry = {k: r.get(k) for k in fields if r.get(k) is not None}
            entry["dropped_at"] = now
            existing[jid] = entry
        cutoff = datetime.now(timezone.utc).timestamp() - DROPPED_KEEP_DAYS * 86400
        keep = []
        for v in existing.values():
            try:
                if datetime.fromisoformat(str(v.get("dropped_at"))).timestamp() < cutoff:
                    continue
            except ValueError:
                continue
            keep.append(v)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(json.dumps(v) + "\n" for v in keep), encoding="utf-8")
        tmp.replace(path)
        return len(keep)
    except Exception as exc:
        _log(f"could not store dropped rows ({exc})")
        return 0
