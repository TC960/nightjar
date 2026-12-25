#!/bin/bash
# Nightly job discovery: crawl, classify, sponsorship screen, rank, tailor,
# refresh the tracker. Run by the orchestrator's discover phase, by the
# launchd template in deploy/launchd/, or by hand:  bash deploy/nightly.sh
#
# WHAT THIS DELIBERATELY DOES NOT DO: submit anything. Applying needs the
# browser through MCP, which a plain Python process cannot reach, and it is
# the part that stays gated (python -m jobbot.orchestrator run).
#
# Output: a ranked queue at data/personal_applications.jsonl and a log at
# out/logs/nightly-YYYY-MM-DD.log. The orchestrator reads that log, so keep
# the name. stdout is block-buffered while redirected, so a quiet log for a
# while is not a hang: a full crawl takes from under an hour to several.

set -uo pipefail

# The repo is wherever this script lives, one level up.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$ROOT/.venv/bin/python"
LOG_DIR="$ROOT/out/logs"
STAMP="$(date +%Y-%m-%d)"
LOG="$LOG_DIR/nightly-$STAMP.log"

mkdir -p "$LOG_DIR"
cd "$ROOT" || exit 1

{
  echo "=== nightly run $(date '+%Y-%m-%d %H:%M:%S') ==="

  # The interpreter matters. A python without `anthropic` makes ranking fail
  # soft and emit an unranked shortlist.
  if ! "$PY" -c "import anthropic" 2>/dev/null; then
    echo "FATAL: $PY cannot import anthropic. Ranking would degrade silently. Aborting."
    echo "Create the venv: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
    exit 1
  fi

  # Defaults for a personal run. An exported environment variable of the same
  # name overrides each one; a value in .env does not (it is loaded later and
  # never replaces a variable that is already set).
  #
  # GREENHOUSE_DISCOVER_BOARDS: crawl every Greenhouse board discovery has
  #   found, not only the curated list. Off by default upstream; on, it
  #   roughly doubles the candidate pool for a minute or so of crawling.
  # ATS_POSTED_WITHIN_DAYS: the public ATS APIs return only LIVE postings, so
  #   an old date_posted does not mean closed; internships posted months
  #   before their term were being thrown away at 30. Past ~180 days is where
  #   evergreen zombie listings pool, hence 90.
  # PERSONAL_MAX_APPLICATIONS_PER_RUN: how many candidates go to ranking. The
  #   cap bounds ranking cost, it is not a way to choose jobs: rows cut here
  #   are never scored, and could have been the best in the pool. Ranking runs
  #   on the Batch API, so a few thousand rows cost on the order of a dollar.
  # PERSONAL_TAILOR_TOP_N: how many top rows get a keyword-tailored resume
  #   (docs/ats-keywords.md); needs latexmk on PATH.
  GREENHOUSE_DISCOVER_BOARDS="${GREENHOUSE_DISCOVER_BOARDS:-1}" \
  ATS_POSTED_WITHIN_DAYS="${ATS_POSTED_WITHIN_DAYS:-90}" \
  PERSONAL_MAX_APPLICATIONS_PER_RUN="${PERSONAL_MAX_APPLICATIONS_PER_RUN:-3000}" \
  PERSONAL_TAILOR_TOP_N="${PERSONAL_TAILOR_TOP_N:-25}" \
  "$PY" -m jobbot.run_personal
  RC=$?

  if [ $RC -ne 0 ]; then
    echo "run_personal exited $RC — see above. The overwrite guard returns 1"
    echo "when a run produced no scores, which means ranking broke."
  fi

  "$PY" -m jobbot.tracker

  echo "--- queue summary ---"
  "$PY" - <<'INNER'
import json
try:
    rows = [json.loads(l) for l in open('data/personal_applications.jsonl')]
except Exception as e:
    print('could not read shortlist:', e); raise SystemExit
print(f'{len(rows)} queued')
for r in sorted(rows, key=lambda r: -(r.get('score') or 0))[:10]:
    print(f"  [{r.get('score')}] {r['company'][:24]:26} {r['title'][:44]}")
INNER

  echo "=== done $(date '+%H:%M:%S') ==="
} >> "$LOG" 2>&1
