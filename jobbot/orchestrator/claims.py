"""Workers record what happened as claims. They never write the ledger.

A `submitted` claim is only a claim until the verify phase finds evidence and
promotes it into `sent.jsonl`. Workers call the CLI through Bash:

    .venv/bin/python -m jobbot.orchestrator.claims --run RUN_ID --portal ashby \\
        --job-id as-123 --company Acme --title "SWE Intern" --url https://... \\
        --outcome submitted --evidence-url https://... --evidence-file /tmp/x.txt

Evidence text is read from a file so page text never goes through shell
quoting. A `submitted` claim without evidence text and URL is refused.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from .contracts import Claim, claims_dir

OUTCOMES = ("submitted", "parked", "ineligible", "uncertain", "skipped")
MAX_EVIDENCE_CHARS = 4000


class ClaimError(ValueError):
    pass


def validate(claim: Claim) -> None:
    if claim.outcome not in OUTCOMES:
        raise ClaimError(f"unknown outcome {claim.outcome!r}")
    if not claim.job_id.strip():
        raise ClaimError("job_id is required")
    if not claim.portal.strip():
        raise ClaimError("portal is required")
    if claim.outcome == "submitted":
        if not claim.evidence_text.strip():
            raise ClaimError(
                "a submitted claim needs --evidence-file with the page's body.innerText "
                "captured right after the click"
            )
        if not claim.evidence_url.strip():
            raise ClaimError("a submitted claim needs --evidence-url (the page URL after the click)")
    if claim.outcome in ("parked", "ineligible") and not claim.reason.strip():
        raise ClaimError(f"a {claim.outcome} claim needs --reason")


def append_claim(run_id: str, claim: Claim) -> Path:
    """Validate, then append one line with a single O_APPEND write."""
    validate(claim)
    if not claim.claimed_at:
        claim.claimed_at = datetime.now().isoformat(timespec="seconds")
    claim.evidence_text = claim.evidence_text[:MAX_EVIDENCE_CHARS]
    path = claims_dir(run_id) / f"{claim.portal}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (claim.to_json() + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    return path


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m jobbot.orchestrator.claims")
    p.add_argument("--run", required=True)
    p.add_argument("--portal", required=True)
    p.add_argument("--job-id", required=True)
    p.add_argument("--company", default="")
    p.add_argument("--title", default="")
    p.add_argument("--url", default="")
    p.add_argument("--outcome", required=True, choices=OUTCOMES)
    p.add_argument("--reason", default="")
    p.add_argument("--evidence-url", default="")
    p.add_argument("--evidence-file", default="")
    p.add_argument("--score", type=int, default=None)
    p.add_argument("--sponsorship-confidence", default="")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    evidence = ""
    if args.evidence_file:
        try:
            evidence = Path(args.evidence_file).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"cannot read --evidence-file: {exc}", file=sys.stderr)
            return 2
    claim = Claim(
        job_id=args.job_id,
        company=args.company,
        title=args.title,
        apply_url=args.url,
        portal=args.portal,
        outcome=args.outcome,
        reason=args.reason,
        evidence_text=evidence,
        evidence_url=args.evidence_url,
        score=args.score,
        sponsorship_confidence=args.sponsorship_confidence,
    )
    try:
        path = append_claim(args.run, claim)
    except ClaimError as exc:
        print(f"claim refused: {exc}", file=sys.stderr)
        return 1
    print(f"claim recorded: {claim.outcome} {claim.job_id} -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
