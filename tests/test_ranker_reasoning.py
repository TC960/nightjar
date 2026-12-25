"""Ranker reasoning fixes and the dropped-job reviewer.

Regression cases come from a title-only re-score of 60 dropped jobs:
  * "Posting is dated August 2026, which is after the candidate's graduation,
    making it impossible" -- a listing date read as a start date.
  * "posted August 2026 (already past) ... likely Summer 2026 cycle" -- a past
    cycle guessed from a listing date.
  * Palantir "Platform Engineer - Identity Infrastructure" scored 45, then 0,
    "cannot verify" -- missing information read as a disqualifier, unstably.
  * a full-time graduation month the profile never said -- a misstated profile.

Graduation dates and terms asserted here come from the example profile
(jobbot.profile), or from a fixture profile (tests/profiles.py) where a test
needs two different graduation dates or another country, never from this file. Offline: no network, no Anthropic
API. Every client is a mock.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from profiles import use_profile

from jobbot import drop_review, personal_config, ranker
from jobbot import profile as _profile
from jobbot.orchestrator import contracts as C
from jobbot.orchestrator.phases import brief


_FULL = _profile.application_profile("full_time")
_INTERN = _profile.application_profile("internship")
FULL_GRAD = _FULL["expected_graduation"]
FULL_START = _FULL["start_date"]
FULL_YEAR = int(FULL_GRAD.split()[-1])
INTERN_GRAD = _INTERN["expected_graduation"]
INTERN_TERM = _INTERN["start_date"]          # a season and a year, e.g. a summer term
INTERN_YEAR = int(INTERN_GRAD.split()[-1])
TERM_YEAR = int(INTERN_TERM.split()[-1])


def _row(job_id="lv-1", title="Software Engineer New Grad", company="Acme", **extra) -> dict:
    row = {"job_id": job_id, "title": title, "company": company,
           "apply_url": f"https://example.com/{job_id}", "location": "SF", "job_type": "newgrad",
           "role_domain": "SWE", "date_posted": "2026-08-04T00:00:00+00:00", "source": "simplify"}
    row.update(extra)
    return row


def _result(custom_id: str, payload: dict):
    text = SimpleNamespace(type="text", text=json.dumps(payload))
    usage = SimpleNamespace(input_tokens=300, output_tokens=40,
                            cache_read_input_tokens=9000, cache_creation_input_tokens=0)
    msg = SimpleNamespace(content=[text], usage=usage)
    return SimpleNamespace(custom_id=custom_id, result=SimpleNamespace(type="succeeded", message=msg))


def _client(results):
    client = MagicMock()
    client.messages.batches.create.return_value = SimpleNamespace(id="b1", processing_status="in_progress")
    client.messages.batches.retrieve.return_value = SimpleNamespace(id="b1", processing_status="ended")
    client.messages.batches.results.return_value = results
    return client


class _Env(unittest.TestCase):
    def setUp(self):
        self._enabled = personal_config.PERSONAL_RANKING_ENABLED
        personal_config.PERSONAL_RANKING_ENABLED = True
        self._key = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake"

    def tearDown(self):
        personal_config.PERSONAL_RANKING_ENABLED = self._enabled
        if self._key is None:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        else:
            os.environ["ANTHROPIC_API_KEY"] = self._key


class TestPromptRules(unittest.TestCase):
    def test_timing_rules_are_in_the_prompt(self):
        p = ranker.system_preamble()
        self.assertIn("When a job was LISTED is not its start date", p)
        self.assertIn("Never infer a term", p)
        self.assertIn("never compare a listing date with a graduation", p)
        self.assertIn("Only an EXPLICITLY STATED term, start date, graduation window or class", p)
        self.assertIn(f"Winter or Spring {TERM_YEAR}", p)
        self.assertIn(f"stated dates that START between January and April {TERM_YEAR}", p)
        self.assertIn(f"{INTERN_TERM} term is eligible", p)
        # Proof run: "co-op" alone read as a spring term; a "graduating by
        # Summer" window read as excluding a June graduation; the full-time
        # date applied to internships.
        self.assertIn("only when no dates appear anywhere in the posting is a co-op eligible", p)
        self.assertIn("even when they run into the summer", p)
        self.assertIn("Only REQUIRED qualifications count", p)
        self.assertIn(f"A {FULL_GRAD} graduation IS a", p)
        self.assertIn("Never apply the full-time graduation date to an internship", p)
        self.assertIn("override anything the candidate profile below says", p)

    def test_each_profile_states_its_own_dates(self):
        intern_spec = _profile.application_profile("internship")
        full_spec = _profile.application_profile("full_time")
        p = ranker.system_preamble()
        intern = p[p.index("INTERNSHIP or CO-OP"):p.index("FULL-TIME / NEW-GRAD")]
        full = p[p.index("FULL-TIME / NEW-GRAD"):p.index("Never apply the full-time")]
        self.assertIn(f"graduating in {intern_spec['expected_graduation'].upper()}", intern)
        self.assertIn(f"available for {intern_spec['start_date']}", intern)
        self.assertIn("returns to school", intern)
        self.assertIn(f"graduating in {full_spec['expected_graduation'].upper()}", full)
        self.assertIn(f"available to start from {full_spec['start_date']}", full)
        self.assertIn("no further education planned", full)

    def test_rules_follow_the_profile(self):
        only_full = {"full_time": {"expected_graduation": "December 2026",
                                   "start_date": "February 2027", "returning_to_school": False}}
        with patch.object(ranker, "_profiles", return_value=only_full):
            rules = ranker.candidate_rules()
        self.assertIn("graduating in DECEMBER 2026, available to start from February 2027", rules)
        self.assertNotIn("INTERNSHIP or CO-OP (any", rules)
        self.assertNotIn(FULL_GRAD.upper(), rules)

    def test_targets_and_work_authorization_by_country(self):
        rules = ranker.candidate_rules()
        for cc, spec in _profile.countries().items():
            name = ranker.COUNTRY_NAMES[cc]
            target = next(line for line in rules.splitlines() if line.startswith(f"  - {name}: new-grad")
                          or line.startswith(f"  - {name}: internships"))
            self.assertEqual("internships" in target, "internship" in spec["job_types"], target)
            status = _profile.work_auth(cc)["visa_status"]
            self.assertIn(status, rules)
            if _profile.needs_sponsorship(cc):
                self.assertIn(f"  - {name}: needs visa sponsorship", rules)
            else:
                self.assertIn(f"  - {name}: has the right to work, no visa or sponsorship needed", rules)

    def test_degree_comes_from_the_profile(self):
        edu = _profile.education()
        self.assertIn(f"{edu['degree']} in {edu['major']}", ranker.candidate_rules())

    def test_missing_description_is_not_a_disqualifier(self):
        p = ranker._SYSTEM_PREAMBLE
        self.assertIn("MISSING INFORMATION IS NOT A DISQUALIFIER", p)
        self.assertIn("\"Cannot verify\" is never a reason for a low score", p)
        self.assertIn("lands 55-65", p)
        self.assertIn("'No description:'", p)

    def test_old_past_cycle_guess_rule_is_gone(self):
        # The old Step 2 told the model to score LOW "a cycle the candidate
        # cannot take (e.g. Summer 2026, already past...)" with no requirement
        # that the cycle be stated -- it was guessed from posting dates.
        self.assertNotIn("already past or too early", ranker._SYSTEM_PREAMBLE)

    def test_schema_has_confidence(self):
        s = ranker._SCORE_SCHEMA
        self.assertIn("confidence", s["properties"])
        self.assertEqual(s["properties"]["confidence"]["enum"], ["high", "medium", "low"])
        self.assertIn("confidence", s["required"])

    def test_request_is_haiku55_and_cached(self):
        system = ranker._system_block("PROFILE")
        params = ranker._request_params(_row(), system)
        # Haiku 5.5 returns a 400 for any sampling parameter.
        for key in ("temperature", "top_p", "top_k"):
            self.assertNotIn(key, params)
        self.assertEqual(params["output_config"]["effort"], "medium")
        self.assertEqual(params["output_config"]["format"]["type"], "json_schema")
        # Adaptive thinking shares max_tokens: room for it beyond the ~100-token answer.
        self.assertGreaterEqual(params["max_tokens"], 2000)
        self.assertNotIn("thinking", params)
        self.assertEqual(params["messages"][-1]["role"], "user")  # no assistant prefill
        self.assertEqual(params["system"][0]["cache_control"], {"type": "ephemeral", "ttl": "1h"})
        self.assertTrue(params["system"][0]["text"].endswith("PROFILE"))
        self.assertEqual(params["model"], "claude-haiku-5-5")


@use_profile("two_graduation_dates")
class TestPromptRulesTwoGraduationDates(unittest.TestCase):
    """Full-time and internship rows state different graduation dates."""

    test_each_profile_states_its_own_dates = TestPromptRules.test_each_profile_states_its_own_dates

    def test_each_date_appears_only_in_its_own_profile(self):
        full_grad = _profile.application_profile("full_time")["expected_graduation"]
        intern_grad = _profile.application_profile("internship")["expected_graduation"]
        self.assertNotEqual(full_grad, intern_grad)
        p = ranker.system_preamble()
        intern = p[p.index("INTERNSHIP or CO-OP"):p.index("FULL-TIME / NEW-GRAD")]
        full = p[p.index("FULL-TIME / NEW-GRAD"):p.index("Never apply the full-time")]
        self.assertNotIn(full_grad.upper(), intern)
        self.assertNotIn(intern_grad.upper(), full)
        self.assertIn(f"A {full_grad} graduation IS a", p)
        self.assertIn(f"A {intern_grad} graduation IS a", p)


@use_profile("two_countries")
class TestPromptRulesTwoCountries(unittest.TestCase):
    test_targets_and_work_authorization_by_country = TestPromptRules.test_targets_and_work_authorization_by_country

    def test_both_countries_have_their_own_status(self):
        rules = ranker.candidate_rules()
        self.assertIn("  - United States: has the right to work, no visa or sponsorship needed", rules)
        self.assertIn("  - United Kingdom: needs visa sponsorship", rules)
        self.assertIn("Not a UK citizen", rules)


@use_profile("intl_student")
class TestPromptRulesStudentVisa(unittest.TestCase):
    test_targets_and_work_authorization_by_country = TestPromptRules.test_targets_and_work_authorization_by_country

    def test_the_us_needs_sponsorship(self):
        self.assertIn("  - United States: needs visa sponsorship", ranker.candidate_rules())


class TestCandidateBrief(unittest.TestCase):
    """The brief is the profile's candidate_profile.md, read as it is: the
    dates the rules rely on live in the rules, built from the profile."""

    def test_brief_is_the_profile_text(self):
        with patch.dict(os.environ, {"PERSONAL_RESUME_PATH": ""}):
            self.assertEqual(ranker.load_resume(), _profile.candidate_profile_text())

    def test_override_path_is_read_verbatim(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "profile.md"
            path.write_text("# Candidate\n\n- Seeking new-grad roles.\n", encoding="utf-8")
            with patch.dict(os.environ, {"PERSONAL_RESUME_PATH": str(path)}):
                self.assertEqual(ranker.load_resume(), path.read_text(encoding="utf-8"))


class TestDirectCallParams(unittest.TestCase):
    """Haiku 5.5 rejects sampling parameters; anthropic 1.x has no temperature
    on messages.create(). Neither path may send one."""

    def test_no_sampling_params_on_either_path(self):
        params = ranker._request_params(_row(), ranker._system_block("p"))
        direct = ranker._direct_params(params)
        for key in ("temperature", "top_p", "top_k"):
            self.assertNotIn(key, params)
            self.assertNotIn(key, direct)
            self.assertNotIn(key, direct.get("extra_body", {}))

    def test_direct_strips_stray_sampling_params(self):
        direct = ranker._direct_params({"model": "m", "temperature": 0, "top_p": 1, "top_k": 5})
        self.assertEqual(direct, {"model": "m"})

    def test_direct_fallback_reads_text_after_thinking(self):
        seen = []

        def create(**kw):
            for key in ("temperature", "top_p", "top_k"):
                if key in kw or key in kw.get("extra_body", {}):
                    raise AssertionError(f"{key} sent to Haiku 5.5")
            seen.append(kw)
            return SimpleNamespace(stop_reason="end_turn", content=[
                SimpleNamespace(type="thinking", thinking=""),
                SimpleNamespace(type="text", text='{"score": 55, "reason": "r", "confidence": "high"}')])

        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        params = [ranker._request_params(_row(), ranker._system_block("p"))]
        out = ranker._run_direct(client, params, [0], ranker._parse_score)
        self.assertEqual(out[0]["score"], 55)
        self.assertEqual(len(seen), 1)

    def test_refusal_and_truncation_are_failed_rows(self):
        for stop in ("refusal", "max_tokens"):
            def create(stop=stop, **kw):
                return SimpleNamespace(stop_reason=stop, content=[SimpleNamespace(
                    type="text", text='{"score": 90, "reason": "r", "confidence": "high"}')])
            client = SimpleNamespace(messages=SimpleNamespace(create=create))
            params = [ranker._request_params(_row(), ranker._system_block("p"))]
            out = ranker._run_direct(client, params, [0], ranker._parse_score)
            self.assertEqual(out, {}, stop)  # never a score


class TestJobSummary(unittest.TestCase):
    def test_listing_date_is_not_shown(self):
        text = ranker._job_summary(_row(date_posted="2026-08-04T00:00:00+00:00"))
        self.assertNotIn("Date posted", text)
        self.assertNotIn("2026-08", text)

    def test_no_description_note(self):
        text = ranker._job_summary(_row())
        self.assertIn(ranker.NO_DESCRIPTION_NOTE, text)
        self.assertIn("not a disqualifier", text)

    def test_term_in_the_tail_survives_truncation(self):
        desc = ("About us. " * 400) + "\nThis co-op runs January - April 2027 in Acton.\n" + \
               "Winter 2027 availability required.\n"
        text = ranker._job_summary(_row(description=desc))
        self.assertIn("January - April 2027", text)
        self.assertIn("Winter 2027", text)


class TestParse(unittest.TestCase):
    def test_confidence_parsed_and_sanitized(self):
        self.assertEqual(ranker._parse_score('{"score": 61, "reason": "r", "confidence": "LOW"}'),
                         {"score": 61, "reason": "r", "confidence": "low"})
        self.assertEqual(ranker._parse_score('{"score": 900, "reason": "r", "confidence": "x"}')["score"], 100)
        self.assertEqual(ranker._parse_score('{"score": 5, "reason": "r"}')["confidence"], "")


class TestTitleOnlyNotZeroed(_Env):
    """A relevant new-grad title with no description is scored, not zeroed."""

    @patch("jobbot.ranker.load_resume", return_value="profile")
    def test_title_only_row_flows_through_with_its_score(self, _resume):
        row = _row(job_id="lv-palantir", company="Palantir",
                   title="Platform Engineer - Identity Infrastructure")
        client = _client([_result("row-0", {"score": 60, "reason": "No description: relevant new-grad "
                                            "infrastructure title.", "confidence": "low"})])
        with patch("anthropic.Anthropic", return_value=client):
            out = ranker.score_jobs([row])
        req = client.messages.batches.create.call_args.kwargs["requests"][0]
        content = req["params"]["messages"][0]["content"]
        self.assertIn(ranker.NO_DESCRIPTION_NOTE, content)
        self.assertNotIn("2026-08", content)
        self.assertEqual(out[0]["score"], 60)
        self.assertEqual(out[0]["score_confidence"], "low")
        self.assertGreaterEqual(out[0]["score"], personal_config.SCORE_THRESHOLD)


class TestRealClientRefused(unittest.TestCase):
    def test_unpatched_client_raises_under_tests(self):
        with self.assertRaises(RuntimeError):
            ranker._client()


class TestFillDescriptions(unittest.TestCase):
    def _rows(self):
        return [
            _row("gh-1", apply_url="https://job-boards.greenhouse.io/acme/jobs/1", description="has one"),
            _row("gh-2", apply_url="https://job-boards.greenhouse.io/acme/jobs/2"),
            _row("lv-3", apply_url="https://jobs.lever.co/palantir/721fe5ca-73b8-4223-826e-93a528194821/apply"),
            _row("wd-4", apply_url="https://insulet.wd5.myworkdayjobs.com/en-US/x/job/Co-op_R1"),
        ]

    def test_fetches_only_description_less_rows_and_caches(self):
        calls = []

        def fetch(rows, store):
            calls.append([r["job_id"] for r in rows])
            return {r["job_id"]: f"fetched {r['job_id']}" for r in rows}

        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "cache.jsonl"
            with patch.object(ranker, "_FETCH_SPACING_SEC", 0):
                rows = self._rows()
                counts = ranker.fill_descriptions(rows, fetch=fetch, cache_path=cache, today="2026-09-27")
            fetched = sorted(j for c in calls for j in c)
            self.assertEqual(fetched, ["gh-2", "lv-3"])  # never gh-1 (has one), never Workday
            by = {r["job_id"]: r for r in rows}
            self.assertEqual(by["gh-1"]["description"], "has one")
            self.assertEqual([by[j]["description_source"] for j in ("gh-1", "gh-2", "lv-3", "wd-4")],
                             ["ats", "fetched", "fetched", "none"])
            self.assertEqual(counts, {"ats": 1, "fetched": 2, "none": 1})
            self.assertTrue(cache.exists())

            # Second night: served from the cache, no fetch.
            calls.clear()
            rows = self._rows()
            ranker.fill_descriptions(rows, fetch=fetch, cache_path=cache, today="2026-09-28")
            self.assertEqual(calls, [])
            self.assertEqual({r["job_id"]: r["description_source"] for r in rows}["gh-2"], "fetched")

    def test_default_fetcher_never_hits_the_network_under_tests(self):
        with patch("requests.get", side_effect=AssertionError("network")) as get:
            rows = self._rows()
            ranker.fill_descriptions(rows)
        get.assert_not_called()
        self.assertEqual(rows[1]["description_source"], "none")

    def test_fetch_failure_is_soft(self):
        def boom(rows, store):
            raise RuntimeError("down")

        with tempfile.TemporaryDirectory() as d, patch.object(ranker, "_FETCH_SPACING_SEC", 0):
            rows = self._rows()
            ranker.fill_descriptions(rows, fetch=boom, cache_path=Path(d) / "c.jsonl")
        self.assertEqual([r["description_source"] for r in rows], ["ats", "none", "none", "none"])


class TestNeedsReview(unittest.TestCase):
    def test_confirmed_quoted_hard_drop_is_skipped(self):
        r = _row(score=3, description="Internship term: Summer 2026, in Austin.",
                 score_reason="Ineligible: the posting states 'Internship term: Summer 2026'.")
        self.assertFalse(drop_review.needs_review(r, 50))

    def test_title_only_quote_is_reviewed(self):
        # Proof run: Visa "Staff Research Scientist Intern" scored 8 on the word
        # "Staff" -- a title classifies, it does not state a requirement.
        r = _row(title="Staff Research Scientist Intern", score=8, description="",
                 score_reason="Title says 'Staff Research Scientist Intern': senior.")
        self.assertTrue(drop_review.needs_review(r, 50))

    def test_experience_range_judged_on_lower_bound(self):
        self.assertTrue(drop_review._is_hard("3+ years of experience"))
        self.assertTrue(drop_review._is_hard("minimum of 5 years"))
        self.assertTrue(drop_review._is_hard("3 to 5 years of experience"))
        self.assertFalse(drop_review._is_hard("0-3 years of professional experience"))
        self.assertFalse(drop_review._is_hard("1–5 years of experience as a Data Engineer"))
        self.assertTrue(drop_review._is_hard("U.S. citizen or lawful permanent resident"))

    def test_confirmed_hard_requirement_above_floor_is_skipped(self):
        for quote in ("3+ years building and shipping production software",
                      "This position is not eligible for immigration sponsorship",
                      "Active Secret Security Clearance"):
            r = _row(score=15, description=f"About us. {quote}. Benefits.",
                     score_reason=f"Posting requires '{quote}'.")
            self.assertFalse(drop_review.needs_review(r, 50), quote)

    def test_quote_about_the_candidates_own_years_is_always_reviewed(self):
        # Proof run: windows that include the candidate misread as excluding them.
        for quote in (f"expected graduation date between December {INTERN_YEAR - 1} and {INTERN_GRAD}",
                      f"December {FULL_YEAR - 1} or by Summer {FULL_YEAR}", f"Spring {TERM_YEAR}"):
            r = _row(title=f"Intern Spring {TERM_YEAR}", score=0, description=f"Req: {quote}.",
                     score_reason=f"Ineligible: posting requires '{quote}'.")
            self.assertTrue(drop_review.needs_review(r, 50), quote)

    def test_soft_quote_above_floor_is_reviewed(self):
        r = _row(score=30, description="Ideally 1-2 years of experience.",
                 score_reason="Posting says 'Ideally 1-2 years of experience'.")
        self.assertTrue(drop_review.needs_review(r, 50))

    def test_quote_not_in_posting_is_reviewed(self):
        r = _row(score=0, description="Build infra. No dates given.",
                 score_reason="Ineligible: posting says 'Summer 2026 cycle' already started.")
        self.assertTrue(drop_review.needs_review(r, 50))

    def test_kept_and_unranked_rows_are_not_reviewed(self):
        self.assertFalse(drop_review.needs_review(_row(score=70), 50))
        self.assertFalse(drop_review.needs_review(_row(), 50))

    def test_low_score_without_quote_is_reviewed(self):
        r = _row(score=5, score_reason="Posting is dated August 2026, after the candidate's graduation.")
        self.assertTrue(drop_review.needs_review(r, 50))


class TestReviewDropped(_Env):
    def _scored(self):
        return [
            _row("a", score=80, score_reason="great"),
            _row("b", score=20, score_reason="No description: cannot verify eligibility.",
                 score_confidence="low", description="New grad SWE. " * 1000),
            _row("c", score=30, score_reason="requires 5+ years"),
            _row("d", score=2, description="US citizenship is required.",
                 score_reason="Ineligible: 'US citizenship is required'"),
        ]

    @patch("jobbot.ranker.load_resume", return_value="profile")
    def test_rescue_and_agree(self, _r):
        client = _client([
            _result("row-0", {"verdict": "rescue", "corrected_score": 62, "reason": "missing-info penalty"}),
            _result("row-1", {"verdict": "agree", "corrected_score": 30, "reason": "5+ years stated"}),
        ])
        with patch("anthropic.Anthropic", return_value=client):
            out = drop_review.review_dropped(self._scored(), threshold=50)
        reqs = client.messages.batches.create.call_args.kwargs["requests"]
        self.assertEqual(len(reqs), 2)  # a kept; d is a confirmed hard drop
        # A reason with a known failure pattern ("cannot verify") is reviewed
        # first: b is row-0, c row-1.
        self.assertIn("Score: 30", reqs[1]["params"]["messages"][0]["content"])
        first = reqs[0]["params"]
        self.assertIn("No description: cannot verify eligibility.", first["messages"][0]["content"])
        self.assertIn("Score: 20", first["messages"][0]["content"])
        self.assertIn("catch WRONG rejections", first["system"][0]["text"])
        self.assertIn(ranker.candidate_rules(), first["system"][0]["text"])
        self.assertEqual(first["system"][0]["cache_control"], {"type": "ephemeral", "ttl": "1h"})
        for key in ("temperature", "top_p", "top_k"):
            self.assertNotIn(key, first)
        self.assertEqual(first["model"], "claude-haiku-5-5")
        self.assertEqual(first["output_config"]["effort"], "medium")
        self.assertGreaterEqual(first["max_tokens"], 2000)
        # The reviewer reads more of the posting than the ranker.
        self.assertGreater(len(first["messages"][0]["content"]), ranker._MAX_DESCRIPTION_CHARS + 3000)
        schema = first["output_config"]["format"]["schema"]
        self.assertEqual(set(schema["required"]), {"verdict", "corrected_score", "reason"})

        by = {r["job_id"]: r for r in out}
        self.assertTrue(by["b"]["rescued_by_review"])
        self.assertEqual((by["b"]["score"], by["b"]["original_score"]), (62, 20))
        self.assertEqual(by["b"]["review_reason"], "missing-info penalty")
        self.assertEqual((by["c"]["score"], by["c"]["review_verdict"]), (30, "agree"))
        self.assertNotIn("rescued_by_review", by["c"])
        self.assertNotIn("review_verdict", by["d"])
        self.assertEqual([r["job_id"] for r in out][:2], ["a", "b"])  # re-sorted by score

    @patch("jobbot.ranker.load_resume", return_value="profile")
    def test_rescues_are_capped(self, _r):
        rows = [_row(str(i), score=40, score_reason="meh") for i in range(3)]
        client = _client([_result(f"row-{i}", {"verdict": "rescue", "corrected_score": 60 + i,
                                               "reason": "x"}) for i in range(3)])
        with patch("anthropic.Anthropic", return_value=client):
            out = drop_review.review_dropped(rows, threshold=50, max_rescues=1)
        rescued = [r for r in out if r.get("rescued_by_review")]
        self.assertEqual(len(rescued), 1)
        self.assertEqual(rescued[0]["score"], 62)  # the best one
        self.assertEqual(sum(1 for r in out if r.get("rescue_capped")), 2)
        self.assertEqual(sum(1 for r in out if r["score"] >= 50), 1)

    @patch("jobbot.ranker.load_resume", return_value="profile")
    def test_self_contradicting_keep_is_reviewed_and_demoted(self, _r):
        # Proof run: "explicit January-April dates makes the candidate ineligible"
        # came back scored 75.
        rows = [_row("k", score=75, score_reason="Co-op with January-April 2027 dates make the candidate "
                                                 "ineligible; strong fit otherwise."),
                _row("ok", score=70, score_reason="Nothing stated makes the candidate ineligible; good fit."),
                _row("n", score=80, score_reason="The candidate is not ineligible: no dates stated.")]
        self.assertTrue(drop_review.is_contradictory_keep(rows[0], 50))
        self.assertFalse(drop_review.is_contradictory_keep(rows[2], 50))
        self.assertTrue(drop_review.is_contradictory_keep(
            _row(score=72, score_reason="A stated January start makes the candidate ineligible."), 50))
        client = _client([_result("row-0", {"verdict": "agree", "corrected_score": 0,
                                            "reason": "January start, in class"})])
        with patch("anthropic.Anthropic", return_value=client):
            out = drop_review.review_dropped(rows, threshold=50)
        reqs = client.messages.batches.create.call_args.kwargs["requests"]
        self.assertEqual(len(reqs), 1)
        self.assertIn("KEPT this job, but its own reason says the candidate is ineligible",
                      reqs[0]["params"]["messages"][0]["content"])
        by = {r["job_id"]: r for r in out}
        self.assertTrue(by["k"]["demoted_by_review"])
        self.assertEqual((by["k"]["score"], by["k"]["original_score"]), (0, 75))
        self.assertEqual(by["ok"]["score"], 70)

    @patch("jobbot.ranker.load_resume", return_value="profile")
    def test_self_contradicting_keep_rescued_stays(self, _r):
        rows = [_row("k", score=75, score_reason="Ineligible? No: the dates make the candidate ineligible only "
                                                 "if spring; they say summer.")]
        client = _client([_result("row-0", {"verdict": "rescue", "corrected_score": 75, "reason": "summer"})])
        with patch("anthropic.Anthropic", return_value=client):
            out = drop_review.review_dropped(rows, threshold=50)
        self.assertEqual(out[0]["score"], 75)
        self.assertNotIn("demoted_by_review", out[0])

    @patch("jobbot.ranker.load_resume", return_value="profile")
    def test_rescue_below_threshold_stays_dropped(self, _r):
        client = _client([_result("row-0", {"verdict": "rescue", "corrected_score": 45, "reason": "x"})])
        with patch("anthropic.Anthropic", return_value=client):
            out = drop_review.review_dropped([_row(score=20, score_reason="meh")], threshold=50)
        self.assertEqual(out[0]["score"], 20)
        self.assertNotIn("rescued_by_review", out[0])

    @patch("jobbot.ranker.load_resume", return_value="profile")
    def test_failure_is_soft(self, _r):
        rows = self._scored()
        with patch("anthropic.Anthropic", side_effect=RuntimeError("down")):
            out = drop_review.review_dropped(rows, threshold=50)
        self.assertEqual([(r["job_id"], r["score"]) for r in out],
                         [(r["job_id"], r["score"]) for r in rows])

    def test_unranked_rows_pass_through(self):
        rows = [_row("x"), _row("y")]
        self.assertEqual(drop_review.review_dropped(rows, threshold=50), rows)


class TestStoreDropped(unittest.TestCase):
    def test_dropped_rows_keep_descriptions_and_kept_rows_leave(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "dropped.jsonl"
            n = drop_review.store_dropped([_row("a", score=10, description="full text", score_reason="r"),
                                           _row("b", score=90)], threshold=50, path=path)
            self.assertEqual(n, 1)
            stored = json.loads(path.read_text().splitlines()[0])
            self.assertEqual((stored["job_id"], stored["description"]), ("a", "full text"))
            # Next night "a" is rescued / kept: it leaves the dropped store.
            drop_review.store_dropped([_row("a", score=60)], threshold=50, path=path)
            self.assertEqual(path.read_text(), "")


class TestBriefRescued(unittest.TestCase):
    def test_lists_rescued_jobs_from_this_run(self):
        ctx = C.RunContext(run_id="20260928-033000", mode="clean")
        summary = {"at": "2026-09-28T11:00:00+00:00", "reviewed": 5, "agreed": 4, "rescue_capped": 0,
                   "failed": 0, "rescues": [{"company": "Palantir", "title": "Platform Engineer",
                                             "original_score": 0, "score": 62, "reason": "missing-info"}]}
        text = "\n".join(brief._rescued_section(ctx, summary))
        self.assertIn("Rescued by review: 1", text)
        self.assertIn("Palantir — Platform Engineer: 0 → 62", text)

    def test_stale_summary_is_ignored(self):
        ctx = C.RunContext(run_id="20260928-033000", mode="clean")
        self.assertEqual(brief._rescued_section(ctx, {"at": "2026-09-20T11:00:00+00:00", "rescues": []}), [])

    def test_default_path_is_not_read_under_tests(self):
        self.assertIsNone(drop_review.last_summary())


class TestOpenEndedGraduationWindow(unittest.TestCase):
    """A "graduation date in December <year> or later" window was read as
    excluding a later internship graduation. Later than December includes it."""

    def test_rule_states_the_comparison(self):
        rules = ranker.candidate_rules()
        self.assertIn(f'"graduating December {INTERN_YEAR - 1} or later" INCLUDES the candidate', rules)
        self.assertIn(f"{INTERN_GRAD} is AFTER December {INTERN_YEAR - 1}", rules)


if __name__ == "__main__":
    unittest.main()
