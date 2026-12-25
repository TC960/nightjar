"""The watcher: apply to a select few fresh postings on the spot.

Catch hiring posts early: the moment a strong posting lands, apply to it.
Speed matters: the first ~100 applicants are the ones read.

Every POLL_MINUTES it re-reads the community feeds (Simplify new-grad,
SpeedyApply), which pick up new postings within hours, and one slice of the
company boards themselves (Greenhouse / Ashby, see "Board rotation" below),
which shows a posting within 15-60 minutes of going live. It looks only at
rows it has never seen. A new row goes through the nightly pipeline's own filters
(classifier, the profile's countries / job types / role domains, apply
profiles, applyable portal, not already applied or blocked, the posting's own
sponsorship/citizenship text), is
scored right away (ranker.score_now), and only a strong, fresh one is applied
to: score >= MIN_SCORE and posted within MAX_AGE_HOURS, at most PER_HOUR /
PER_DAY. Applying is a normal orchestrator run in fast mode over a one-file
queue (`orchestrator run --fast --queue out/fastlane/queue.jsonl`): same
workers, same playbooks, same verifier, same run lock, so it never overlaps
the nightly run and nothing counts as submitted until the verifier says so.

Hand-off portals (Lever's hCaptcha, Google's attestation) are left to the
nightly run: on the spot means submitted, not a filled tab.

The nightly run stays the catch-up for everything the watcher passes over.
Run `python -m jobbot.fastlane ensure` from the nightly schedule so the
watcher restarts if it died.

Board rotation (2026-11-14)
---------------------------
The board list is exactly the nightly crawl's (`ats_client.board_tasks`, with
Greenhouse discovery on as in deploy/nightly.sh), minus boards board_health
has marked dead and boards that 404'd to the watcher earlier today. Each poll
fetches one slice through `ats_client.fetch_boards`: one request per board
(plus Greenhouse's name lookup, made once per board and cached), the same
per-host in-flight limits, start spacing and backoff as the nightly crawl,
and at most BOARD_WORKERS requests in flight per host from the watcher.

Cadence, with the defaults (POLL_MINUTES=5, FASTLANE_BOARD_SLICES=12,
FASTLANE_PRIORITY_EVERY=6):
  * every board: in 1 of 12 slices -> checked every 12 polls = every 60 min;
  * priority boards (a top_tech.py company or a portfolio_discovery.py
    portfolio company): in 1 of 6 priority groups, and one group rides along on every
    poll -> checked every 6 polls = every 30 min. (6, not 3, since
    2026-11-14: priority is ~1,100 of ~2,500 boards, and every 15 min kept
    ~480 boards a poll in flight around the clock; 30 min is ~300.)
A board lands in its slice by a stable hash of `kind:slug`, so boards added
or dropped between polls never shift the others, and one rotation of 12
polls covers every board.

A slice should take at most SLICE_BUDGET (half a poll interval, 150 s). One
that takes longer re-plans with proportionally more, smaller slices (and the
priority cadence stretches by the same factor) and restarts the rotation; a
whole rotation that runs well under budget steps the count back toward 12.
Each slice's duration is logged. A board's first successful fetch only learns
its existing postings (no flood when a board joins the list); from then on its
new postings go through the same "never seen" set and prefilter/score/select
path as feed rows. Lever is a hand-off portal (its hCaptcha), so the watcher
could never apply to a Lever posting: its boards join the rotation only once
Lever stops being one (or FASTLANE_BOARD_KINDS=gh,as,lv). The watcher reads
board_health but never writes it -- the nightly crawl owns that file.
"""
from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import sys
import time
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from jobbot import config  # noqa: F401  -- loads .env
from jobbot import personal_config, portals

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "out" / "fastlane"
SEEN = DIR / "seen.json"
QUEUE = DIR / "queue.jsonl"
EVENTS = DIR / "events.jsonl"
PIDFILE = DIR / "watcher.pid"
LOG = ROOT / "out" / "logs" / "fastlane.log"
PY = str(ROOT / ".venv" / "bin" / "python")

POLL_MINUTES = float(os.environ.get("FASTLANE_POLL_MINUTES", "5"))
MIN_SCORE = float(os.environ.get("FASTLANE_MIN_SCORE", "78"))
MAX_AGE_HOURS = float(os.environ.get("FASTLANE_MAX_AGE_HOURS", "36"))
PER_HOUR = int(os.environ.get("FASTLANE_PER_HOUR", "2"))
PER_DAY = int(os.environ.get("FASTLANE_PER_DAY", "6"))

BOARDS = DIR / "boards.json"
BOARDS_ON = os.environ.get("FASTLANE_BOARDS", "1") != "0"
#: Every board is in 1 of BOARD_SLICES slices: checked every BOARD_SLICES polls.
BOARD_SLICES = max(1, int(os.environ.get("FASTLANE_BOARD_SLICES", "12")))
#: Priority boards are in 1 of PRIORITY_EVERY groups: checked every PRIORITY_EVERY polls.
PRIORITY_EVERY = max(1, int(os.environ.get("FASTLANE_PRIORITY_EVERY", "6")))
#: A slice must finish inside this share of a poll interval, or the slices shrink.
SLICE_BUDGET_FRACTION = float(os.environ.get("FASTLANE_SLICE_BUDGET_FRACTION", "0.5"))
MAX_SLICES = int(os.environ.get("FASTLANE_MAX_SLICES", "96"))
#: Requests in flight per host from the watcher (the nightly crawl uses 3).
BOARD_WORKERS = max(1, int(os.environ.get("FASTLANE_BOARD_WORKERS", "2")))
_KIND_PORTAL = {"gh": "greenhouse", "as": "ashby", "lv": "lever"}

_SIMPLIFY_URL = ("https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev"
                 "/.github/scripts/listings.json")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _log(msg: str) -> None:
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)


def _event(**row) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    row.setdefault("at", datetime.now().isoformat(timespec="seconds"))
    with EVENTS.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _events() -> list[dict]:
    try:
        return [json.loads(l) for l in EVENTS.read_text(encoding="utf-8").splitlines() if l.strip()]
    except (OSError, ValueError):
        return []


# --------------------------------------------------------------------- seen


def job_key(row: dict) -> str:
    url = row.get("apply_url", "")
    return portals.job_key(url) or url


def load_seen() -> set[str] | None:
    try:
        return set(json.loads(SEEN.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def save_seen(seen: set[str]) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = SEEN.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(seen)), encoding="utf-8")
    tmp.replace(SEEN)


# ------------------------------------------------------------------ sources


def fetch_candidates() -> list[dict]:
    """Every current posting from the fast feeds, as ats_client-shaped rows."""
    import requests

    from jobbot import simplify_source, speedyapply_source

    rows: list[dict] = []
    try:
        resp = requests.get(_SIMPLIFY_URL, timeout=60)
        resp.raise_for_status()
        DIR.mkdir(parents=True, exist_ok=True)
        fresh = DIR / "simplify_listings.json"
        fresh.write_text(resp.text, encoding="utf-8")
        simplify_source._DATA, simplify_source._INTERN_DATA = fresh, DIR / "_none.json"
        rows += simplify_source.fetch_jobs(known_portals_only=True)
    except Exception as exc:
        _log(f"simplify fetch failed: {exc}")
    try:
        rows += speedyapply_source.fetch_jobs()
    except Exception as exc:
        _log(f"speedyapply fetch failed: {exc}")
    return rows


# ----------------------------------------------------------- board rotation


def _bkey(kind: str, slug: str) -> str:
    from jobbot import board_health
    return board_health.key(kind, slug)


def board_kinds() -> tuple[str, ...]:
    """Board kinds worth polling: portals the watcher can actually submit on."""
    raw = os.environ.get("FASTLANE_BOARD_KINDS", "").strip()
    if raw:
        return tuple(k for k in (x.strip() for x in raw.split(",")) if k in _KIND_PORTAL)
    from jobbot.orchestrator import contracts as C
    return tuple(k for k, p in _KIND_PORTAL.items() if p in C.PORTALS and p not in C.HANDOFF_PORTALS)


def board_tasks() -> list[tuple[str, str]]:
    """The nightly crawl's own board list (ats_client.board_tasks), for the
    kinds the watcher can apply to, with Greenhouse discovery on as in
    deploy/nightly.sh. The slug caches the nightly crawl writes under data/
    are read at any age, so the watcher never re-mines the Simplify feeds
    itself; only a missing cache is rebuilt."""
    from jobbot import ats_client, board_discovery

    kinds = board_kinds()
    for kind in kinds:
        path = board_discovery._CACHE_DIR / f"{kind}_slugs.json"
        try:
            board_discovery._board_cache[kind] = (time.time(), json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            board_discovery._board_cache.pop(kind, None)
    before = config.GREENHOUSE_DISCOVER_BOARDS
    config.GREENHOUSE_DISCOVER_BOARDS = True
    try:
        return ats_client.board_tasks(kinds)
    finally:
        config.GREENHOUSE_DISCOVER_BOARDS = before


def _health(names: dict):
    """board_health as the nightly crawl left it. The watcher skips the boards
    it marked dead but never saves the file (the nightly run owns it, and two
    writers would lose each other's updates). Greenhouse display names the
    watcher looks up are kept in its own state, so each is asked for once."""
    from jobbot import board_health

    class _WatcherHealth(board_health.Health):
        def cached_name(self, kind, slug):
            return names.get(board_health.key(kind, slug)) or super().cached_name(kind, slug)

        def set_name(self, kind, slug, name):
            if name:
                names[board_health.key(kind, slug)] = name

        def save(self):
            pass

    return _WatcherHealth()


def priority_boards(tasks: list[tuple[str, str]], health=None) -> set[str]:
    """Board keys of top-tech companies (top_tech.py) and portfolio startups
    (portfolio_discovery.py). Never raises: no data means no priority."""
    from jobbot import ats_client, top_tech

    out: set[str] = set()
    try:
        for c in json.loads(top_tech.UNIVERSE.read_text(encoding="utf-8"))["companies"]:
            if c.get("ats") in _KIND_PORTAL and c.get("board") and top_tech.is_top(c.get("name", "")):
                out.add(_bkey(c["ats"], c["board"]))
    except Exception as exc:
        _log(f"top-tech boards unavailable: {exc}")
    try:
        from jobbot.portfolio_discovery import load_portfolio_slugs
        out |= {_bkey(k, s) for k, slugs in load_portfolio_slugs().items() for s in slugs}
    except Exception:
        pass
    keep = set()
    for kind, slug in tasks:
        k = _bkey(kind, slug)
        if k in out:
            keep.add(k)
            continue
        try:
            name = (health.cached_name(kind, slug) if health is not None else "") or ats_client._prettify(slug)
            if top_tech.is_top(name):
                keep.add(k)
        except Exception:
            continue
    return keep


def _slot(key: str, n: int) -> int:
    return zlib.crc32(key.encode("utf-8")) % max(1, n)


def priority_every(slices: int) -> int:
    """Polls between two checks of a priority board. Stretches with the slices
    when an overrun has shrunk them, so both cadences slow by the same factor."""
    return max(1, math.ceil(PRIORITY_EVERY * slices / BOARD_SLICES))


def slice_of(tasks: list[tuple[str, str]], priority: set[str], pos: int, slices: int) -> list[tuple[str, str]]:
    """The boards one poll fetches: the normal boards hashed to slice
    `pos % slices`, plus the priority boards hashed to group `pos % every`.
    Over `slices` consecutive polls every board is fetched at least once."""
    every = priority_every(slices)
    out = []
    for kind, slug in tasks:
        k = _bkey(kind, slug)
        if k in priority:
            if _slot(k, every) == pos % every:
                out.append((kind, slug))
        elif _slot(k, slices) == pos % slices:
            out.append((kind, slug))
    return out


def slice_budget() -> float:
    return POLL_MINUTES * 60 * SLICE_BUDGET_FRACTION


def load_boards_state() -> dict:
    try:
        state = json.loads(BOARDS.read_text(encoding="utf-8"))
        if isinstance(state, dict):
            return state
    except (OSError, ValueError):
        pass
    return {}


def save_boards_state(state: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = BOARDS.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(BOARDS)


def account_slice(state: dict, seconds: float, now: datetime | None = None) -> str:
    """Advance the rotation after one slice took `seconds`. An overrun re-plans
    with proportionally more (smaller) slices and restarts the rotation; a full
    rotation well under budget steps the count back toward BOARD_SLICES.
    Returns a note for the log ('' when nothing changed)."""
    now = now or datetime.now()
    budget = slice_budget()
    slices = int(state.get("slices") or BOARD_SLICES)
    durations = state.setdefault("rotation_seconds", [])
    durations.append(round(seconds, 1))
    if seconds > budget and slices < MAX_SLICES:
        new = min(MAX_SLICES, max(slices + 1, math.ceil(slices * seconds / budget)))
        state.update(slices=new, pos=0, rotation_started=None, rotation_seconds=[],
                     last_resize={"at": now.isoformat(timespec="seconds"), "from": slices, "to": new,
                                  "why": f"slice took {seconds:.0f}s > {budget:.0f}s budget"})
        return f"; overran {budget:.0f}s budget: {slices} -> {new} slices, rotation restarts"
    pos = int(state.get("pos") or 0) + 1
    note = ""
    if pos >= slices:
        started = state.get("rotation_started")
        state["last_full_rotation"] = now.isoformat(timespec="seconds")
        if started:
            try:
                state["last_rotation_minutes"] = round(
                    (now - datetime.fromisoformat(started)).total_seconds() / 60, 1)
            except ValueError:
                pass
        state["rotations"] = int(state.get("rotations") or 0) + 1
        if slices > BOARD_SLICES and max(durations) < 0.4 * budget:
            new = max(BOARD_SLICES, math.floor(slices * 0.75))
            state["last_resize"] = {"at": now.isoformat(timespec="seconds"), "from": slices, "to": new,
                                    "why": f"slowest slice {max(durations):.0f}s, well under budget"}
            state["slices"] = slices = new
            note = f"; rotation well under budget: {state['last_resize']['from']} -> {new} slices"
        pos = 0
        state["rotation_started"] = None
        state["rotation_seconds"] = []
    state["pos"] = pos
    state["slices"] = slices
    return note


def _board_row(kind: str, slug: str, job: dict) -> dict:
    """A board posting as the apply path wants it. A Greenhouse posting behind
    the company's own domain (stripe.com/jobs/search?gh_jid=...) gets its
    public Greenhouse form: this board's own API just listed that id, which is
    the confirmation gh_custom.resolve otherwise makes a request for."""
    row = dict(job)
    if kind == "gh" and portals.portal_of(row.get("apply_url", "")) != "greenhouse":
        jid = str(row.get("job_id", "")).removeprefix("gh-")
        if jid.isdigit():
            from jobbot import gh_custom
            row["listing_url"] = row.get("apply_url", "")
            row["apply_url"] = gh_custom.FORM.format(slug=slug, jid=jid)
    return row


def poll_boards() -> dict:
    """Fetch this poll's slice of company boards.

    Returns {"rows": postings from boards seen before, "learned": job keys
    from boards fetched for the first time (to mark seen, never to apply),
    "info": counts for the log, "state": the rotation state to save once the
    seen set is saved}. Never raises.
    """
    from jobbot import ats_client

    out = {"rows": [], "learned": set(), "info": {}, "state": None}
    if not BOARDS_ON:
        return out
    try:
        tasks = board_tasks()
    except Exception as exc:
        _log(f"board list unavailable: {type(exc).__name__}: {exc}")
        return out
    if not tasks:
        return out
    state = load_boards_state()
    health = _health(state.setdefault("names", {}))
    today = date.today().isoformat()
    gone = {k: d for k, d in (state.get("gone") or {}).items() if d == today}
    live = [t for t in tasks if not health.should_skip(*t) and _bkey(*t) not in gone]
    priority = priority_boards(live, health)
    slices = int(state.get("slices") or 0)
    if slices < BOARD_SLICES:          # first run, or FASTLANE_BOARD_SLICES raised
        state.update(slices=BOARD_SLICES, pos=0, rotation_started=None, rotation_seconds=[])
        slices = BOARD_SLICES
    pos = int(state.get("pos") or 0) % slices
    if not state.get("rotation_started"):
        state["rotation_started"] = datetime.now().isoformat(timespec="seconds")
    todo = slice_of(live, priority, pos, slices)
    results: dict = {}
    t0 = time.monotonic()
    try:
        ats_client.fetch_boards(todo, health, max_workers=BOARD_WORKERS, results=results)
    except Exception as exc:
        _log(f"board slice failed: {type(exc).__name__}: {exc}")
    seconds = time.monotonic() - t0
    known = set(state.get("known") or [])
    new_boards = 0
    for (kind, slug), jobs in results.items():
        k = _bkey(kind, slug)
        if jobs is None:               # 404: not again today; the nightly crawl tracks it
            gone[k] = today
            continue
        jobs = [_board_row(kind, slug, j) for j in jobs]
        if k in known:
            out["rows"] += jobs
        else:                          # first sight: learn what is already there
            out["learned"] |= {job_key(j) for j in jobs if job_key(j)}
            known.add(k)
            new_boards += 1
    n_priority = sum(1 for t in todo if _bkey(*t) in priority)
    state.update(known=sorted(known), gone=gone, total=len(live), priority=len(priority),
                 dead_skipped=len(tasks) - len(live), kinds=list(board_kinds()),
                 last_slice={"at": datetime.now().isoformat(timespec="seconds"), "index": pos + 1,
                             "of": slices, "boards": len(todo), "priority": n_priority,
                             "answered": sum(1 for v in results.values() if v is not None),
                             "seconds": round(seconds, 1)})
    note = account_slice(state, seconds)
    _log(f"boards: slice {pos + 1}/{slices}, {len(todo)} boards ({n_priority} priority) in {seconds:.0f}s, "
         f"{sum(1 for v in results.values() if v is not None)} answered, {new_boards} new board(s) learned, "
         f"{len(out['rows'])} postings{note}")
    out["info"] = {"slice": f"{pos + 1}/{slices}", "boards": len(todo), "seconds": round(seconds, 1),
                   "new_boards": new_boards}
    out["state"] = state
    return out


def _commit_boards(polled: dict) -> None:
    if polled.get("state") is not None:
        save_boards_state(polled["state"])


def board_status_lines(state: dict | None = None) -> list[str]:
    """Board coverage for `status`, from the saved rotation state (no fetching)."""
    if not BOARDS_ON:
        return ["boards: off (FASTLANE_BOARDS=0)"]
    state = load_boards_state() if state is None else state
    if not state.get("total"):
        return ["boards: no slice polled yet"]
    slices = int(state.get("slices") or BOARD_SLICES)
    every = priority_every(slices)
    kinds = ", ".join(_KIND_PORTAL.get(k, k) for k in state.get("kinds") or [])
    lines = [f"boards: {state['total']} in rotation ({kinds}), {state.get('priority', 0)} priority, "
             f"{state.get('dead_skipped', 0)} dead/404 skipped; {len(state.get('known') or [])} learned",
             f"  cadence: every board each {slices * POLL_MINUTES:g} min ({slices} slices), "
             f"priority boards each {every * POLL_MINUTES:g} min"
             + (" -- slowed by an overrun" if slices > BOARD_SLICES else ""),
             f"  next slice: {int(state.get('pos') or 0) + 1}/{slices}"]
    ls = state.get("last_slice") or {}
    if ls:
        lines.append(f"  last slice: {ls.get('at')} #{ls.get('index')}/{ls.get('of')}, {ls.get('boards')} boards "
                     f"({ls.get('priority')} priority), {ls.get('answered')} answered, {ls.get('seconds')}s "
                     f"(budget {slice_budget():.0f}s)")
    if state.get("last_full_rotation"):
        took = state.get("last_rotation_minutes")
        lines.append(f"  last full rotation: {state['last_full_rotation']}"
                     + (f", took {took:g} min" if took is not None else "")
                     + f" ({state.get('rotations', 0)} so far)")
    else:
        lines.append("  last full rotation: none completed yet")
    if state.get("last_resize"):
        r = state["last_resize"]
        lines.append(f"  last resize: {r.get('at')} {r.get('from')} -> {r.get('to')} slices ({r.get('why')})")
    return lines


# ----------------------------------------------------------------- pipeline


def _age_hours(row: dict) -> float | None:
    from jobbot.timestamps import parse_dt
    dt = parse_dt(str(row.get("date_posted") or ""))
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (_now() - dt).total_seconds() / 3600


def prefilter(jobs: list[dict]) -> list[dict]:
    """The nightly pipeline's own cheap filters, in its order, before any
    tokens are spent. Returns queue-shaped rows."""
    from jobbot import attempts, early_career, personal, run_personal
    from jobbot.classifier import classify
    from jobbot.orchestrator import contracts as C
    from jobbot.rows import build_row

    pulled_at = datetime.now(timezone.utc).isoformat()
    rows = []
    for job in jobs:
        portal = portals.portal_of(job.get("apply_url", ""))
        if portal not in C.PORTALS or portal in C.HANDOFF_PORTALS:
            continue
        c = classify(job.get("title", ""), job.get("description", ""), job.get("company", ""),
                     job.get("commitment", ""))
        if c is None and personal_config.PERSONAL_ADMIT_UNLABELED:
            c = early_career.admit(job)
        if c is None:
            continue
        country = run_personal.region_of(job, c)  # the profile's countries only
        if country is None:
            continue
        age = _age_hours(job)
        if age is not None and age > MAX_AGE_HOURS:
            continue
        row = build_row(job, c, pulled_at)
        row["country"] = country
        row["description"] = job.get("description", "") or ""
        row["portal"] = portal
        if job.get("listing_url"):
            row["listing_url"] = job["listing_url"]
        rows.append(row)
    rows = run_personal._drop_already_applied(rows)
    rows = run_personal.drop_unapplied_profiles(rows)
    blocked = attempts.blocked_keys()
    rows = [r for r in rows if not (attempts.keys_for(r) & blocked)]
    if rows:
        from jobbot import ranker
        try:
            ranker.fill_descriptions(rows)
        except Exception as exc:
            _log(f"description fetch failed: {exc}")
        rows = personal.filter_rows(rows)    # the posting's own sponsorship/citizenship text
    return rows


def select(scored: list[dict]) -> list[dict]:
    keep = [r for r in scored if isinstance(r.get("score"), (int, float)) and r["score"] >= MIN_SCORE]
    keep.sort(key=lambda r: -r["score"])
    return keep


def _budget_left() -> int:
    now = datetime.now()
    tried = [e for e in _events() if e.get("kind") == "apply"]
    hour = sum(1 for e in tried if now - datetime.fromisoformat(e["at"]) < timedelta(hours=1))
    day = sum(1 for e in tried if now - datetime.fromisoformat(e["at"]) < timedelta(days=1))
    return max(0, min(PER_HOUR - hour, PER_DAY - day))


def _sent_ids() -> set[str]:
    path = ROOT / "out" / "applications" / "sent.jsonl"
    try:
        return {json.loads(l).get("job_id", "") for l in path.read_text(encoding="utf-8").splitlines() if l.strip()}
    except (OSError, ValueError):
        return set()


def _last_attempt(job_id: str) -> dict:
    path = ROOT / "out" / "applications" / "attempts.jsonl"
    last: dict = {}
    try:
        for l in path.read_text(encoding="utf-8").splitlines():
            try:
                a = json.loads(l)
            except ValueError:
                continue
            if a.get("job_id") == job_id:
                last = a
    except OSError:
        pass
    return last


def apply_now(rows: list[dict]) -> str:
    """One fast-mode orchestrator run over these rows. Returns its status."""
    DIR.mkdir(parents=True, exist_ok=True)
    QUEUE.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    wanted = sorted({r["portal"] for r in rows})
    log = (ROOT / "out" / "logs" / f"orchestrator-{datetime.now():%Y-%m-%d-%H%M}-fastlane.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        proc = subprocess.run([PY, "-m", "jobbot.orchestrator", "run", "--mode", "clean", "--fast",
                               "--queue", str(QUEUE), "--portals", ",".join(wanted)],
                              cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
    tail = log.read_text(encoding="utf-8", errors="replace")[-2000:]
    if "[orchestrator] not starting:" in tail:
        return "locked"
    return "ok" if proc.returncode == 0 else "failed"


def _telegram(text: str) -> None:
    """One line per attempt to the optional Telegram channel (silent when it is
    not configured). Name kept: tests patch it."""
    try:
        from jobbot import telegram
        telegram.notify(text)
    except Exception as exc:
        _log(f"notify failed: {exc}")


def _fmt_age(row: dict) -> str:
    h = _age_hours(row)
    if h is None:
        return "posting age unknown"
    return f"posted {int(h * 60)} min ago" if h < 1 else f"posted {h:.0f}h ago"


def cycle() -> dict:
    """One poll. First ever run only learns what exists (no flood)."""
    from jobbot import ranker

    jobs = fetch_candidates()
    boards = poll_boards()
    learned = boards["learned"]       # postings already up on a board seen for the first time
    jobs = jobs + boards["rows"]
    seen = load_seen()
    keys = {job_key(j) for j in jobs if job_key(j)}
    if seen is None:
        save_seen(keys | learned)
        _commit_boards(boards)
        _log(f"first run: learned {len(keys | learned)} existing postings; watching from now on")
        return {"learned": len(keys | learned)}
    new, fresh = [], set()
    for j in jobs:                    # a posting on a board and in a feed is one posting
        k = job_key(j)
        if k and k not in seen and k not in fresh:
            fresh.add(k)
            new.append(j)
    counts = {"feeds": len(jobs) - len(boards["rows"]), "new": len(new)}
    if boards["info"]:
        counts["boards"] = boards["info"]
    if not new:
        if learned - seen:
            save_seen(seen | learned)
        _commit_boards(boards)
        return counts
    rows = prefilter(new)
    counts["passed_filters"] = len(rows)
    scored = ranker.score_now(rows) if rows else []
    picks = select(scored)
    counts["strong"] = len(picks)
    for r in scored:
        _event(kind="seen", job_id=r.get("job_id"), company=r.get("company"), title=r.get("title"),
               score=r.get("score"), picked=r in picks)
    budget = _budget_left()
    todo, later = picks[:budget], picks[budget:]
    status = "skipped"
    if todo:
        status = apply_now(todo)
        counts["apply_status"] = status
        if status != "locked":   # a run the nightly lock refused is not an attempt
            for r in todo:
                _event(kind="apply", job_id=r["job_id"], company=r["company"], title=r["title"],
                       score=r["score"])
        sent = _sent_ids()
        for r in todo:
            if status == "locked":
                continue
            if r["job_id"] in sent:
                _telegram(f"⚡ Applied: {r['company']} — {r['title']} ({_fmt_age(r)}, fit {r['score']:.0f})")
            else:
                a = _last_attempt(r["job_id"])
                _telegram(f"⚡ Tried {r['company']} — {r['title']}: {a.get('outcome', 'not submitted')}"
                          f"{' (' + a['reason'][:90] + ')' if a.get('reason') else ''}. The nightly run will retry.")
    if later:
        counts["over_budget"] = len(later)   # strong but over the hourly/daily cap: nightly catches them
    # Locked out by the nightly run: those stay unseen and are retried the next
    # time they are listed (a feed: next poll; a board: its next slice).
    retry = {job_key(r) for r in todo} if status == "locked" else set()
    save_seen(seen | (({job_key(j) for j in new} | learned) - retry))
    _commit_boards(boards)
    return counts


# ------------------------------------------------------------------ process


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running_pid() -> int | None:
    try:
        pid = int(PIDFILE.read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if _alive(pid) else None


def run_forever() -> int:
    DIR.mkdir(parents=True, exist_ok=True)
    if running_pid() and running_pid() != os.getpid():
        _log(f"already running as pid {running_pid()}")
        return 0
    PIDFILE.write_text(str(os.getpid()))
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    _log(f"watcher up: every {POLL_MINUTES:g} min, score >= {MIN_SCORE:g}, "
         f"posted <= {MAX_AGE_HOURS:g}h, max {PER_HOUR}/h and {PER_DAY}/day; "
         + (f"boards: all every {BOARD_SLICES * POLL_MINUTES:g} min, priority every "
            f"{priority_every(BOARD_SLICES) * POLL_MINUTES:g} min" if BOARDS_ON else "boards off"))
    try:
        while not stop["flag"]:
            started = time.monotonic()
            try:
                _log(f"cycle {cycle()}")
            except Exception as exc:
                _log(f"cycle failed: {type(exc).__name__}: {exc}")
            while not stop["flag"] and time.monotonic() - started < POLL_MINUTES * 60:
                time.sleep(5)
    finally:
        if PIDFILE.exists() and PIDFILE.read_text().strip() == str(os.getpid()):
            PIDFILE.unlink()
    _log("watcher stopped")
    return 0


def ensure() -> int:
    """Start the watcher detached if it is not running (the routine calls this)."""
    pid = running_pid()
    if pid:
        print(f"watcher running (pid {pid})")
        return 0
    LOG.parent.mkdir(parents=True, exist_ok=True)
    log = LOG.open("a", encoding="utf-8")
    p = subprocess.Popen([PY, "-m", "jobbot.fastlane", "run"], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    print(f"watcher started (pid {p.pid}); log {LOG}")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "status"
    if cmd == "run":
        return run_forever()
    if cmd == "ensure":
        return ensure()
    if cmd == "dry":
        # What would be applied to right now, ignoring "seen": nothing is applied.
        from jobbot import ranker
        rows = prefilter(fetch_candidates())
        print(f"{len(rows)} posting(s) from the last {MAX_AGE_HOURS:g}h pass the filters; scoring up to 20")
        for r in sorted(ranker.score_now(rows[:20]), key=lambda r: -(r.get("score") or 0)):
            mark = "APPLY" if (r.get("score") or 0) >= MIN_SCORE else "skip "
            print(f"  {mark} {r.get('score', '?'):>3}  {r['company']} — {r['title']} ({_fmt_age(r)})")
        return 0
    if cmd == "once":
        print(json.dumps(cycle()))
        return 0
    if cmd == "stop":
        pid = running_pid()
        if pid:
            os.kill(pid, signal.SIGTERM)
            print(f"stopping pid {pid}")
        else:
            print("not running")
        return 0
    if cmd == "status":
        pid = running_pid()
        ev = _events()
        applied = [e for e in ev if e.get("kind") == "apply"]
        print(f"watcher: {'running (pid %d)' % pid if pid else 'not running'}")
        print(f"rules: score >= {MIN_SCORE:g}, posted <= {MAX_AGE_HOURS:g}h, max {PER_HOUR}/h, {PER_DAY}/day, "
              f"poll every {POLL_MINUTES:g} min")
        print(f"seen so far: {len(load_seen() or [])}; fast-lane applications: {len(applied)}")
        for e in applied[-5:]:
            print(f"  {e['at']}  {e['company']} — {e['title']} (fit {e.get('score')})")
        for line in board_status_lines():
            print(line)
        return 0
    print("usage: python -m jobbot.fastlane [status|ensure|run|once|dry|stop]")
    return 2


if __name__ == "__main__":
    sys.exit(main())
