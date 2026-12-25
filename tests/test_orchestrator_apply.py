"""Apply phase: slicing, concurrent workers, deny hooks, claims, counting."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from profiles import use_profile

import jobbot.orchestrator as orch_pkg

try:  # agents.py is built in parallel; tests must not depend on it existing
    from jobbot.orchestrator import agents as _real_agents  # noqa: F401
except Exception:  # pragma: no cover - only while agents.py is absent
    _fake = types.ModuleType("jobbot.orchestrator.agents")

    async def _unset(**kw):
        raise RuntimeError("fake agents module: patch run_agent in the test")

    _fake.run_agent = _unset
    _fake.extract_json = lambda text: None
    sys.modules["jobbot.orchestrator.agents"] = _fake
    orch_pkg.agents = _fake

from jobbot.orchestrator import claims, contracts, worker_prompt  # noqa: E402
from jobbot.orchestrator.contracts import Claim, RunContext  # noqa: E402
from jobbot.orchestrator.phases import apply  # noqa: E402


def _row(jid, company, portal_url, score=80, **extra):
    return {"job_id": jid, "company": company, "title": "SWE Intern",
            "apply_url": portal_url, "score": score, **extra}


GH = "https://job-boards.greenhouse.io/acme/jobs/1"
AS = "https://jobs.ashbyhq.com/acme/abc/application"
LV = "https://jobs.lever.co/acme/abc"
WD = "https://nvidia.wd5.myworkdayjobs.com/Ext/job/x"
OTHER = "https://careers.example.com/1"


def _extract_json(text):
    import re
    m = re.findall(r"```json\s*(\{.*?\})\s*```", text or "", re.S)
    return json.loads(m[-1]) if m else None


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runs = Path(self.tmp.name) / "runs"
        patches = [
            patch.object(contracts, "RUNS", self.runs),
            patch.object(apply, "STAGGER_SEC", 0),
            patch("jobbot.attempts.blocked_keys", return_value=set()),
            patch("jobbot.run_personal._drop_already_applied", side_effect=lambda rows: rows),
            # Never read a real profile/do_not_apply.jsonl.
            patch("jobbot.do_not_apply.PATH", Path(self.tmp.name) / "do_not_apply.jsonl"),
            # Nor real rejections.
            patch("jobbot.responses.PATH", Path(self.tmp.name) / "responses.jsonl"),
            patch("jobbot.responses.SENT", Path(self.tmp.name) / "sent.jsonl"),
            # Nor a real sent ledger (the per-company cap reads it).
            patch.object(contracts, "SENT", Path(self.tmp.name) / "sent.jsonl"),
            # Every profile, so slicing tests see internships; the full-time-only
            # default is tested on its own (TestSlicing.test_default_is_full_time_only).
            patch("jobbot.personal_config.APPLY_PROFILES", ("internship", "full_time")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def fake_agents(self, run_agent):
        fake = SimpleNamespace(run_agent=run_agent, extract_json=_extract_json)
        p = patch.object(apply, "agents", fake)
        p.start()
        self.addCleanup(p.stop)
        return fake


class TestSlicing(_Base):
    def test_partitions_by_portal_sorted_and_drops_other(self):
        ctx = RunContext("r1", queue_rows=[
            _row("g1", "A", GH, 70), _row("g2", "B", GH, 90),
            _row("a1", "C", AS), _row("w1", "D", WD), _row("o1", "E", OTHER),
        ])
        slices = apply.build_slices(ctx)
        self.assertEqual(set(slices), {"greenhouse", "ashby", "workday"})
        self.assertEqual([r["job_id"] for r in slices["greenhouse"]], ["g2", "g1"])
        written = (contracts.slices_dir("r1") / "greenhouse.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(written[0])["portal"], "greenhouse")

    def test_internship_gets_its_own_profile_and_resume_even_when_tailored(self):
        from jobbot import profile
        intern, ft = profile.application_profile("internship"), profile.application_profile("full_time")
        ctx = RunContext("r1", queue_rows=[
            _row("i1", "A", GH, job_type="internship",
                 resume_pdf="/x/resume-ml.pdf", resume_variant="ml"),
            _row("n1", "B", GH, job_type="newgrad",
                 resume_pdf="/x/resume-ml.pdf", resume_variant="ml"),
            _row("n2", "C", GH, job_type="newgrad"),
        ])
        rows = {r["job_id"]: r for r in apply.build_slices(ctx)["greenhouse"]}
        self.assertEqual(rows["i1"]["resume_pdf"], intern["resume_pdf"])
        self.assertEqual(rows["i1"]["expected_graduation"], intern["expected_graduation"])
        self.assertEqual(rows["i1"]["returning_to_school"], "yes" if intern["returning_to_school"] else "no")
        self.assertEqual(rows["i1"]["start_date"], intern["start_date"])
        self.assertEqual(rows["i1"]["further_education"], profile.further_education("internship"))
        self.assertEqual(rows["n1"]["resume_pdf"], "/x/resume-ml.pdf")
        self.assertEqual(rows["n1"]["resume_variant"], "ml")
        self.assertEqual(rows["n1"]["expected_graduation"], ft["expected_graduation"])
        self.assertEqual(rows["n2"]["resume_pdf"], ft["resume_pdf"])
        written = [json.loads(l) for l in
                   (contracts.slices_dir("r1") / "greenhouse.jsonl").read_text().splitlines()]
        self.assertEqual({r["job_id"]: r["application_profile"] for r in written},
                         {"i1": "internship", "n1": "full_time", "n2": "full_time"})

    def test_apply_profiles_leave_internships_out(self):
        # search.yml apply_profiles without "internship": internship rows stay queued, never applied to.
        ctx = RunContext("r1", queue_rows=[
            _row("i1", "A", GH, job_type="internship"), _row("n1", "B", GH, job_type="newgrad")])
        with patch("jobbot.personal_config.APPLY_PROFILES", ("full_time",)):
            rows = apply.build_slices(ctx)["greenhouse"]
        self.assertEqual([r["job_id"] for r in rows], ["n1"])


    def test_amazon_takes_full_time_rows_only(self):
        # Full-time only on Amazon (big_names.json profiles).
        AMZ = "https://www.amazon.jobs/en/jobs/{}/x"
        ctx = RunContext("r1", queue_rows=[
            _row("ai", "Amazon", AMZ.format(1), job_type="internship"),
            _row("af", "Amazon", AMZ.format(2), job_type="newgrad"),
        ])
        slices = apply.build_slices(ctx)
        if "amazon" in contracts.PORTAL_PROFILES:
            self.assertEqual([r["job_id"] for r in slices.get("amazon", [])], ["af"])

    def test_portal_field_wins_over_url(self):
        ctx = RunContext("r1", queue_rows=[_row("x", "A", OTHER, portal="lever")])
        self.assertEqual(set(apply.build_slices(ctx)), {"lever"})

    def test_blocked_and_sent_are_dropped(self):
        rows = [_row("keep", "A", GH), _row("blocked", "B", GH), _row("sent", "C", GH)]
        with patch("jobbot.attempts.blocked_keys", return_value={"jid::blocked"}), \
             patch("jobbot.run_personal._drop_already_applied",
                   side_effect=lambda rs: [r for r in rs if r["job_id"] != "sent"]):
            slices = apply.build_slices(RunContext("r1", queue_rows=rows))
        self.assertEqual([r["job_id"] for r in slices["greenhouse"]], ["keep"])

    def test_role_key_blocks_too(self):
        rows = [_row("new-id", "Acme", GH)]
        with patch("jobbot.attempts.blocked_keys", return_value={"role::acme|swe intern"}):
            self.assertEqual(apply.build_slices(RunContext("r1", queue_rows=rows)), {})

    def test_companies_that_rejected_the_candidate_are_dropped(self):
        from jobbot import responses
        responses.record([{"message_id": "m1", "company": "Globex Recruiting",
                           "status": "rejected", "subject": "Your application"}], "test")
        responses.record([{"message_id": "m2", "company": "Initech",
                           "status": "interview"}], "test")
        rows = [_row("a", "Globex, Inc.", GH), _row("b", "Initech", GH), _row("c", "Acme", GH)]
        slices = apply.build_slices(RunContext("r1", queue_rows=rows))
        self.assertEqual([r["job_id"] for r in slices["greenhouse"]], ["b", "c"])
        dropped = apply.rejected_dropped_path("r1").read_text().splitlines()
        self.assertEqual([json.loads(l)["job_id"] for l in dropped], ["a"])
        self.assertIn("already rejected the candidate", apply._rejected_notes("r1")[0])

    def test_unreadable_rejections_fail_open(self):
        rows = [_row("a", "Globex", GH)]
        with patch("jobbot.responses.rejected_companies", side_effect=OSError("boom")):
            slices = apply.build_slices(RunContext("r1", queue_rows=rows))
        self.assertEqual([r["job_id"] for r in slices["greenhouse"]], ["a"])
        self.assertIn("unreadable", apply._rejected_notes("r1")[0])

    def test_respects_ctx_portals(self):
        ctx = RunContext("r1", portals=("ashby",), queue_rows=[_row("g", "A", GH), _row("a", "B", AS)])
        self.assertEqual(set(apply.build_slices(ctx)), {"ashby"})


class TestClaims(_Base):
    def _cli(self, *args):
        return claims.main(["--run", "r1", "--portal", "ashby", "--job-id", "a1", *args])

    def test_submitted_requires_evidence_text_and_url(self):
        self.assertEqual(self._cli("--outcome", "submitted"), 1)
        ev = Path(self.tmp.name) / "ev.txt"
        ev.write_text("Thanks for applying!")
        self.assertEqual(self._cli("--outcome", "submitted", "--evidence-file", str(ev)), 1)
        self.assertEqual(self._cli("--outcome", "submitted", "--evidence-file", str(ev),
                                   "--evidence-url", "https://x/thanks"), 0)
        got = contracts.read_claims("r1")
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].evidence_text, "Thanks for applying!")

    def test_empty_evidence_file_refused(self):
        ev = Path(self.tmp.name) / "empty.txt"
        ev.write_text("   ")
        self.assertEqual(self._cli("--outcome", "submitted", "--evidence-file", str(ev),
                                   "--evidence-url", "https://x"), 1)

    def test_park_requires_reason(self):
        self.assertEqual(self._cli("--outcome", "parked"), 1)
        self.assertEqual(self._cli("--outcome", "parked", "--reason", "CAPTCHA"), 0)

    def test_evidence_truncated(self):
        ev = Path(self.tmp.name) / "big.txt"
        ev.write_text("x" * 10_000)
        self._cli("--outcome", "submitted", "--evidence-file", str(ev), "--evidence-url", "u")
        self.assertEqual(len(contracts.read_claims("r1")[0].evidence_text), claims.MAX_EVIDENCE_CHARS)

    def test_append_is_one_line_per_claim(self):
        for i in range(5):
            claims.append_claim("r1", Claim(f"j{i}", "C", "T", "u", "lever", "parked", reason="r"))
        lines = (contracts.claims_dir("r1") / "lever.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 5)


class TestDenyHooks(unittest.TestCase):
    def test_gmail_writes_denied_reads_allowed(self):
        self.assertIsNotNone(apply.deny_gmail_write("mcp__claude_ai_Gmail__send_message", {}))
        self.assertIsNotNone(apply.deny_gmail_write("mcp__claude_ai_Gmail__trash_thread", {}))
        self.assertIsNone(apply.deny_gmail_write("mcp__claude_ai_Gmail__search_threads", {}))

    def test_ledger_denied(self):
        for cmd in ["cat >> out/applications/sent.jsonl",
                    ".venv/bin/python -c 'from jobbot import notify; notify.record_sent({})'",
                    "python -c 'notify.mark_notified(set())'"]:
            self.assertIsNotNone(apply.deny_ledger("Bash", {"command": cmd}), cmd)
        self.assertIsNotNone(apply.deny_ledger("Edit", {"file_path": "out/applications/sent.jsonl"}))
        self.assertIsNone(apply.deny_ledger(
            "Bash", {"command": ".venv/bin/python -m jobbot.orchestrator.claims --run r"}))
        self.assertIsNone(apply.deny_ledger(
            "Bash", {"command": "python -c 'from jobbot import attempts; attempts.record_attempt(1)'"}))

    def test_queue_write_denied_read_allowed(self):
        self.assertIsNotNone(apply.deny_queue_write(
            "Bash", {"command": "echo x > data/personal_applications.jsonl"}))
        self.assertIsNotNone(apply.deny_queue_write(
            "Write", {"file_path": "/x/data/personal_applications.jsonl"}))
        self.assertIsNone(apply.deny_queue_write(
            "Bash", {"command": "head data/personal_applications.jsonl"}))

    def test_agent_name_enforced(self):
        hook = apply.deny_foreign_agent_name("ashby")
        self.assertIsNone(hook("mcp__browseros-neo__tabs", {"agentName": "autopilot-ashby"}))
        self.assertIsNotNone(hook("mcp__browseros-neo__tabs", {"agentName": "autopilot-lever"}))
        self.assertIsNone(hook("mcp__browseros-neo__tabs", {}))
        self.assertIsNone(hook("Bash", {"agentName": "whatever"}))

    def test_prepare_blocks_submit_only_in_prepare(self):
        act = ("mcp__browseros-neo__act", {"action": "click", "text": "Submit Application"})
        self.assertIsNotNone(apply.deny_submit_in_prepare(*act))
        self.assertIsNone(apply.deny_submit_in_prepare("mcp__browseros-neo__act", {"action": "type"}))
        self.assertIsNone(apply.deny_submit_in_prepare("mcp__browseros-neo__read", {"q": "submit"}))
        clean = apply.hooks_for(RunContext("r", mode="clean"), "ashby")
        prep = apply.hooks_for(RunContext("r", mode="prepare"), "ashby")
        self.assertNotIn(apply.deny_submit_in_prepare, clean)
        self.assertIn(apply.deny_submit_in_prepare, prep)


class TestWorkerPrompt(unittest.TestCase):
    def test_prompt_contents(self):
        from jobbot import profile
        ctx = RunContext("r9", mode="clean")
        p = worker_prompt.build(ctx, "workday", 7)
        for needle in ["AGENT-RULES.md", "overnight-agent.md", "accounts.md", "autopilot-workday",
                       "workday.jsonl", "12 submission", "45 attempt", "Never call `notify.record_sent`",
                       "Workday · PARKED", "jobbot.orchestrator.claims --run r9 --portal workday",
                       "```json", "application_profile", "--profile <the slice row's application_profile>"]:
            self.assertIn(needle, p)
        # Every application profile, with its own facts, comes from search.yml.
        for name, spec in profile.application_profiles().items():
            self.assertIn(f"`{name}`", p)
            self.assertIn(spec["expected_graduation"], p)
            self.assertIn(spec["start_date"], p)
            self.assertIn(Path(spec["resume_pdf"]).name, p)
        # The degree start: one date for every profile, read back before Review.
        month, year = profile.education_start()
        flat = " ".join(p.split())
        self.assertIn(f"Degree **start** date: **{month} {year}**", flat)
        self.assertIn("only the END date changes with the profile", flat)
        self.assertIn("read the whole education block back", flat)

    def test_prompt_without_a_degree_start_says_park(self):
        with use_profile("example", answers={"education.start_month": "", "education.start_year": ""}):
            p = " ".join(worker_prompt.build(RunContext("r9", mode="clean"), "greenhouse", 3).split())
        self.assertIn("Degree **start** date: not set", p)
        self.assertIn("never guess it", p)

    def test_prompt_names_no_person(self):
        from jobbot import profile
        p = worker_prompt.build(RunContext("r9", mode="clean"), "greenhouse", 3) + worker_prompt.SYSTEM
        for fact in (profile.full_name(), profile.first_name(), profile.last_name(), *profile.emails()):
            self.assertNotIn(fact, p)
        for word in (" his ", " him ", " he ", " her ", " she "):
            self.assertNotIn(word, p)

    def test_prepare_prompt_forbids_submit(self):
        p = worker_prompt.build(RunContext("r", mode="prepare", limit=1), "ashby", 3)
        self.assertIn("must NOT click submit", p)
        self.assertIn("prepare mode: filled, not submitted", p)
        self.assertIn("1 submission", p)


@use_profile("two_countries")
class TestSlicingTwoCountries(_Base):
    """A profile applying in the US and the UK (tests/profiles.py)."""

    def test_a_country_without_answers_is_skipped(self):
        ctx = RunContext("r1", queue_rows=[
            _row("us", "A", GH, job_type="newgrad", country="US"),
            _row("uk", "B", GH, job_type="newgrad", country="UK")])
        from jobbot import profile
        self.assertIn("UK", profile.countries())
        answers = dict(profile.answers())
        answers["work_authorization"] = {"US": answers["work_authorization"]["US"]}
        with patch("jobbot.profile.answers", return_value=answers):
            rows = apply.build_slices(ctx)["greenhouse"]
        self.assertEqual([r["job_id"] for r in rows], ["us"])
        self.assertTrue(any("skipped 1 job(s)" in n for n in apply._country_notes("r1", {})))

    def test_second_country_rows_get_a_note(self):
        ctx = RunContext("r1", queue_rows=[_row("uk", "B", GH, job_type="newgrad", country="UK")])
        slices = apply.build_slices(ctx)
        self.assertEqual(slices["greenhouse"][0]["work_country"], "UK")
        self.assertEqual(apply._country_notes("r1", slices),
                         ["1 UK job(s) in the slices, answered from work_authorization.UK"])


class TestSlicingOneCountry(_Base):
    def test_a_row_from_a_country_outside_the_profile_is_not_sliced(self):
        ctx = RunContext("r1", queue_rows=[_row("us", "A", GH, job_type="newgrad", country="US"),
                                           _row("uk", "B", GH, job_type="newgrad", country="UK")])
        rows = apply.build_slices(ctx)["greenhouse"]
        self.assertEqual([r["job_id"] for r in rows], ["us"])


@use_profile("two_graduation_dates")
class TestSlicingTwoGraduationDates(_Base):
    """Each row states its own profile's graduation when the two differ."""

    def test_the_fixture_profiles_differ(self):
        from jobbot import profile
        self.assertNotEqual(profile.application_profile("internship")["expected_graduation"],
                            profile.application_profile("full_time")["expected_graduation"])

    test_internship_gets_its_own_profile_and_resume_even_when_tailored = \
        TestSlicing.test_internship_gets_its_own_profile_and_resume_even_when_tailored


class TestRun(_Base):
    QUEUE = [_row("g1", "GA", GH), _row("a1", "AA", AS), _row("a2", "AB", AS), _row("l1", "LA", LV)]

    def test_workers_run_concurrently_and_count_from_files(self):
        active = {"now": 0, "max": 0}
        calls = []

        async def run_agent(**kw):
            calls.append(kw)
            portal = kw["role"].split("-", 1)[1]
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
            await asyncio.sleep(0.05)
            claims.append_claim("r1", Claim(f"{portal}-x", "C", "T", "u", portal, "submitted",
                                            evidence_text="Application received", evidence_url="u"))
            claims.append_claim("r1", Claim(f"{portal}-y", "C", "T", "u", portal, "parked", reason="captcha"))
            active["now"] -= 1
            # A worker that over-reports: the file must win.
            return SimpleNamespace(ok=True, error="", text='```json\n{"submitted": 5}\n```')

        self.fake_agents(run_agent)
        res = asyncio.run(apply.run(RunContext("r1", queue_rows=self.QUEUE)))
        self.assertEqual(res.status, "ok")
        self.assertEqual(active["max"], 3)  # greenhouse, ashby, lever at once
        self.assertEqual(res.counts["submitted"], 3)
        self.assertEqual(res.counts["parked"], 3)
        self.assertEqual(res.counts["ashby.submitted"], 1)
        self.assertEqual(res.counts["rows"], 4)
        self.assertTrue(any("claims file has 1" in n for n in res.notes))
        roles = sorted(c["role"] for c in calls)
        self.assertEqual(roles, ["worker-ashby", "worker-greenhouse", "worker-lever"])
        ashby = next(c for c in calls if c["role"] == "worker-ashby")
        self.assertEqual(ashby["max_turns"], 90 * 45 + 60)  # PORTAL_BUDGETS ashby ceiling, 2026-09-29
        self.assertIn("Bash", ashby["allowed_tools"])
        self.assertTrue(ashby["deny_hooks"])
        # Workers run on Sonnet; every other session -- the verifier that
        # gates their claims included -- keeps the default.
        from jobbot.orchestrator import contracts as Cn
        from jobbot.orchestrator.agents import run_agent as real_run_agent
        import inspect
        self.assertEqual({c["model"] for c in calls}, {Cn.WORKER_MODEL})
        self.assertEqual(Cn.WORKER_MODEL, "claude-sonnet-5-5")
        self.assertEqual(inspect.signature(real_run_agent).parameters["model"].default,
                         Cn.AGENT_MODEL)
        self.assertEqual(Cn.AGENT_MODEL, "claude-opus-5-5")

    def test_one_worker_failing_is_degraded_others_continue(self):
        async def run_agent(**kw):
            portal = kw["role"].split("-", 1)[1]
            if portal == "greenhouse":
                raise RuntimeError("session crashed")
            claims.append_claim("r1", Claim(f"{portal}-p", "C", "T", "u", portal, "parked", reason="r"))
            return SimpleNamespace(ok=True, error="", text="")

        self.fake_agents(run_agent)
        res = asyncio.run(apply.run(RunContext("r1", queue_rows=self.QUEUE)))
        self.assertEqual(res.status, "degraded")
        self.assertEqual(res.counts["parked"], 2)
        self.assertTrue(any("greenhouse" in n and "crashed" in n for n in res.notes))

    def test_all_workers_failing_with_no_claims_is_failed(self):
        async def run_agent(**kw):
            return SimpleNamespace(ok=False, error="CLI not found", text="")

        self.fake_agents(run_agent)
        res = asyncio.run(apply.run(RunContext("r1", queue_rows=self.QUEUE)))
        self.assertEqual(res.status, "failed")

    def test_no_rows_is_skipped(self):
        self.fake_agents(None)
        res = asyncio.run(apply.run(RunContext("r1", queue_rows=[_row("o", "E", OTHER)])))
        self.assertEqual(res.status, "skipped")

    def test_limit_caps_turns_and_prompt(self):
        seen = {}

        async def run_agent(**kw):
            seen[kw["role"]] = kw
            return SimpleNamespace(ok=True, error="", text="")

        self.fake_agents(run_agent)
        asyncio.run(apply.run(RunContext("r1", mode="prepare", limit=1,
                                         portals=("ashby",), queue_rows=self.QUEUE)))
        kw = seen["worker-ashby"]
        self.assertEqual(kw["max_turns"], 1 * 45 + 60)
        self.assertIn("must NOT click submit", kw["prompt"])
        self.assertIn(apply.deny_submit_in_prepare, kw["deny_hooks"])


if __name__ == "__main__":
    unittest.main()


class TestWritableScope(unittest.TestCase):
    """2026-09-22 smoke run: workers need Write, but only for notes and playbooks."""

    def test_allowed_paths(self):
        from jobbot.orchestrator.phases.apply import deny_outside_writable as d
        for ok in ["/home/user/nightjar/needs-review/x.md",
                   "/home/user/nightjar/docs/playbooks/lever.md",
                   "/home/user/nightjar/out/runs/r/evidence.txt", "/tmp/innertext.txt"]:
            self.assertIsNone(d("Write", {"file_path": ok}), ok)

    def test_protected_paths(self):
        from jobbot.orchestrator.phases.apply import deny_outside_writable as d
        for bad in ["/home/user/nightjar/jobbot/notify.py",
                    "/home/user/nightjar/profile/answers.yml",
                    "/home/user/nightjar/.env",
                    "/home/user/nightjar/out/applications/attempts.jsonl",
                    "/home/user/nightjar/needs-review/../.env"]:
            self.assertIsNotNone(d("Edit", {"file_path": bad}), bad)
        self.assertIsNone(d("Bash", {"command": "ls"}))


class TestFreshnessPriority(unittest.TestCase):
    def test_last_week_beats_older_at_equal_score(self):
        from datetime import datetime, timedelta, timezone
        from jobbot.orchestrator.phases.apply import _priority
        now = datetime.now(timezone.utc)
        fresh = {"score": 80, "job_type": "internship", "date_posted": (now - timedelta(days=3)).isoformat()}
        mid = {"score": 80, "job_type": "internship", "date_posted": (now - timedelta(days=10)).isoformat()}
        old = {"score": 80, "job_type": "internship", "date_posted": (now - timedelta(days=40)).isoformat()}
        unknown = {"score": 80, "job_type": "internship", "date_posted": ""}
        self.assertGreater(_priority(fresh), _priority(mid))
        self.assertGreater(_priority(mid), _priority(old))
        self.assertEqual(_priority(old), _priority(unknown))


class TestFormDump(unittest.TestCase):
    """The answers dump workers run before the final click (2026-09-25)."""

    def test_script_never_contains_the_blocked_word(self):
        # deny_submit_in_prepare refuses any browser call containing it, so a
        # dump script with it would never run in prepare mode or on Lever.
        src = worker_prompt.FORM_DUMP.read_text(encoding="utf-8")
        self.assertIsNone(apply.deny_submit_in_prepare(
            "mcp__browseros-neo__evaluate", {"func": src, "page": 1}))

    def test_script_skips_password_inputs(self):
        src = worker_prompt.FORM_DUMP.read_text(encoding="utf-8")
        self.assertIn("'password'", src)

    def test_every_mode_asks_for_the_answers_file(self):
        for mode, portal in (("prepare", "ashby"), ("clean", "greenhouse"), ("clean", "lever")):
            p = worker_prompt.build(RunContext("r9", mode=mode), portal, 3)
            self.assertIn("-answers.json", p)
            self.assertIn(str(worker_prompt.FORM_DUMP), p)
