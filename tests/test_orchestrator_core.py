"""Orchestrator core: lock, invariants, discover classification, runner, brief.

Every path in contracts is redirected into a temp dir, and the profile is a
temp copy of the fictional example (profile.example/) whose resume PDFs
exist, so nothing here touches the real ledgers, queue or profile.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from jobbot import profile
from jobbot.orchestrator import contracts as C
from jobbot.orchestrator import invariants, lock, runner
from jobbot.orchestrator.phases import brief, discover

_PATHS = ("ROOT", "OUT", "RUNS", "QUEUE", "SENT", "ATTEMPTS", "NEEDS_REVIEW", "LOCK")

#: Base resume sizes in the temp profile. Different sizes, so a message can
#: name both ends of a change.
FULL_TIME_BYTES = 4_000
INTERN_BYTES = 3_000


def _pdf(path: Path, size: int, fill: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    head = b"%PDF-1.4\n"
    path.write_bytes(head + fill * (size - len(head)))


def make_profile(root: Path) -> Path:
    """A copy of profile.example/ under `root`, with its resume_pdf paths
    pointed (absolutely) at PDFs that exist."""
    dst = root / "profile"
    shutil.copytree(profile.EXAMPLE_DIR, dst)
    search = yaml.safe_load((dst / "search.yml").read_text())
    for name, spec in search["application_profiles"].items():
        spec["resume_pdf"] = str(dst / "resumes" / Path(spec["resume_pdf"]).name)
    (dst / "search.yml").write_text(yaml.safe_dump(search, sort_keys=False))
    return dst


class _TmpPaths(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self._orig = {k: getattr(C, k) for k in _PATHS}
        C.ROOT = self.tmp
        C.OUT = self.tmp / "out"
        C.RUNS = C.OUT / "runs"
        C.QUEUE = self.tmp / "data" / "personal_applications.jsonl"
        C.SENT = C.OUT / "applications" / "sent.jsonl"
        C.ATTEMPTS = C.OUT / "applications" / "attempts.jsonl"
        C.NEEDS_REVIEW = self.tmp / "needs-review"
        C.LOCK = C.OUT / ".overnight.lock"
        for p in (C.QUEUE, C.SENT):
            p.parent.mkdir(parents=True, exist_ok=True)
        self.profile_dir = make_profile(self.tmp)
        env = patch.dict(os.environ, {"PROFILE_DIR": str(self.profile_dir)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(profile.reload)
        profile.reload()
        self.resume = Path(profile.application_profile("full_time")["resume_pdf"])
        self.intern = Path(profile.application_profile("internship")["resume_pdf"])
        _pdf(self.resume, FULL_TIME_BYTES)
        _pdf(self.intern, INTERN_BYTES, b"i")

    def tearDown(self):
        for k, v in self._orig.items():
            setattr(C, k, v)


class TestLock(_TmpPaths):
    def test_acquire_release(self):
        self.assertIsNone(lock.acquire("r1"))
        self.assertTrue(lock.held_by("r1"))
        self.assertIn("another run holds the lock", lock.acquire("r2"))
        lock.release("r1")
        self.assertFalse(C.LOCK.exists())

    def test_stale_lock_is_reported_not_deleted(self):
        C.LOCK.mkdir(parents=True)
        (C.LOCK / "holder.json").write_text(json.dumps({"pid": 999_999_9, "started_at": "x"}))
        err = lock.acquire("r1")
        self.assertIn("stale lock", err)
        self.assertTrue(C.LOCK.exists())

    def test_bare_mkdir_lock_from_a_shell_driver_blocks(self):
        C.LOCK.mkdir(parents=True)
        self.assertIsNotNone(lock.acquire("r1"))

    def test_release_ignores_foreign_lock(self):
        C.LOCK.mkdir(parents=True)
        lock.release("r1")
        self.assertTrue(C.LOCK.exists())


class TestInvariants(_TmpPaths):
    def test_clean(self):
        base = invariants.baseline()
        self.assertEqual(invariants.check(base, "r", after="apply"), [])

    def test_lost_sent_row(self):
        C.SENT.write_text(json.dumps({"job_id": "a", "submitted_at": "t1"}) + "\n"
                          + json.dumps({"job_id": "b", "submitted_at": "t2"}) + "\n")
        base = invariants.baseline()
        C.SENT.write_text(json.dumps({"job_id": "b", "submitted_at": "t2", "notified": True}) + "\n")
        v = invariants.check(base, "r", after="notify")
        self.assertTrue(any("lost 1 row" in x for x in v), v)

    def test_notified_flip_is_fine(self):
        C.SENT.write_text(json.dumps({"job_id": "a", "submitted_at": "t1", "notified": False}) + "\n")
        base = invariants.baseline()
        C.SENT.write_text(json.dumps({"job_id": "a", "submitted_at": "t1", "notified": True}) + "\n")
        self.assertEqual(invariants.check(base, "r", after="notify"), [])

    def test_resume_size_change(self):
        base = invariants.baseline()
        self.resume.write_bytes(b"x" * 100)
        v = invariants.check(base, "r", after="apply")
        self.assertTrue(any("profile/resumes/resume.pdf changed during the run (4,000 → 100 bytes" in x
                            for x in v), v)

    def test_intern_resume_missing(self):
        base = invariants.baseline()
        self.intern.unlink()
        v = invariants.check(base, "r", after="apply")
        self.assertTrue(any("resume-intern.pdf is missing" in x for x in v), v)

    def test_same_size_different_bytes_is_caught(self):
        # Same byte count, different file: only the hash can see it.
        base = invariants.baseline()
        _pdf(self.intern, INTERN_BYTES, b"j")
        v = invariants.check(base, "r", after="apply")
        self.assertTrue(any("resume-intern.pdf changed during the run (same size" in x for x in v), v)

    def test_identical_rebuild_is_not_a_violation(self):
        # Same bytes, new mtime.
        base = invariants.baseline()
        self.resume.write_bytes(self.resume.read_bytes())
        st = self.resume.stat()
        os.utime(self.resume, (st.st_atime + 3600, st.st_mtime + 3600))
        self.assertEqual(invariants.check(base, "r", after="discover"), [])

    def test_mid_run_rewrite_is_named_as_one(self):
        base = invariants.baseline()
        _pdf(self.resume, 4_008, b"y")
        v = invariants.check(base, "r", after="discover")
        self.assertEqual(len(v), 1, v)
        self.assertRegex(v[0], r"^profile/resumes/resume\.pdf changed during the run \(4,000 → 4,008 bytes, "
                               r"rewritten \d\d:\d\d:\d\d\) — something rewrote a base resume mid-run$")

    def test_missing_base_names_its_run_start_size(self):
        base = invariants.baseline()
        self.resume.unlink()
        v = invariants.check(base, "r", after="apply")
        self.assertIn("profile/resumes/resume.pdf is missing (4,000 bytes at run start)", v)

    def test_missing_then_and_now_is_no_change(self):
        # Whether a run may go without a resume was preflight's call.
        self.intern.unlink()
        base = invariants.baseline()
        self.assertEqual(invariants.check(base, "r", after="apply"), [])

    def test_a_base_appearing_mid_run_is_caught(self):
        self.intern.unlink()
        base = invariants.baseline()
        _pdf(self.intern, INTERN_BYTES)
        v = invariants.check(base, "r", after="apply")
        self.assertTrue(any("resume-intern.pdf appeared during the run" in x for x in v), v)

    def test_empty_baseline_skips_the_base_check(self):
        # Baseline() with no snapshot (tests elsewhere build one bare) has
        # nothing to compare against; the files themselves are preflight's job.
        self.resume.unlink()
        self.assertEqual(invariants.check(invariants.Baseline(), "r", after="apply"), [])

    def test_size_violations_alias_is_kept(self):
        self.assertIs(invariants._size_violations, invariants.base_resume_violations)

    def test_bases_are_the_apply_profiles_resumes(self):
        self.assertEqual(set(invariants._base_files()), {self.resume, self.intern})

    def test_base_resume_violations_clean(self):
        self.assertEqual(invariants.base_resume_violations(), [])

    def test_base_resume_violations_missing_and_not_a_pdf(self):
        self.resume.unlink()
        self.intern.write_text("not a pdf")
        v = invariants.base_resume_violations()
        self.assertTrue(any(x.startswith("profile/resumes/resume.pdf is missing (resume_pdf of "
                                         "application profile full_time)") for x in v), v)
        self.assertTrue(any("resume-intern.pdf is not a PDF" in x for x in v), v)

    def test_profile_without_a_resume_is_named(self):
        with patch.object(profile, "application_profiles",
                          return_value={"full_time": {"expected_graduation": "May 2027"}}), \
                patch.object(profile, "apply_profiles", return_value=["full_time"]):
            v = invariants.base_resume_violations()
        self.assertEqual(len(v), 1, v)
        self.assertIn("application_profiles.full_time has no resume_pdf", v[0])

    # The ledger once gained a row while a run's apply phase was skipped:
    # another session applying without the lock. Worth telling the operator;
    # not a reason to throw the night away.

    def _sent(self, *rows):
        C.SENT.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def _verified(self, run_id, job_id, verdict="verified"):
        path = C.run_dir(run_id) / "verified.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps({"job_id": job_id, "company": "X", "verdict": verdict}) + "\n")

    def test_outside_sent_row_warns_and_is_not_a_violation(self):
        old = {"job_id": "a", "company": "A", "submitted_at": "2026-09-24T10:00:00"}
        self._sent(old)
        base = invariants.baseline()
        other = {"job_id": "ext-1", "company": "Initech", "title": "SWE",
                 "submitted_at": "2026-09-25T21:59:16"}
        self._sent(old, other)
        self.assertEqual(invariants.check(base, "r", after="discover"), [])
        w = invariants.outside_writes(base, "r")
        self.assertEqual(len(w), 1, w)
        self.assertIn("sent.jsonl gained 1 row(s) from outside this run: Initech", w[0])
        self.assertIn("21:59:16", w[0])
        self.assertIn("another session may be applying without the lock", w[0])

    def test_rows_this_runs_verify_wrote_are_not_outside(self):
        base = invariants.baseline()
        self._verified("r", "j1")
        self._sent({"job_id": "j1", "company": "J", "submitted_at": "2026-09-25T23:00:00"})
        self.assertEqual(invariants.outside_writes(base, "r"), [])

    def test_unverified_claim_does_not_excuse_a_ledger_row(self):
        base = invariants.baseline()
        self._verified("r", "j1", verdict="unverified")
        self._sent({"job_id": "j1", "company": "J", "submitted_at": "2026-09-25T23:00:00"})
        self.assertEqual(len(invariants.outside_writes(base, "r")), 1)

    def test_another_runs_verified_rows_are_still_outside(self):
        base = invariants.baseline()
        self._verified("other-run", "j1")
        self._sent({"job_id": "j1", "company": "J", "submitted_at": "2026-09-25T23:00:00"})
        self.assertEqual(len(invariants.outside_writes(base, "r")), 1)

    def test_outside_row_is_reported_once(self):
        base = invariants.baseline()
        self._sent({"job_id": "s", "company": "Initech", "submitted_at": "t"})
        self.assertEqual(len(invariants.outside_writes(base, "r")), 1)
        self.assertEqual(invariants.outside_writes(base, "r"), [])
        self._sent({"job_id": "s", "company": "Initech", "submitted_at": "t"},
                   {"job_id": "u", "company": "Other", "submitted_at": "t2"})
        w = invariants.outside_writes(base, "r")
        self.assertEqual(len(w), 1, w)
        self.assertIn("gained 1 row(s) from outside this run: Other", w[0])

    def test_notified_flip_is_not_an_outside_write(self):
        self._sent({"job_id": "a", "company": "A", "submitted_at": "t", "notified": False})
        base = invariants.baseline()
        self._sent({"job_id": "a", "company": "A", "submitted_at": "t", "notified": True})
        self.assertEqual(invariants.outside_writes(base, "r"), [])

    def test_queue_rewritten_during_apply(self):
        C.QUEUE.write_text('{"a":1}\n')
        base = invariants.baseline()
        invariants.check(base, "r", after="discover")
        C.QUEUE.write_text('{"a":2}\n')
        v = invariants.check(base, "r", after="apply")
        self.assertTrue(any("queue file changed" in x for x in v), v)

    def test_job_submitted_twice(self):
        C.ATTEMPTS.write_text("\n".join(json.dumps({"job_id": "x", "outcome": "submitted"}) for _ in range(2)) + "\n")
        C.SENT.write_text("\n".join(json.dumps({"job_id": "x", "submitted_at": f"t{i}"}) for i in range(2)) + "\n")
        v = invariants.check(invariants.baseline(), "r", after="apply")
        self.assertTrue(any("submitted twice" in x for x in v), v)

    def test_one_submission_logged_twice_is_not_a_violation(self):
        # The worker's row, then the verifier's email confirmation, for one
        # ledger row. An attempts-only check once blocked every run for 13 days.
        C.ATTEMPTS.write_text("\n".join(json.dumps(r) for r in (
            {"job_id": "x", "outcome": "submitted", "reason": ""},
            {"job_id": "x", "outcome": "submitted", "reason": "verified by email: 1a16"})) + "\n")
        C.SENT.write_text(json.dumps({"job_id": "x", "submitted_at": "t"}) + "\n")
        v = invariants.check(invariants.baseline(), "r", after="discover")
        self.assertFalse(any("twice" in x for x in v), v)


class TestDiscoverClassify(unittest.TestCase):
    def test_refusing_is_degraded_not_failed(self):
        rows = [{"score": 90}] * 149
        status, note = discover.classify("h", "h", rows, "... REFUSING to overwrite data/...")
        self.assertEqual(status, "degraded")
        self.assertIn("149", note)

    def test_rewritten_ranked_is_ok(self):
        self.assertEqual(discover.classify("a", "b", [{"score": 80}], "")[0], "ok")

    def test_empty_or_missing_fails(self):
        self.assertEqual(discover.classify("a", "b", [], "")[0], "failed")
        self.assertEqual(discover.classify("a", "b", None, "")[0], "failed")

    def test_traceback_with_queue_still_applies(self):
        self.assertEqual(discover.classify("a", "a", [{"score": 1}], "Traceback ...")[0], "degraded")


def _fake(status):
    async def run(ctx):
        return C.PhaseResult(phase="x", status=status)
    return types.SimpleNamespace(run=run)


class TestRunner(_TmpPaths):
    def _run(self, fakes, mode="clean"):
        order = []

        def load(name):
            if name not in fakes:
                return None
            mod = fakes[name]

            async def run(ctx, _m=mod, _n=name):
                order.append(_n)
                r = await _m.run(ctx)
                r.phase = _n
                return r
            return types.SimpleNamespace(run=run)

        ctx = C.RunContext(run_id="r1", mode=mode)
        with patch.object(runner, "_load", side_effect=load), \
             patch("jobbot.orchestrator.phases.brief.render", return_value="brief"):
            status = asyncio.run(runner.run(ctx))
        return status, order, ctx

    def test_failed_phase_blocks_rest_but_brief_runs(self):
        status, order, ctx = self._run({"preflight": _fake("ok"), "discover": _fake("failed"),
                                        "apply": _fake("ok")})
        self.assertEqual(status, "failed")
        self.assertEqual(order, ["preflight", "discover"])
        self.assertEqual(ctx.results[-1].phase, "brief")
        self.assertFalse(C.LOCK.exists())

    def test_failed_alert_quotes_the_note_that_explains_it(self):
        # Every apply worker once lost DNS, and the alert quoted the first
        # note -- "do-not-apply list removed 1 job".
        async def apply_fails(ctx):
            return C.PhaseResult(phase="apply", status="failed", notes=[
                "do-not-apply list removed 1 queued job(s)",
                "worker ashby ended with an error: API Error: Can't reach the API server (ENOTFOUND)"])
        self._run({"preflight": _fake("ok"), "apply": types.SimpleNamespace(run=apply_fails)})
        alerts = self._manifest()["alerts"]
        self.assertTrue(any(a.startswith("apply failed: worker ashby ended with an error") for a in alerts), alerts)

    def test_failed_alert_falls_back_to_the_first_note(self):
        async def fails(ctx):
            return C.PhaseResult(phase="apply", status="failed", notes=["only note", "second"])
        self._run({"preflight": _fake("ok"), "apply": types.SimpleNamespace(run=fails)})
        self.assertIn("apply failed: only note", self._manifest()["alerts"])

    def test_degraded_continues(self):
        status, order, _ = self._run({p: _fake("degraded" if p == "discover" else "ok")
                                      for p in runner.PHASES})
        self.assertEqual(status, "degraded")
        self.assertEqual(order, list(runner.PHASES))

    def test_prepare_skips_notify(self):
        _, order, _ = self._run({p: _fake("ok") for p in runner.PHASES}, mode="prepare")
        self.assertNotIn("notify", order)

    def test_missing_module_is_skipped(self):
        status, order, ctx = self._run({"preflight": _fake("ok")})
        self.assertEqual(status, "ok")
        self.assertTrue(any(r.phase == "apply" and r.status == "skipped" for r in ctx.results))

    def test_locked_run_does_not_start(self):
        C.LOCK.mkdir(parents=True)
        status, order, _ = self._run({"preflight": _fake("ok")})
        self.assertEqual(status, "locked")
        self.assertEqual(order, [])
        self.assertTrue(C.LOCK.exists())

    def test_invariant_violation_fails_run(self):
        C.SENT.write_text(json.dumps({"job_id": "a", "submitted_at": "t"}) + "\n")

        async def wipe(ctx):
            C.SENT.write_text("")
            return C.PhaseResult(phase="apply", status="ok")
        status, order, _ = self._run({"preflight": _fake("ok"), "discover": _fake("ok"),
                                      "apply": types.SimpleNamespace(run=wipe), "verify": _fake("ok")})
        self.assertEqual(status, "failed")
        self.assertNotIn("verify", order)

    def _manifest(self):
        return json.loads((C.run_dir("r1") / "manifest.json").read_text())

    def test_base_snapshot_is_taken_after_preflight(self):
        # Whatever preflight passed is what later phases are held to.
        async def rebuilt_before_preflight_passed(ctx):
            _pdf(self.resume, FULL_TIME_BYTES, b"p")
            return C.PhaseResult(phase="preflight", status="ok")
        status, order, _ = self._run({"preflight": types.SimpleNamespace(run=rebuilt_before_preflight_passed),
                                      "discover": _fake("ok"), "apply": _fake("ok")})
        self.assertEqual(status, "ok", self._manifest()["alerts"])
        self.assertIn("apply", order)

    def test_base_rewritten_mid_run_fails_with_the_right_diagnosis(self):
        async def rebuild(ctx):
            _pdf(self.resume, 4_008, b"y")
            return C.PhaseResult(phase="discover", status="ok")
        status, order, _ = self._run({"preflight": _fake("ok"),
                                      "discover": types.SimpleNamespace(run=rebuild), "apply": _fake("ok")})
        self.assertEqual(status, "failed")
        self.assertNotIn("apply", order)
        alerts = self._manifest()["alerts"]
        self.assertTrue(any(a.startswith("INVARIANT after discover: profile/resumes/resume.pdf changed "
                                         "during the run (4,000 → 4,008 bytes") for a in alerts), alerts)

    def test_outside_sent_row_warns_without_failing_the_run(self):
        async def outside_session(ctx):
            with C.SENT.open("a") as f:
                f.write(json.dumps({"job_id": "ext-1", "company": "Initech",
                                    "submitted_at": "2026-09-25T21:59:16"}) + "\n")
            return C.PhaseResult(phase="discover", status="ok")
        status, order, _ = self._run({"preflight": _fake("ok"),
                                      "discover": types.SimpleNamespace(run=outside_session),
                                      "apply": _fake("ok"), "verify": _fake("ok"), "notify": _fake("ok")})
        self.assertEqual(status, "ok")
        self.assertIn("notify", order)
        alerts = self._manifest()["alerts"]
        warn = [a for a in alerts if "from outside this run" in a]
        self.assertEqual(len(warn), 1, alerts)  # reported once, not after every phase
        self.assertTrue(warn[0].startswith("WARNING after discover (not blocking): sent.jsonl gained 1 row(s)"),
                        warn[0])
        self.assertFalse(any(a.startswith("INVARIANT") for a in alerts), alerts)
        self.assertEqual(brief.ALERTS, alerts)

    def test_this_runs_verified_rows_do_not_warn(self):
        async def verify(ctx):
            path = C.run_dir(ctx.run_id) / "verified.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"job_id": "j1", "company": "J", "verdict": "verified"}) + "\n")
            with C.SENT.open("a") as f:
                f.write(json.dumps({"job_id": "j1", "company": "J", "submitted_at": "x"}) + "\n")
            return C.PhaseResult(phase="verify", status="ok")
        status, _, _ = self._run({"preflight": _fake("ok"), "discover": _fake("ok"), "apply": _fake("ok"),
                                  "verify": types.SimpleNamespace(run=verify), "notify": _fake("ok")})
        self.assertEqual(status, "ok")
        self.assertEqual(self._manifest()["alerts"], [])


class TestPreflightProfile(_TmpPaths):
    """Preflight needs a complete profile, and never submits for the example."""

    def checks(self, mode="clean", profile_dir=None):
        from jobbot.orchestrator.phases import preflight

        env = {"ANTHROPIC_API_KEY": "sk-test"}
        if profile_dir is not None:
            env["PROFILE_DIR"] = str(profile_dir)
        log: list[str] = []
        with patch.object(preflight, "browseros_reachable", return_value=None), \
                patch.object(preflight, "browseros_usable", return_value=None), \
                patch.object(preflight.lock, "held_by", return_value=True), \
                patch.dict(os.environ, env):
            problems = preflight.checks(C.RunContext("r", mode=mode), log)
        return problems, log

    def test_a_complete_real_profile_passes(self):
        self.assertFalse(profile.is_example())
        self.assertEqual(self.checks(), ([], []))

    def test_a_missing_resume_fails_a_real_profile(self):
        self.resume.unlink()
        problems, _ = self.checks()
        self.assertEqual(len(problems), 1, problems)  # named once, not by two checks
        self.assertIn("profile/resumes/resume.pdf is missing", problems[0])

    def test_a_resume_that_is_not_a_pdf_fails(self):
        self.intern.write_text("hello")
        problems, _ = self.checks()
        self.assertTrue(any("resume-intern.pdf is not a PDF" in p for p in problems), problems)

    def test_missing_answers_points_at_onboarding(self):
        (self.profile_dir / "answers.yml").unlink()
        problems, _ = self.checks()
        self.assertTrue(any("answers.yml is missing" in p and "ONBOARDING.md" in p
                            for p in problems), problems)

    def test_missing_search_points_at_onboarding(self):
        (self.profile_dir / "search.yml").unlink()
        problems, _ = self.checks()
        self.assertTrue(any("search.yml is missing" in p and "ONBOARDING.md" in p
                            for p in problems), problems)

    def test_an_incomplete_profile_fails(self):
        (self.profile_dir / "candidate_profile.md").write_text("")
        problems, _ = self.checks()
        self.assertTrue(any(p.startswith("profile: candidate_profile.md") for p in problems), problems)

    def test_clean_run_on_the_example_is_refused(self):
        problems, _ = self.checks(mode="clean", profile_dir=profile.EXAMPLE_DIR)
        self.assertTrue(any("FICTIONAL example profile" in p for p in problems), problems)

    def test_no_run_at_all_on_the_example(self):
        # Even prepare fills real employers' forms and may create portal accounts.
        problems, _ = self.checks(mode="prepare", profile_dir=profile.EXAMPLE_DIR)
        self.assertTrue(any("FICTIONAL example profile" in p for p in problems), problems)

    def test_prepare_on_a_real_profile_still_needs_its_resumes(self):
        self.resume.unlink()
        problems, _ = self.checks(mode="prepare")
        self.assertTrue(any("resume.pdf is missing" in p for p in problems), problems)

    def test_ranking_needs_an_api_key_unless_discover_is_skipped(self):
        from jobbot.orchestrator.phases import preflight

        with patch.object(preflight, "browseros_reachable", return_value=None), \
                patch.object(preflight, "browseros_usable", return_value=None), \
                patch.object(preflight.lock, "held_by", return_value=True), \
                patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            problems = preflight.checks(C.RunContext("r"))
            with patch.object(discover, "SKIP", True):
                skipped = preflight.checks(C.RunContext("r"))
        self.assertTrue(any("ANTHROPIC_API_KEY" in p for p in problems), problems)
        self.assertEqual(skipped, [])


class TestBrief(_TmpPaths):
    def test_counts(self):
        d = C.claims_dir("r1")
        d.mkdir(parents=True)
        claims = [
            C.Claim("j1", "A", "t", "u", "ashby", "submitted"),
            C.Claim("j2", "B", "t", "u", "ashby", "submitted"),
            C.Claim("j3", "C", "t", "u", "ashby", "parked"),
            C.Claim("j4", "D", "t", "u", "workday", "ineligible"),
        ]
        (d / "ashby.jsonl").write_text("\n".join(c.to_json() for c in claims[:3]) + "\n")
        (d / "workday.jsonl").write_text(claims[3].to_json() + "\n")
        (C.run_dir("r1") / "verified.jsonl").write_text(json.dumps(
            {"job_id": "j1", "company": "A", "verdict": "verified", "evidence_kind": "email"}) + "\n")
        t = brief.counts("r1")
        self.assertEqual(t["ashby"], {"verified": 1, "unverified": 1, "parked": 1})
        self.assertEqual(t["workday"], {"ineligible": 1})


if __name__ == "__main__":
    unittest.main()
