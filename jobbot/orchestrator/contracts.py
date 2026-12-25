"""The shapes every orchestrator phase agrees on.

The orchestrator trusts files and invariants, never an agent's own account of
what it did. Every phase returns a `PhaseResult`; the run's manifest is the
list of them. Apply workers do not write `sent.jsonl`: they write **claims**,
and only the verify phase promotes a claim into the ledger after finding
evidence. That makes the 2026-09-20 failure mode (agents reporting
submissions that never happened) structurally impossible rather than
forbidden by prompt.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "out"
RUNS = OUT / "runs"
QUEUE = ROOT / "data" / "personal_applications.jsonl"
SENT = OUT / "applications" / "sent.jsonl"
ATTEMPTS = OUT / "applications" / "attempts.jsonl"
NEEDS_REVIEW = ROOT / "needs-review"
#: Keyword-tailored builds (docs/ats-keywords.md), one directory per job. Their
#: size varies; the invariant checks them against the run's manifest instead.
RESUMES_TAILORED = OUT / "resumes" / "tailored"
PLAYBOOKS = ROOT / "docs" / "playbooks"

#: Shared by every driver (deploy/overnight.sh, a scheduled agent task). One
#: path, so no two drivers can ever apply concurrently.
LOCK = OUT / ".overnight.lock"


# Base resumes are not named here: each application profile in
# profile/search.yml names the resume its forms upload
# (`application_profiles.<name>.resume_pdf`, read through jobbot.profile by
# apply.application_profile and invariants).


#: The model for every agent session that judges or writes in the
#: candidate's name: verify, outreach, email.
AGENT_MODEL = "claude-opus-5-5"
#: The apply workers run on Sonnet, to save tokens: four long browser sessions
#: a night are most of the spend. The verifier that gates their claims stays
#: on AGENT_MODEL.
WORKER_MODEL = "claude-sonnet-5-5"

PORTALS = ("greenhouse", "ashby", "lever", "workday", "waas")

#: Per-portal submission target and attempt ceiling for one run.
#:
#: The ceiling is set well above the target because workers spend attempts on
#: parks: with a ceiling close to the target, a worker ran out of attempts
#: long before it reached its target, while the portal with the best yield
#: hit its target early and stopped with rows untouched. Lever cannot submit
#: at all (invisible hCaptcha, lever.md Obstacle 8); its worker fills forms
#: and hands them to the candidate, so its ceiling caps open hand-off tabs.
#: The targets sum to a little more than a night is expected to land.
PORTAL_BUDGETS: dict[str, tuple[int, int]] = {
    "ashby": (30, 90),
    "greenhouse": (20, 70),
    "workday": (12, 45),
    "lever": (4, 8),
    # Work at a Startup joined 2026-10-04 (docs/playbooks/workatastartup.md).
    # Deliberately small for a first night: the portal needs one YC account
    # created before anything can be submitted, every application carries a
    # founder note, and nothing here has run before. Raise it once a night
    # has actually landed submissions.
    "waas": (4, 12),
}

#: Reason prefix for a form a worker filled and left open for the candidate to
#: submit (Lever's hCaptcha). Recorded as `parked`, so the 14-day cooldown
#: stops the next night refilling it; the brief lists these with their URLs.
HANDOFF_PREFIX = "HANDOFF:"

#: portal -> the playbook a worker must read first.
PORTAL_PLAYBOOK = {
    "greenhouse": "greenhouse.md",
    "ashby": "ashby.md",
    "lever": "lever.md",
    "workday": "accounts.md",
    "waas": "workatastartup.md",
}

# Big names switched to auto-apply in jobbot/big_names.json (`auto_apply`,
# `playbook`, `budget`): each gets a worker, its playbook and a small budget.
# Their per-company application caps (Google, TikTok/ByteDance) are why the
# budgets are small: an application there is scarce, so best fit goes first.
from jobbot import portals as _portals  # noqa: E402

for _name, _row in _portals.AUTO_APPLY.items():
    PORTAL_PLAYBOOK.setdefault(_name, _row.get("playbook") or f"{_name}.md")
    _budget = _row.get("budget") or [3, 9]
    PORTAL_BUDGETS.setdefault(_name, (int(_budget[0]), int(_budget[1])))
PORTALS = PORTALS + tuple(p for p in _portals.AUTO_APPLY if p not in PORTALS)

#: Portals where a worker fills and verifies but never submits: the candidate
#: does. Lever: an invisible hCaptcha. A big name with `handoff` in
#: big_names.json: its reason (Google, 2026-11-05: the profile attestation and
#: privacy consent are the candidate's to tick, and the safety checks refuse an
#: agent doing it for them).
HANDOFF_REASONS: dict[str, str] = {"lever": "Lever hCaptcha"}
for _name, _row in _portals.AUTO_APPLY.items():
    if _row.get("handoff"):
        HANDOFF_REASONS[_name] = str(_row["handoff"])
HANDOFF_PORTALS = frozenset(HANDOFF_REASONS)

#: portal -> the application profiles its worker may take (big_names.json
#: `profiles`). Absent means every profile. Amazon: full-time only, because
#: Amazon keeps one resume per applicant and the internship and full-time
#: resumes disagree on graduation.
PORTAL_PROFILES: dict[str, frozenset] = {
    _name: frozenset(_row["profiles"]) for _name, _row in _portals.AUTO_APPLY.items() if _row.get("profiles")
}

Status = Literal["ok", "degraded", "failed", "skipped"]


@dataclass
class PhaseResult:
    """What a phase returns. `degraded` means the run may continue."""

    phase: str
    status: Status
    counts: dict[str, int] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    started_at: str = ""
    ended_at: str = ""

    @property
    def blocks_run(self) -> bool:
        return self.status == "failed"

    def to_dict(self) -> dict:
        return asdict(self)


Outcome = Literal["submitted", "parked", "ineligible", "uncertain", "skipped"]


@dataclass
class Claim:
    """One line in out/runs/<run_id>/claims/<portal>.jsonl, written by a worker.

    A `submitted` claim is only a claim. `evidence_text` must be the page's
    `body.innerText` excerpt captured immediately after the submit click, and
    `evidence_url` the page URL at that moment. The verifier decides.
    """

    job_id: str
    company: str
    title: str
    apply_url: str
    portal: str
    outcome: Outcome
    reason: str = ""
    evidence_text: str = ""
    evidence_url: str = ""
    claimed_at: str = ""
    score: int | None = None
    sponsorship_confidence: str = ""

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, line: str) -> "Claim":
        data = json.loads(line)
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


Verdict = Literal["verified", "unverified"]


@dataclass
class Verification:
    """One line in out/runs/<run_id>/verified.jsonl, written by the verify phase."""

    job_id: str
    company: str
    verdict: Verdict
    evidence_kind: str = ""  # "email" | "page" | ""
    evidence_ref: str = ""   # Gmail message id, or URL + excerpt
    notes: str = ""


def run_dir(run_id: str) -> Path:
    return RUNS / run_id


def claims_dir(run_id: str) -> Path:
    return run_dir(run_id) / "claims"


def slices_dir(run_id: str) -> Path:
    return run_dir(run_id) / "slices"


def read_claims(run_id: str) -> list[Claim]:
    out: list[Claim] = []
    d = claims_dir(run_id)
    if not d.exists():
        return out
    for p in sorted(d.glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    out.append(Claim.from_json(line))
                except Exception:
                    continue
    return out


Mode = Literal["clean", "prepare"]


@dataclass
class RunContext:
    """Passed to every phase's `async def run(ctx) -> PhaseResult`.

    `mode`: "clean" submits when every AGENT-RULES condition holds; "prepare"
    fills and verifies every field but never clicks submit (the smoke-test
    mode). `limit`, when set, caps attempts per portal and overrides
    PORTAL_BUDGETS -- used for end-to-end smoke runs. `profile`, when set,
    keeps only rows of that application profile (a key of search.yml
    application_profiles, e.g. full_time), so a smoke run can pick e.g. a
    full-time form.
    """

    run_id: str
    mode: Mode = "clean"
    portals: tuple[str, ...] = PORTALS
    limit: int | None = None
    profile: str | None = None
    queue_rows: list[dict] = field(default_factory=list)
    results: list[PhaseResult] = field(default_factory=list)

    @property
    def dir(self) -> Path:
        return run_dir(self.run_id)

    def budget(self, portal: str) -> tuple[int, int]:
        target, ceiling = PORTAL_BUDGETS[portal]
        if self.limit is not None:
            return min(target, self.limit), self.limit
        return target, ceiling
