"""Discovery entrypoint: discover -> classify -> policy filter -> rank -> JSONL.

Pulls jobs from every enabled source (`jobbot.ats_client` and the source
modules), classifies them (`jobbot.classifier`), keeps the countries, job
types and role domains the profile asks for (`region_of`), builds rows
(`jobbot.rows`), applies the applicant's policy (`jobbot.personal.filter_rows`:
sponsorship, role targeting, cap), ranks (`jobbot.ranker`) and writes
newline-delimited JSON to PERSONAL_OUTPUT_PATH: one job record per line, the
queue the apply phase reads.

Set DRY_RUN=1 (the existing jobbot.config flag) to run discovery + filtering
without writing the output file — useful for a dry smoke test.

Run: python -m jobbot.run_personal
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import (ats_client, ats_keywords, config, drop_review, early_career, extra_source,
               funding_source, personal,
               personal_config, portals, ranker, simplify_source, speedyapply_source, tailor,
               waas_source, workday_source, zshah_source)
from .classifier import classify, job_country
from .models import JOB_TYPE_INTERNSHIP, JOB_TYPE_NEWGRAD
from .rows import build_row, composite_key, url_key

# The names other modules (and older tests) know these by.
_build_row, _composite_key, _url_key = build_row, composite_key, url_key


def region_of(job: dict, classification) -> str | None:
    """The job's country ("US" / "UK"), or None to drop: the country gate
    every discovery path uses.

    classifier.job_country places the posting. The row is kept only when that
    country is one of the profile's (search.yml `countries`) and the job's
    type and role domain are both listed for it there; a country with no
    `role_domains` takes any domain. A profile without a US entry therefore
    drops every US job. jobbot.personal and the apply phase read the
    `country` this returns (sponsorship screen, form answers).
    """
    country = job_country(job.get("title", ""), job.get("location", ""))
    if country is None or country not in personal_config.countries():
        return None
    if classification.job_type not in personal_config.job_types(country):
        return None
    domains = personal_config.role_domains(country)
    if domains and classification.role_domain not in domains:
        return None
    return country


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _dedup(rows: list[dict]) -> list[dict]:
    """Drop rows that describe the same opening as one already kept.

    The same role surfaces twice whenever a company is reachable through more
    than one board, or lists one opening under several locations. Every
    duplicate is a second application to the same opening, which costs money
    to generate and looks careless to the recruiter who receives it.

    Four keys are applied, each catching what the others miss:

      * the composite key (company|title|city)
      * the apply-URL key, for exact cross-board mirrors
      * company|title, ignoring location
      * the portal-native job id (`portals.job_key`), added 2026-09-23 when
        speedyapply and zshah started returning the same openings as Simplify
        under different URL shapes

    The third is specific to applying rather than announcing. Companies
    routinely open one role as separate requisitions per office, each with its
    own URL and city -- three live keys for what is, to an applicant, a single
    job. A feed should list all three; an applicant should apply once.
    """
    seen: set[str] = set()
    kept: list[dict] = []
    for row in rows:
        company = row.get("company", "")
        title = row.get("title", "")
        keys = {
            composite_key(company, title, row.get("location", "")),
            url_key(row.get("apply_url", "")),
            # Portal-native id: catches the same opening under another
            # source's URL variant (Workday locale paths, Greenhouse's two
            # hosts, /apply suffixes), which the generic URL key misses.
            portals.job_key(row.get("apply_url", "")),
        }
        if company and title:
            keys.add(f"role::{company.strip().lower()}|{title.strip().lower()}")
        keys.discard("")
        if keys & seen:
            continue
        seen |= keys
        kept.append(row)
    return kept


def discover_rows() -> list[dict]:
    """Pull candidate jobs from every enabled source, classify them, keep the
    profile's countries / job types / role domains, and build deduplicated
    rows (jobbot.rows)."""
    jobs = ats_client.fetch_jobs()

    # Simplify is a broad index rather than a per-company crawl, so it surfaces
    # employers whose board slug we never had. Restricted to portals we have a
    # playbook for -- an agent cannot apply to a form it has no recipe for.
    if personal_config.PERSONAL_USE_SIMPLIFY:
        extra = simplify_source.fetch_jobs(known_portals_only=True)
        print(f"[simplify] {len(extra)} candidate row(s) from the Simplify index")
        # Merge into the freshness order instead of appending.
        #
        # ats_client.fetch_jobs returns its rows already sorted freshest-first,
        # and personal.filter_rows caps by taking the first N in list order. A
        # plain `jobs + extra` therefore parked every Simplify row BEHIND every
        # ATS row, at positions 320+, where a cap of 80 could never reach them
        # no matter how recent or how good they were. Simplify contributed 98
        # rows to the 2026-09-21 run and, as far as the cap was concerned,
        # none of them existed.
        #
        # Re-sorting on the same key the ATS client uses puts both sources in
        # one freshness order, so the cap selects on recency across all
        # sources rather than silently preferring one.
        jobs = jobs + extra

    # The other indexes, merged the same way and for the same reason. Each is
    # fail-soft by contract (returns [] on any error); the try/except is belt
    # and braces so a new source can never cost the night's discovery.
    for enabled, label, fetch in (
        (personal_config.PERSONAL_USE_SPEEDYAPPLY, "speedyapply", speedyapply_source.fetch_jobs),
        (personal_config.PERSONAL_USE_ZSHAH, "zshah", zshah_source.fetch_jobs),
        (personal_config.PERSONAL_USE_EXTRA, "extra", extra_source.fetch_jobs),
        (personal_config.PERSONAL_USE_WAAS, "waas", waas_source.fetch_jobs),
    ):
        if not enabled:
            continue
        try:
            more = fetch()
        except Exception as exc:
            print(f"[{label}] failed, skipped: {exc}", file=sys.stderr)
            more = []
        note = f" ({extra_source.last_dropped} non-applyable dropped)" if label == "extra" else ""
        if label == "waas" and waas_source.last_dropped:
            note = " (" + ", ".join(f"{v} {k}" for k, v in
                                    sorted(waas_source.last_dropped.items(),
                                           key=lambda kv: -kv[1])) + " dropped)"
        print(f"[{label}] {len(more)} candidate row(s){note}")
        jobs = jobs + more

    # Direct Workday crawl (jobbot/workday_source.py): the same postings the
    # community lists link to, but with the full description. Where both have
    # an opening, keep the direct row and drop the list's copy -- otherwise
    # _dedup keeps whichever sorts first, which may be the one with no text.
    if personal_config.PERSONAL_USE_WORKDAY:
        try:
            wd = workday_source.fetch_jobs()
        except Exception as exc:  # fetch_jobs never raises; belt and braces
            print(f"[workday] failed, skipped: {exc}", file=sys.stderr)
            wd = []
        print(f"[workday] {len(wd)} candidate row(s) crawled directly, with descriptions")
        if wd:
            direct = workday_source.direct_keys(wd)
            before = len(jobs)
            jobs = [j for j in jobs if not (workday_source.row_keys(j) & direct)]
            if before - len(jobs):
                print(f"[workday] {before - len(jobs)} community-list copy(ies) replaced by the direct row")
            jobs = jobs + wd

    # Startups that just raised money (jobbot/funding_source.py, SEC Form D via
    # $FUNDING_RADAR_DIR, optional). Boards the crawl above already fetched are not fetched
    # again; annotate() tags those rows, and rows from every other source at a
    # just-funded company, with the funding_* fields the apply ordering reads.
    if personal_config.PERSONAL_USE_FUNDING:
        try:
            fund = funding_source.fetch_jobs(crawled=funding_source.boards_in(jobs))
        except Exception as exc:  # fetch_jobs never raises; belt and braces
            print(f"[funding] failed, skipped: {exc}", file=sys.stderr)
            fund = []
        st = funding_source.last_stats
        print(f"[funding] {len(fund)} candidate row(s) from {st.get('boards', 0)} just-funded "
              f"board(s) ({st.get('eligible', 0)} eligible of {st.get('companies', 0)} companies "
              f"filed in {personal_config.FUNDING_DAYS}d, {st.get('already_crawled', 0)} already crawled)")
        jobs = jobs + fund
        tagged = funding_source.annotate(jobs)
        if tagged:
            print(f"[funding] {tagged} row(s) tagged as at a just-funded company")

    jobs.sort(key=lambda j: j.get("date_posted", "") or "", reverse=True)

    pulled_at = _utc_now_iso()
    rows: list[dict] = []
    for job in jobs:
        classification = classify(
            job.get("title", ""),
            job.get("description", ""),
            job.get("company", ""),
            job.get("commitment", ""),
        )
        unlabeled = False
        if classification is None and personal_config.PERSONAL_ADMIT_UNLABELED:
            # Startups rarely say "new grad" in a title. See jobbot/early_career.py.
            classification = early_career.admit(job)
            unlabeled = classification is not None
        if classification is None:
            continue
        country = region_of(job, classification)
        if country is None:
            continue
        row = build_row(job, classification, pulled_at)
        row["country"] = country
        if unlabeled:
            row["unlabeled_level"] = True
        # build_row projects onto models.COLUMNS, which has no description.
        # Ranking needs it: without it the model cannot tell which cycle a
        # posting is for and guesses.
        row["description"] = job.get("description", "") or ""
        if job.get("description_source"):
            row["description_source"] = job["description_source"]
        # Just-funded company (jobbot/funding_source.py): kept on the row for
        # the apply ordering bonus.
        for k in funding_source.FUNDING_FIELDS:
            if job.get(k) not in (None, ""):
                row[k] = job[k]
        rows.append(row)

    deduped = _dedup(rows)
    dropped = len(rows) - len(deduped)
    if dropped:
        print(f"[run_personal] dropped {dropped} duplicate row(s)", file=sys.stderr)
    return deduped


def _to_record(row: dict) -> dict:
    """Project a filtered/scored/enriched row down to what later application
    stages need: identity, apply target, classification, sponsorship
    verdict, and LLM ranking score."""
    return {
        "job_id": row.get("job_id", ""),
        "title": row.get("title", ""),
        "company": row.get("company", ""),
        "apply_url": row.get("apply_url", ""),
        # Which playbook the applying agent reads, and which browser tab it
        # works in -- one tab per portal so the applicant can find and take over
        # a stalled application. See docs/playbooks/overnight-agent.md.
        "portal": portals.portal_of(row.get("apply_url", "")),
        "location": row.get("location", ""),
        # "US" or "UK" (region_of). The form is answered with that country's
        # work authorization (apply.application_profile -> work_country).
        "country": row.get("country") or job_country(row.get("title", ""), row.get("location", "")) or "US",
        "role_domain": row.get("role_domain", ""),
        "job_type": row.get("job_type", ""),
        # True when the title carried no new-grad/intern keyword and the row
        # was admitted by jobbot/early_career.py; the ranker and the brief
        # treat it as "level not stated".
        "unlabeled_level": bool(row.get("unlabeled_level")),
        "sponsorship_decision": row.get("sponsorship_decision", ""),
        "sponsorship_confidence": row.get("sponsorship_confidence", ""),
        "sponsorship_reason": row.get("sponsorship_reason", ""),
        "date_posted": row.get("date_posted", ""),
        "source": row.get("source", ""),
        "score": row.get("score", 0),
        "score_reason": row.get("score_reason", ""),
        "score_confidence": row.get("score_confidence", ""),
        "description_source": row.get("description_source", ""),
        # Put back by the dropped-job reviewer (jobbot/drop_review.py): the
        # ranker scored it `original_score`, the reviewer `score`.
        **({"rescued_by_review": True, "original_score": row.get("original_score"),
            "review_reason": row.get("review_reason", "")}
           if row.get("rescued_by_review") else {}),
        "resume_pdf": row.get("resume_pdf", ""),
        "resume_variant": row.get("resume_variant", ""),
        "tailor_notes": row.get("tailor_notes", ""),
        # Filed an SEC Form D in the last FUNDING_DAYS days (funding-radar):
        # apply._priority adds FUNDING_BONUS.
        **{k: row[k] for k in funding_source.FUNDING_FIELDS if row.get(k) not in (None, "")},
    }


def write_jsonl(records: list[dict], path: str) -> int:
    out_path = Path(path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for record in records:
            f.write(json.dumps(record))
            f.write("\n")
    return len(records)


def _already_applied_keys() -> set[str]:
    """Identifiers for everything already submitted, from the sent ledger.

    Without this the pipeline re-surfaces the same roles every run, which
    matters once it runs unattended: a nightly job would otherwise spend its
    whole budget re-ranking jobs already applied to, and an agent reading the
    shortlist would apply to them twice. Two applications to one opening is
    worse than none.

    Keys are deliberately redundant because the same posting arrives with
    different spellings across boards ("DataCo" vs "Dataco", "Acme Platform
    Inc" vs "Acme Platform").
    """
    keys: set[str] = set()
    try:
        ledger = Path(__file__).resolve().parent.parent / "out" / "applications" / "sent.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
    except Exception:
        return keys
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except Exception:
            continue
        company = (row.get("company") or "").strip().lower()
        title = (row.get("title") or "").strip().lower()
        if company:
            keys.add(f"co::{company}")
        if company and title:
            keys.add(f"role::{company}|{title}")
        url = (row.get("apply_url") or "").strip().lower()
        if url:
            keys.add(f"url::{url}")
        jid = (row.get("job_id") or "").strip().lower()
        if jid:
            keys.add(f"jid::{jid}")
        jk = portals.job_key(row.get("apply_url") or "")
        if jk:
            keys.add(f"jk::{jk}")
    return keys


#: The application profile (search.yml application_profiles) each job type
#: is applied with.
PROFILE_OF_JOB_TYPE = {JOB_TYPE_INTERNSHIP: "internship", JOB_TYPE_NEWGRAD: "full_time"}


def drop_unapplied_profiles(rows: list[dict]) -> list[dict]:
    """Drop rows of a job type that is never applied to, before the ranking cap.

    personal_config.APPLY_PROFILES (search.yml apply_profiles) says which
    application profiles the apply phase takes: without "internship",
    internship rows are dropped here; without "full_time", new-grad rows. A
    cap of a few thousand rows taken by recency otherwise fills up with rows
    no worker will ever take, and cuts ones it would. Rows with no job type
    are kept.
    """
    wanted = set(personal_config.APPLY_PROFILES)
    kept = [r for r in rows
            if PROFILE_OF_JOB_TYPE.get((r.get("job_type") or "").lower(), "") in wanted
            or (r.get("job_type") or "").lower() not in PROFILE_OF_JOB_TYPE]
    if len(kept) != len(rows):
        print(f"[run_personal] dropped {len(rows) - len(kept)} row(s) of a profile not in "
              f"apply_profiles {sorted(wanted)}")
    return kept


def _drop_already_applied(rows: list[dict]) -> list[dict]:
    """Remove rows matching anything in the sent ledger."""
    applied = _already_applied_keys()
    if not applied:
        return rows
    kept = []
    for row in rows:
        company = (row.get("company") or "").strip().lower()
        title = (row.get("title") or "").strip().lower()
        url = (row.get("apply_url") or "").strip().lower()
        jid = (row.get("job_id") or "").strip().lower()
        candidates = {f"role::{company}|{title}", f"url::{url}", f"jid::{jid}"}
        jk = portals.job_key(row.get("apply_url") or "")
        if jk:
            # The same opening reached through another source's URL variant.
            candidates.add(f"jk::{jk}")
        # company-level match only when the title also looks like the same role
        if f"co::{company}" in applied and f"role::{company}|{title}" in applied:
            continue
        if candidates & applied:
            continue
        kept.append(row)
    return kept


def _existing_ranked_count(path: str) -> int:
    """How many scored rows the current output file already holds."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except Exception:
        return 0
    n = 0
    for line in lines:
        if not line.strip():
            continue
        try:
            if json.loads(line).get("score"):
                n += 1
        except Exception:
            continue
    return n


#: Every row the ranker saw this run, kept or dropped, with its score and the
#: model's reason, so the jobs scored under the threshold can be looked at
#: (the queue file carries only what was kept, and no description).
SCORE_AUDIT = Path(__file__).resolve().parent.parent / "data" / "ranked_all.jsonl"


def _write_score_audit(scored: list[dict]) -> None:
    """Overwrite data/ranked_all.jsonl with this run's scores. Never raises."""
    try:
        at = _utc_now_iso()
        lines = []
        for r in scored:
            lines.append(json.dumps({
                "job_id": r.get("job_id", ""), "company": r.get("company", ""),
                "title": r.get("title", ""), "apply_url": r.get("apply_url", ""),
                "job_type": r.get("job_type", ""), "source": r.get("source", ""),
                "score": r.get("score"), "reason": r.get("score_reason", ""),
                "confidence": r.get("score_confidence", ""),
                "had_description": bool((r.get("description") or "").strip()),
                "description_source": r.get("description_source", ""),
                # The dropped-job reviewer (jobbot/drop_review.py), when it ran.
                **{k: r[k] for k in ("review_verdict", "review_score", "review_reason",
                                     "rescued_by_review", "original_score", "rescue_capped")
                   if k in r},
                "kept": ("score" not in r) or r["score"] >= personal_config.SCORE_THRESHOLD,
                "ranked_at": at,
            }))
        SCORE_AUDIT.parent.mkdir(parents=True, exist_ok=True)
        tmp = SCORE_AUDIT.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        tmp.replace(SCORE_AUDIT)
        print(f"[run_personal] wrote {len(lines)} score(s) to {SCORE_AUDIT.name} (kept and dropped)")
    except Exception as exc:
        print(f"[run_personal] could not write score audit: {exc}", file=sys.stderr)


def run() -> int:
    print("[run_personal] discovering jobs via ATS APIs...")
    rows = discover_rows()
    print(f"[run_personal] {len(rows)} candidate row(s) after classify + country filter")

    # Drop anything already submitted BEFORE the policy cap, otherwise the cap
    # gets spent on roles that are already in flight.
    fresh = _drop_already_applied(rows)
    dropped = len(rows) - len(fresh)
    if dropped:
        print(f"[run_personal] dropped {dropped} row(s) already in the sent ledger")

    fresh = drop_unapplied_profiles(fresh)

    kept = personal.filter_rows(fresh)
    if personal.last_drop_counts:
        detail = ", ".join(f"{k}: {v}" for k, v in sorted(personal.last_drop_counts.items()))
        print(f"[run_personal] policy drops -- {detail}")
    print(
        f"[run_personal] {len(kept)} row(s) kept after personal policy "
        f"(cap={personal_config.MAX_APPLICATIONS_PER_RUN})"
    )

    # Scrape, then rank. Simplify / SpeedyApply / zshah rows arrive without a
    # description, and a title-only score dropped good roles (2026-09-27).
    # Greenhouse / Ashby / Lever postings come from the public boards and
    # Workday ones from Workday's public API (jobbot/workday_source.py); only a
    # posting that cannot be fetched is scored on the neutral prior. Fetched
    # descriptions also reach the description store below, for ATS keywords.
    ranker.fill_descriptions(kept)
    scored = ranker.score_jobs(kept)
    # A second look at what the ranker dropped (jobbot/drop_review.py). Only
    # ever adds rows back; fails soft to the ranker's own scores.
    scored = drop_review.review_dropped(scored)
    _write_score_audit(scored)
    n_dropped = drop_review.store_dropped(scored)
    if n_dropped:
        print(f"[run_personal] {n_dropped} dropped job(s) stored with descriptions "
              f"in {drop_review.DROPPED_PATH.name}")

    # Rows without a 'score' key mean ranking was unavailable for this run
    # (see jobbot/ranker.py) — never drop those on the threshold; only rows
    # that were actually scored and fell short are dropped.
    ranked = [r for r in scored if "score" not in r or r["score"] >= personal_config.SCORE_THRESHOLD]
    cap = personal_config.MAX_APPLICATIONS_PER_RUN
    top = ranked[:cap] if cap > 0 else ranked
    print(
        f"[run_personal] {len(top)} row(s) after ranking + score threshold "
        f"(>={personal_config.SCORE_THRESHOLD}, cap={cap})"
    )

    tailor_n = personal_config.PERSONAL_TAILOR_TOP_N
    if personal_config.PERSONAL_TAILORING_ENABLED and tailor_n > 0 and top:
        to_tailor = top[:tailor_n]
        tailored = tailor.tailor_batch(to_tailor)
        if len(tailored) == len(to_tailor):
            top = tailored + top[tailor_n:]
        else:
            # tailor_batch() is documented to never raise and to always
            # return one row per input row, but the merge below assumes
            # positional alignment -- if that contract is ever violated,
            # fall back to the untailored rows rather than corrupt the list.
            print(
                f"[run_personal] tailor_batch returned {len(tailored)} row(s), "
                f"expected {len(to_tailor)} — skipping tailoring merge",
                file=sys.stderr,
            )
        print(f"[run_personal] tailored top {len(to_tailor)} row(s)")

    records = [_to_record(r) for r in top]

    if config.DRY_RUN:
        print(f"[run_personal] DRY_RUN enabled — not writing {personal_config.OUTPUT_PATH}")
        return 0

    # The job descriptions, for ATS keyword tailoring at apply time
    # (docs/ats-keywords.md). Stored beside the queue, not in it, for every row
    # that passed policy -- so a night whose ranking fails and keeps the old
    # queue still has descriptions for it.
    try:
        n_desc = ats_keywords.store_descriptions(kept)
        print(f"[run_personal] description store: {n_desc} job(s)")
    except Exception as exc:  # never let this cost the queue write
        print(f"[run_personal] could not store descriptions: {exc}", file=sys.stderr)

    # A degraded run must never clobber a good shortlist.
    #
    # Measured 2026-09-20: `anthropic` was missing from the interpreter, so
    # ranker.score_jobs() and tailor both failed soft and returned rows
    # unchanged. The run then wrote 25 unscored rows straight over a 76-row
    # ranked shortlist. Failing soft is right for one stage; combining it with
    # an unconditional overwrite is what destroyed the data.
    #
    # So: if nothing in this run carries a score but the existing file does,
    # divert to a sidecar and leave the good file alone.
    scored_now = sum(1 for r in records if r.get("score"))
    scored_before = _existing_ranked_count(personal_config.OUTPUT_PATH)
    if records and scored_now == 0 and scored_before > 0:
        sidecar = f"{personal_config.OUTPUT_PATH}.unranked"
        n = write_jsonl(records, sidecar)
        print(
            f"[run_personal] REFUSING to overwrite {personal_config.OUTPUT_PATH}: "
            f"this run produced {len(records)} row(s) with no scores, but the existing "
            f"file holds {scored_before} ranked row(s). Wrote {n} row(s) to {sidecar} "
            f"instead. Ranking probably failed — check for an import error above.",
            file=sys.stderr,
        )
        return 1

    n = write_jsonl(records, personal_config.OUTPUT_PATH)
    print(f"[run_personal] wrote {n} record(s) to {personal_config.OUTPUT_PATH}")
    return 0


def main() -> None:
    if config.DRY_RUN:
        print("[run_personal] DRY_RUN enabled — no file writes")
    sys.exit(run())


if __name__ == "__main__":
    main()
