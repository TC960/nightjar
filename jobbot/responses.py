"""Employer responses to submitted applications: rejections, interviews, OAs.

## Why this exists

Two needs: stop targeting companies that have already rejected the
candidate, and track what is ongoing, what has heard back, and what was
rejected -- per role, not just per company. `sent.jsonl` only says what was
submitted, so without this every row in `applications.xlsx` stays at
"Applied".

## Storage

`out/applications/responses.jsonl` (gitignored with the rest of `out/`) is an
append-only log, one employer email per line:

    {"message_id": "...", "thread_id": "...", "date": "2026-10-03",
     "from": "...", "subject": "...", "company": "Acme", "role": "...",
     "status": "rejected", "evidence": "<short verbatim quote>",
     "job_id": "<matched sent.jsonl job_id or ''>",
     "recorded_at": "...", "source": "orchestrator responses 20261008-033000"}

A Gmail message id is recorded once; a second sighting is ignored. Nothing
here rewrites or deletes a line.

## Who writes it

The orchestrator's `responses` phase (a Gmail read-only session proposes,
`record` decides), or a Claude session seeding it by hand. Either way the
email is the evidence: `record` refuses an item without a message id, a
known status, and a company.

## What reads it

- `apply.build_slices` drops every queued row at a company that has rejected
  the candidate, and every repost of a posting they were rejected from
  (`filter_rejected`), so the night's budget goes elsewhere.
- `jobbot.tracker` shows each role's latest status.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Iterable, NamedTuple

from jobbot import h1b, portals

_ROOT = Path(__file__).resolve().parent.parent
PATH = _ROOT / "out" / "applications" / "responses.jsonl"
SENT = _ROOT / "out" / "applications" / "sent.jsonl"

#: Ordered from least to most advanced, for "latest status" ties on one date.
#: `screening`: an automated questionnaire every applicant gets. Not an
#: assessment, and not hearing back -- the role is still waiting for a real
#: reply.
STATUSES = ("screening", "other_response", "rejected", "assessment", "interview", "offer")

#: Statuses that mean the employer engaged (shown as "heard back").
POSITIVE = ("assessment", "interview", "offer", "other_response")


# ---------------------------------------------------------------------------
# Normalisation and matching
# ---------------------------------------------------------------------------


def norm_company(company: str) -> str:
    return h1b._norm((company or "").strip())


def _norm_title(title: str) -> str:
    # "Software Engineering Intern" in an employer's email is the posting's
    # "Software Engineer Intern".
    t = re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()
    return re.sub(r"\bengineering\b", "engineer", t)


#: Tails a board slug or a display name adds or drops for one company:
#: Ashby's `vortexlabs` is the "Vortex" that sends the email, "Nimbus AI" is
#: "Nimbus". Stripped from the joined name only while 4+ characters remain.
_NAME_TAILS = ("labs", "lab", "hq", "ai", "inc")

#: Sender domains that belong to an ATS or assessment vendor, not the employer.
_VENDOR_DOMAINS = {
    "ashbyhq", "greenhouse", "greenhousemail", "lever", "hire", "gem", "myworkday",
    "workday", "smartrecruiters", "icims", "jobvite", "taleo", "successfactors",
    "workable", "breezy", "rippling", "bamboohr", "hackerrank", "hackerrankforwork",
    "codesignal", "coderpad", "hirevue", "linkedin", "indeed", "gmail", "googlemail",
    "google", "outlook", "hotmail", "yahoo", "icloud", "notifications",
}


def company_key(name: str) -> str:
    """One spelling per company for joins: lowercase, legal suffix dropped,
    spaces and punctuation removed, a generic tail (labs/hq/ai/inc) cut.

    "Lightning Compute" and `lightningcompute` -> "lightningcompute"; "Vortex"
    and "Vortexlabs" -> "vortex". Never a prefix: "Applied Materials" and
    "Applied Intuition" stay apart.
    """
    s = re.sub(r"[^a-z0-9]", "", norm_company(name))
    for tail in _NAME_TAILS:
        if s.endswith(tail) and len(s) - len(tail) >= 4:
            return s[: -len(tail)]
    return s


def _keys_match(a: str, b: str) -> bool:
    """Equal keys, or one is the other plus a plural "s" ("Euler" vs the
    `eulers` board) when the shorter has 5+ characters."""
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 5 and long_ == short + "s"


def _any_match(xs: Iterable[str], ys: Iterable[str]) -> bool:
    ys = list(ys)
    return any(_keys_match(x, y) for x in xs for y in ys)


class Keys(NamedTuple):
    """What one company goes by: `names` (display names, an employer's own
    mail domain) and `boards` (board slugs, Workday tenants)."""
    names: frozenset
    boards: frozenset


def keys_match(a: Keys, b: Keys) -> bool:
    """A name matches a name or a board; two boards alone never match. The
    `initech` Workday tenant is the "Initech" that sent a rejection, but two
    subsidiaries hiring on one parent's tenant are not one company."""
    return _any_match(a.names, b.names | b.boards) or _any_match(a.boards, b.names)


def company_matches(a: str, b: str) -> bool:
    """Same company, allowing a legal suffix either way.

    The do-not-apply rule ("Acme" matches "Acme USA", "Ac" does not match
    "Acme"), applied in both directions because an email signs as "Acme
    Recruiting" as often as a posting says "Acme, Inc.". Also equal
    `company_key`s, so "Lightning Compute" is "Lightningcompute".
    """
    x, y = norm_company(a), norm_company(b)
    if not x or not y:
        return False
    return (x == y or x.startswith(y + " ") or y.startswith(x + " ")
            or _keys_match(company_key(a), company_key(b)))


def row_keys(row: dict) -> Keys:
    """Keys of a ledger or queue row: its name, and its board slug or Workday
    tenant (the `initech` tenant of a row the source named by a brand,
    "Initrode")."""
    return Keys(frozenset({company_key(row.get("company", ""))} - {""}),
                frozenset({company_key(portals.board_slug(str(row.get("apply_url") or "")))} - {""}))


def _sender_keys(sender: str) -> Keys:
    """The employer behind a sender address. A Workday tenant mails from
    `<tenant>@myworkday.com` (a board); anyone else from their own domain (a
    name), unless it is an ATS or assessment vendor's."""
    none = Keys(frozenset(), frozenset())
    m = re.search(r"([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+)", sender or "")
    if not m:
        return none
    local, domain = m.group(1).lower(), m.group(2).lower().strip(".")
    if domain == "myworkday.com" or domain.endswith(".myworkday.com"):
        return Keys(frozenset(), frozenset({company_key(local)} - {""}))
    labels = domain.split(".")
    if len(labels) >= 3 and labels[-2] in ("co", "com", "ac", "org", "net"):
        labels = labels[:-1]
    if len(labels) < 2:
        return none
    label = re.sub(r"[^a-z0-9]", "", labels[-2])
    if label in _VENDOR_DOMAINS:
        return none
    return Keys(frozenset({company_key(label)} - {""}), frozenset())


def response_keys(item: dict) -> Keys:
    """Keys of an employer email: the name it signs with, and its sender."""
    sender = _sender_keys(item.get("from", ""))
    return Keys(sender.names | ({company_key(item.get("company", ""))} - {""}), sender.boards)


def same_company(item: dict, row: dict) -> bool:
    """Is this email from the company of this ledger/queue row?"""
    return (company_matches(row.get("company", ""), item.get("company", ""))
            or keys_match(response_keys(item), row_keys(row)))


def _load_jsonl(path: Path) -> list[dict]:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def sent_rows(path: Path | None = None) -> list[dict]:
    return _load_jsonl(Path(path) if path else SENT)


def match_job(item: dict, sent: list[dict]) -> str:
    """The sent.jsonl job_id this email is about, or '' when it is ambiguous.

    Company must match. Then: the only application at that company; or the
    one whose title equals, or contains, the role the email names. Never a
    guess between two roles.
    """
    at_company = [r for r in sent if same_company(item, r)]
    # A reply can only be about a role applied to before it arrived: an
    # assessment invite sent on the 2nd is not about a role submitted on the 7th.
    day = str(item.get("date") or "")[:10]
    if day:
        at_company = [r for r in at_company
                      if not str(r.get("submitted_at") or "")[:10]
                      or str(r.get("submitted_at"))[:10] <= day]
    if not at_company:
        return ""
    if len(at_company) == 1:
        return str(at_company[0].get("job_id") or "")
    role = _norm_title(item.get("role", ""))
    if not role:
        return ""
    exact = [r for r in at_company if _norm_title(r.get("title", "")) == role]
    if len(exact) == 1:
        return str(exact[0].get("job_id") or "")
    loose = [r for r in at_company
             if role in _norm_title(r.get("title", "")) or _norm_title(r.get("title", "")) in role]
    if len(loose) == 1:
        return str(loose[0].get("job_id") or "")
    return ""


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _path(path: Path | None) -> Path:
    return Path(path) if path is not None else PATH


def load(path: Path | None = None) -> list[dict]:
    """Every recorded response with a known status, oldest first as written.

    A correction row ({"correction_of": <message id>, "status": ...}) changes
    the status of the response it names; the original line stays as written.
    Each response also gets `process_job_id`: its own job_id, or, for a
    follow-up that names no role (a reschedule, a HackerRank invite, a
    reminder), the one role that company has already replied about. One
    hiring process then counts once, however many emails it sends.
    """
    raw = _load_jsonl(_path(path))
    fixes = {str(r["correction_of"]): r for r in raw
             if r.get("correction_of") and r.get("status") in STATUSES}
    rows = []
    for r in raw:
        if r.get("correction_of") or not r.get("message_id") or r.get("status") not in STATUSES:
            continue
        fix = fixes.get(str(r["message_id"]))
        if fix:
            r = dict(r, status=fix["status"], corrected=str(fix.get("reason") or "corrected"))
        rows.append(r)
    # Re-match what could not be matched when recorded: the ledger may have
    # gained rows since, and the date rule above came later than some records.
    sent = sent_rows()
    for r in rows:
        if not r.get("job_id"):
            r["job_id"] = match_job(r, sent)
    roles_at: dict[str, set[str]] = {}
    for r in rows:
        if r.get("job_id"):
            roles_at.setdefault(norm_company(r["company"]), set()).add(r["job_id"])
    for r in rows:
        known = roles_at.get(norm_company(r["company"]), set())
        r["process_job_id"] = r.get("job_id") or (next(iter(known)) if len(known) == 1 else "")
    return rows


def correct(message_id: str, status: str, reason: str, *, path: Path | None = None) -> bool:
    """Record that a response was misclassified (a human's call). Append-only."""
    if status not in STATUSES or not str(message_id or "").strip():
        return False
    p = _path(path)
    if not any(r.get("message_id") == message_id for r in _load_jsonl(p)):
        return False
    _append(p, [{"correction_of": message_id, "status": status, "reason": reason,
                 "recorded_at": datetime.now().isoformat(timespec="seconds")}])
    return True


def _append(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")
    with open(path, "ab+") as fh:
        end = fh.seek(0, os.SEEK_END)
        if end > 0:
            fh.seek(end - 1)
            if fh.read(1) != b"\n":
                data = b"\n" + data
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def validate(item: dict) -> str:
    """Why an item cannot be recorded, or '' when it can."""
    if not isinstance(item, dict):
        return "not an object"
    if not str(item.get("message_id") or "").strip():
        return "no Gmail message id"
    if item.get("status") not in STATUSES:
        return f"unknown status {item.get('status')!r}"
    if not norm_company(str(item.get("company") or "")):
        return "no company"
    return ""


def record(items: Iterable[dict], source: str, *, path: Path | None = None,
           sent_path: Path | None = None) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Append new responses. Returns (recorded, refused-with-reason).

    A message id already in the log is skipped silently (neither list).
    """
    p = _path(path)
    seen = {r.get("message_id") for r in _load_jsonl(p)}
    sent = sent_rows(sent_path)
    now = datetime.now().isoformat(timespec="seconds")
    new: list[dict] = []
    refused: list[tuple[dict, str]] = []
    for item in items or ():
        why = validate(item)
        if why:
            refused.append((item, why))
            continue
        mid = str(item["message_id"]).strip()
        if mid in seen:
            continue
        seen.add(mid)
        row = {
            "message_id": mid,
            "thread_id": str(item.get("thread_id") or ""),
            "date": str(item.get("date") or "")[:32],
            "from": str(item.get("from") or "")[:200],
            "subject": str(item.get("subject") or "")[:300],
            "company": str(item["company"]).strip()[:120],
            "role": str(item.get("role") or "").strip()[:200],
            "status": item["status"],
            "evidence": str(item.get("evidence") or "")[:400],
            "job_id": match_job(item, sent),
            "recorded_at": now,
            "source": source,
        }
        new.append(row)
    if new:
        _append(p, new)
    return new, refused


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


def _date_key(r: dict) -> tuple[str, int]:
    return (str(r.get("date") or r.get("recorded_at") or ""), STATUSES.index(r["status"]))


def latest_by_job(path: Path | None = None) -> dict[str, dict]:
    """job_id -> the most recent response in that role's process (offer beats
    interview on a tie)."""
    out: dict[str, dict] = {}
    for r in sorted(load(path), key=_date_key):
        if r.get("process_job_id"):
            out[r["process_job_id"]] = r
    return out


def unmatched(path: Path | None = None) -> list[dict]:
    """Company-level processes: replies that could not be tied to one role,
    one entry per company and status (the latest email of it)."""
    out: dict[tuple[str, str], dict] = {}
    for r in sorted(load(path), key=_date_key):
        if not r.get("process_job_id"):
            out[(norm_company(r["company"]), r["status"])] = r
    return list(out.values())


def processes(path: Path | None = None) -> dict[str, int]:
    """Distinct hiring processes by latest status: one per role, plus one per
    company for replies no role could be pinned to."""
    counts: dict[str, int] = {}
    for r in list(latest_by_job(path).values()) + unmatched(path):
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return counts


def rejections(path: Path | None = None, sent_path: Path | None = None
               ) -> list[tuple[str, Keys]]:
    """[(company, its keys)] for every company that has rejected the candidate.

    The name is as sent.jsonl has it where a sent row matches, else as the
    email named it. The keys are every name the company goes by here: the
    email's, its sender's, and each matching sent row's name and board slug
    or Workday tenant -- so Initech's rejection of an "Initrode" row also
    skips the next posting on the `initech` tenant, whatever it is called.
    """
    sent = sent_rows(sent_path)
    out: dict[str, tuple[str, set, set]] = {}
    for r in load(path):
        if r["status"] != "rejected":
            continue
        hits = [s for s in sent if same_company(r, s)]
        name = (hits[0].get("company") if hits else "") or r["company"]
        k = company_key(name) or norm_company(name)
        _, names, boards = out.setdefault(k, (name, set(), set()))
        for keys in [response_keys(r)] + [row_keys(s) for s in hits]:
            names |= keys.names
            boards |= keys.boards
    return sorted(((n, Keys(frozenset(a), frozenset(b))) for n, a, b in out.values()),
                  key=lambda x: x[0].lower())


def rejected_companies(path: Path | None = None, sent_path: Path | None = None) -> list[str]:
    """Companies that have rejected at least one application, as named in sent.jsonl
    where a sent row matches, else as the email named them. Sorted, de-duplicated."""
    return [name for name, _ in rejections(path, sent_path)]


def rejected_job_keys(path: Path | None = None, sent_path: Path | None = None) -> dict[str, str]:
    """{portals.job_key: company as in sent.jsonl} for each rejected application.

    The company match alone misses one requisition reposted under another
    name: a subsidiary rejected two internships, and the same two reqs came
    back queued under the parent's name from another career site of the same
    Workday tenant. The posting key matches them whatever the company is
    called."""
    sent = {str(s.get("job_id") or ""): s for s in sent_rows(sent_path)}
    out: dict[str, str] = {}
    for r in load(path):
        s = sent.get(r.get("process_job_id") or "") if r["status"] == "rejected" else None
        key = portals.job_key((s or {}).get("apply_url") or "")
        if key:
            out.setdefault(key, s.get("company") or r["company"])
    return out


def filter_rejected(rows: list[dict], companies: list | None = None,
                    job_keys: dict[str, str] | None = None
                    ) -> tuple[list[dict], list[tuple[dict, str]]]:
    """Split queue rows into (kept, [(dropped row, rejecting company)]).

    A row drops when its company rejected the candidate, or when it is a
    posting they were rejected from under another company name
    (`rejected_job_keys`).
    `companies` defaults to `rejections()`; plain names are accepted too. A
    company matches by name, or by keys (`keys_match`: a name against a name
    or a board, never board to board).
    """
    found = rejections() if companies is None else companies
    found = [(c, Keys(frozenset({company_key(c)} - {""}), frozenset())) if isinstance(c, str) else c
             for c in found]
    job_keys = rejected_job_keys() if job_keys is None else job_keys
    if not found and not job_keys:
        return list(rows), []
    kept: list[dict] = []
    dropped: list[tuple[dict, str]] = []
    for row in rows:
        mine = row_keys(row)
        hit = next((c for c, keys in found
                    if company_matches(row.get("company", ""), c) or keys_match(mine, keys)), None)
        hit = hit or job_keys.get(portals.job_key(row.get("apply_url") or ""))
        if hit:
            dropped.append((row, hit))
        else:
            kept.append(row)
    return kept, dropped


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m jobbot.responses")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list", help="every recorded response")
    sub.add_parser("rejected", help="companies excluded from apply")
    imp = sub.add_parser("import", help="record responses from a JSONL file")
    imp.add_argument("file")
    imp.add_argument("--source", default="manual import")
    cor = sub.add_parser("correct", help="reclassify one response by Gmail message id")
    cor.add_argument("message_id")
    cor.add_argument("status", choices=STATUSES)
    cor.add_argument("reason")
    args = ap.parse_args(argv)

    if args.cmd == "correct":
        ok = correct(args.message_id, args.status, args.reason)
        print("corrected" if ok else "no such response, or unknown status")
        return 0 if ok else 1

    if args.cmd == "import":
        items = _load_jsonl(Path(args.file))
        new, refused = record(items, args.source)
        print(f"recorded {len(new)} new response(s); {len(refused)} refused")
        for item, why in refused:
            print(f"  refused: {item.get('company')!r} {item.get('subject')!r}: {why}")
        return 0
    if args.cmd == "rejected":
        for c in rejected_companies():
            print(c)
        return 0
    for r in sorted(load(), key=_date_key):
        print(f"{r['date'][:10]:10}  {r['status']:14} {r['company'][:28]:28} "
              f"{(r['role'] or '(role not named)')[:48]:48} {r['process_job_id'] or '-'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
