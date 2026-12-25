"""The do-not-apply list (profile/do_not_apply.jsonl) and its use in build_slices.

Every test points `do_not_apply.PATH` at a temp file; nothing here reads or
writes the real profile/.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobbot import do_not_apply as dna
from jobbot.do_not_apply import Entry
from jobbot.orchestrator import contracts
from jobbot.orchestrator.contracts import RunContext
from jobbot.orchestrator.phases import apply

GH = "https://job-boards.greenhouse.io/acme/jobs/1"
AS = "https://jobs.ashbyhq.com/acme/abc/application"


def _row(jid, company, title="Software Engineer", url=GH, score=80):
    return {"job_id": jid, "company": company, "title": title, "apply_url": url, "score": score}


class _TempList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "profile" / "do_not_apply.jsonl"
        p = patch.object(dna, "PATH", self.path)
        p.start()
        self.addCleanup(p.stop)

    def lines(self):
        return [json.loads(l) for l in self.path.read_text().splitlines() if l.strip()]


class TestStore(_TempList):
    def test_missing_file_is_empty(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(dna.entries(), [])
        self.assertIsNone(dna.find("Palantir"))

    def test_add_creates_parent_and_assigns_ids(self):
        a = dna.add("Palantir", reason="defence", source="telegram P14")
        b = dna.add(title_phrases=["Quant", "quantitative"])
        self.assertEqual((a.id, b.id), ("B1", "B2"))
        self.assertTrue(self.path.exists())
        ev = self.lines()[0]
        self.assertEqual(ev["op"], "add")
        self.assertEqual(ev["id"], "B1")
        self.assertEqual(ev["company"], "Palantir")
        self.assertEqual(ev["title_phrases"], [])
        self.assertEqual(ev["reason"], "defence")
        self.assertEqual(ev["source"], "telegram P14")
        self.assertTrue(ev["added_at"])
        self.assertEqual([e.id for e in dna.entries()], ["B1", "B2"])
        self.assertEqual(dna.entries()[1].title_phrases, ["quant", "quantitative"])

    def test_remove_replays_and_ids_never_reused(self):
        dna.add("Palantir")
        dna.add("Stripe")
        self.assertTrue(dna.remove("B2", source="telegram P19"))
        self.assertEqual([e.id for e in dna.entries()], ["B1"])
        self.assertEqual(self.lines()[-1]["op"], "remove")
        self.assertEqual(self.lines()[-1]["source"], "telegram P19")
        self.assertFalse(dna.remove("B2"))    # already removed: nothing written
        self.assertFalse(dna.remove("B99"))
        self.assertEqual(len(self.lines()), 3)
        self.assertEqual(dna.add("Stripe").id, "B3")
        self.assertTrue(dna.remove("B1"))
        self.assertEqual([e.id for e in dna.entries()], ["B3"])

    def test_duplicate_add_returns_existing_without_writing(self):
        first = dna.add("Palantir")
        again = dna.add("  PALANTIR, Inc. ")
        self.assertEqual(again.id, first.id)
        both = dna.add("Stripe", ["sales", "Sales"])
        self.assertEqual(both.title_phrases, ["sales"])
        self.assertEqual(dna.add("stripe", ["SALES"]).id, both.id)
        self.assertEqual(len(self.lines()), 2)
        # Different phrase set is a different entry.
        self.assertNotEqual(dna.add("Stripe").id, both.id)
        self.assertEqual(dna.find("Stripe", ["sales"]).id, both.id)
        self.assertIsNone(dna.find("Stripe", ["marketing"]))

    def test_value_errors(self):
        with self.assertRaises(ValueError):
            dna.add()
        with self.assertRaises(ValueError):
            dna.add("   ", ["", "  ", "--"])
        with self.assertRaises(ValueError):
            dna.add(title_phrases=["ml"])
        with self.assertRaises(ValueError):
            dna.add("Stripe", ["sales", "QA."])    # normalises to "qa": too short
        self.assertFalse(self.path.exists())

    def test_string_phrase_is_one_phrase(self):
        e = dna.add(title_phrases="quant")
        self.assertEqual(e.title_phrases, ["quant"])

    def test_corrupt_lines_skipped(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            '{"op":"add","id":"B1","company":"Palantir","title_phrases":[]}\n'
            "not json at all\n"
            "[1, 2]\n"
            '{"op":"add","company":"no id"}\n'
            '{"op":"frobnicate","id":"B1"}\n'
            '{"op":"add","id":"B4","company":"","title_phrases":[]}\n'
            '\n'
            '{"op":"add","id":"B2","company":"Str',   # torn last line, no newline
            encoding="utf-8",
        )
        self.assertEqual([e.id for e in dna.entries()], ["B1"])
        # Ids continue past every id ever written, even inert ones.
        e = dna.add("Stripe")
        self.assertEqual(e.id, "B5")
        self.assertEqual([x.id for x in dna.entries()], ["B1", "B5"])

    def test_explicit_path_overrides_global(self):
        other = Path(self.tmp.name) / "other.jsonl"
        dna.add("Palantir", path=other)
        self.assertEqual(dna.entries(), [])
        self.assertEqual([e.company for e in dna.entries(other)], ["Palantir"])


class TestMatching(unittest.TestCase):
    def blocks(self, entry, company="", title=""):
        return dna.matches({"company": company, "title": title}, entry)

    def test_company_normalisation(self):
        e = Entry("B1", company="Palantir")
        for name in ["Palantir", "palantir", "Palantir Technologies",
                     "Palantir Technologies Inc.", "PALANTIR, INC."]:
            self.assertTrue(self.blocks(e, name), name)
        self.assertFalse(self.blocks(e, "Palantirx"))
        self.assertFalse(self.blocks(e, ""))
        self.assertTrue(self.blocks(Entry("B2", company="DoorDash"), "DoorDash USA"))
        self.assertTrue(self.blocks(Entry("B2", company="DoorDash USA"), "DoorDash"))
        self.assertFalse(self.blocks(Entry("B3", company="Door"), "DoorDash"))
        self.assertTrue(self.blocks(Entry("B3", company="Door"), "Door Labs"))

    def test_whole_word_title_phrases(self):
        e = Entry("B1", title_phrases=["quant"])
        self.assertTrue(self.blocks(e, "Acme", "Quant Developer"))
        self.assertTrue(self.blocks(e, "Acme", "Sr. Quant - Trading"))
        self.assertTrue(self.blocks(e, "Acme", "Quant"))
        self.assertFalse(self.blocks(e, "Acme", "Quantum Engineer"))
        self.assertFalse(self.blocks(e, "Acme", "Quantitative Analyst"))
        self.assertFalse(self.blocks(e, "Acme", ""))

    def test_multi_word_phrase_and_or(self):
        e = Entry("B1", title_phrases=["machine learning", "quantitative"])
        self.assertTrue(self.blocks(e, "A", "Machine-Learning Engineer"))
        self.assertTrue(self.blocks(e, "A", "Quantitative Analyst"))
        self.assertFalse(self.blocks(e, "A", "Machine Engineer, Learning Systems"))

    def test_combined_entry_needs_both(self):
        e = Entry("B1", company="Stripe", title_phrases=["sales"])
        self.assertTrue(self.blocks(e, "Stripe", "Sales Engineer"))
        self.assertFalse(self.blocks(e, "Stripe", "Software Engineer"))
        self.assertFalse(self.blocks(e, "Plaid", "Sales Engineer"))

    def test_empty_entry_matches_nothing(self):
        self.assertFalse(self.blocks(Entry("B1"), "Anything", "Anything"))

    def test_blocked_by_and_filter_rows(self):
        active = [Entry("B1", company="Palantir"), Entry("B2", title_phrases=["quant"])]
        rows = [_row("1", "Palantir Technologies"), _row("2", "Acme", "Quant Dev"),
                _row("3", "Acme", "Quantum Engineer"), _row("4", "Stripe")]
        self.assertEqual(dna.blocked_by(rows[0], active).id, "B1")
        self.assertIsNone(dna.blocked_by(rows[3], active))
        kept, dropped = dna.filter_rows(rows, active)
        self.assertEqual([r["job_id"] for r in kept], ["3", "4"])
        self.assertEqual([(r["job_id"], e.id) for r, e in dropped], [("1", "B1"), ("2", "B2")])
        kept, dropped = dna.filter_rows(rows, [])
        self.assertEqual((kept, dropped), (rows, []))

    def test_describe(self):
        self.assertEqual(dna.describe(Entry("B1", company="Palantir")), 'company "Palantir"')
        self.assertEqual(dna.describe(Entry("B2", title_phrases=["quant", "quantitative"])),
                         'titles "quant", "quantitative"')
        self.assertEqual(dna.describe(Entry("B3", company="Stripe", title_phrases=["sales"])),
                         'company "Stripe" + titles "sales"')


class TestSourceHygiene(unittest.TestCase):
    def test_never_touches_the_application_record_or_a_shell(self):
        src = Path(dna.__file__).read_text(encoding="utf-8")
        for bad in ["sent.jsonl", "notify", "subprocess", "eval(", "exec(", "os.system"]:
            self.assertNotIn(bad, src, bad)


class TestBuildSlices(_TempList):
    def setUp(self):
        # Every profile: these tests route internships; a full-time-only
        # setting is tested in test_orchestrator_apply.
        _profiles = mock.patch("jobbot.personal_config.APPLY_PROFILES", ("internship", "full_time"))
        _profiles.start()
        self.addCleanup(_profiles.stop)
        super().setUp()
        self.runs = Path(self.tmp.name) / "runs"
        self.queue = Path(self.tmp.name) / "data" / "personal_applications.jsonl"
        self.queue.parent.mkdir(parents=True)
        self.queue.write_text('{"job_id": "q"}\n', encoding="utf-8")
        for p in [
            patch.object(contracts, "RUNS", self.runs),
            patch.object(contracts, "QUEUE", self.queue),
            patch.object(contracts, "SENT", Path(self.tmp.name) / "sent.jsonl"),
            # Every fixture row shares the `acme` board slug, which the
            # per-company cap (tests/test_slice_selection.py) reads as one company.
            patch("jobbot.personal_config.MAX_APPS_PER_COMPANY", 10**6),
            patch.object(apply, "STAGGER_SEC", 0),
            patch("jobbot.attempts.blocked_keys", return_value=set()),
            patch("jobbot.run_personal._drop_already_applied", side_effect=lambda rows: rows),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(apply._DO_NOT_APPLY.clear)
        self.rows = [
            _row("p1", "Palantir Technologies Inc.", url=GH),
            _row("p2", "Palantir", url=AS),
            _row("q1", "Jane Street", "Quant Developer", url=AS),
            _row("k1", "Acme", url=GH),
            _row("k2", "Quantum Labs", "Quantum Engineer", url=AS),
        ]

    def dropped_file(self, run_id="r1"):
        return contracts.run_dir(run_id) / "do_not_apply_dropped.jsonl"

    def test_blocked_rows_absent_and_listed(self):
        dna.add("Palantir")
        dna.add(title_phrases=["quant"])
        before = self.queue.read_bytes()
        mtime = os.stat(self.queue).st_mtime_ns

        slices = apply.build_slices(RunContext("r1", queue_rows=list(self.rows)))

        ids = {r["job_id"] for rows in slices.values() for r in rows}
        self.assertEqual(ids, {"k1", "k2"})
        for f in contracts.slices_dir("r1").glob("*.jsonl"):
            for line in f.read_text().splitlines():
                self.assertIn(json.loads(line)["job_id"], {"k1", "k2"})
        dropped = [json.loads(l) for l in self.dropped_file().read_text().splitlines()]
        self.assertEqual(sorted(d["job_id"] for d in dropped), ["p1", "p2", "q1"])
        p1 = next(d for d in dropped if d["job_id"] == "p1")
        self.assertEqual(p1, {"job_id": "p1", "company": "Palantir Technologies Inc.",
                              "title": "Software Engineer", "portal": "greenhouse",
                              "entry_id": "B1", "entry": 'company "Palantir"'})
        q1 = next(d for d in dropped if d["job_id"] == "q1")
        self.assertEqual((q1["portal"], q1["entry"]), ("ashby", 'titles "quant"'))
        # Not in slices/, which the brief globs.
        self.assertEqual(self.dropped_file().parent, contracts.slices_dir("r1").parent)
        # The queue file is never written.
        self.assertEqual(self.queue.read_bytes(), before)
        self.assertEqual(os.stat(self.queue).st_mtime_ns, mtime)

    def test_no_list_no_dropped_file(self):
        slices = apply.build_slices(RunContext("r1", queue_rows=list(self.rows)))
        self.assertEqual(sum(len(v) for v in slices.values()), 5)
        self.assertFalse(self.dropped_file().exists())
        self.assertEqual(apply._do_not_apply_notes("r1"), [])

    def test_profile_keeps_only_that_application_profile(self):
        intern = dict(_row("i1", "Acme", "ML Engineer Intern"), job_type="internship")
        rows = list(self.rows) + [intern]
        only = apply.build_slices(RunContext("r1", queue_rows=list(rows), profile="internship"))
        self.assertEqual({r["job_id"] for v in only.values() for r in v}, {"i1"})
        none = apply.build_slices(RunContext("r1", queue_rows=list(rows), profile="full_time"))
        self.assertNotIn("i1", {r["job_id"] for v in none.values() for r in v})
        every = apply.build_slices(RunContext("r1", queue_rows=list(rows)))
        self.assertEqual(sum(len(v) for v in every.values()), 6)

    def test_removed_entry_no_longer_blocks(self):
        e = dna.add("Palantir")
        dna.remove(e.id)
        slices = apply.build_slices(RunContext("r1", queue_rows=list(self.rows)))
        self.assertEqual(sum(len(v) for v in slices.values()), 5)

    def test_corrupt_list_blocks_what_it_can(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('garbage\n{"op":"add","id":"B1","company":"Acme","title_phrases":[]}\n{bad',
                             encoding="utf-8")
        slices = apply.build_slices(RunContext("r1", queue_rows=list(self.rows)))
        ids = {r["job_id"] for rows in slices.values() for r in rows}
        self.assertNotIn("k1", ids)
        self.assertEqual(len(ids), 4)

    def test_unreadable_list_does_not_crash_and_blocks_nothing(self):
        self.path.mkdir(parents=True)   # a directory where the file should be
        slices = apply.build_slices(RunContext("r1", queue_rows=list(self.rows)))
        self.assertEqual(sum(len(v) for v in slices.values()), 5)
        self.assertFalse(self.dropped_file().exists())
        notes = apply._do_not_apply_notes("r1")
        self.assertEqual(len(notes), 1)
        self.assertIn("unreadable", notes[0])

    def test_filter_exception_does_not_crash(self):
        with patch.object(dna, "filter_rows", side_effect=RuntimeError("boom")):
            slices = apply.build_slices(RunContext("r1", queue_rows=list(self.rows)))
        self.assertEqual(sum(len(v) for v in slices.values()), 5)
        self.assertIn("boom", apply._do_not_apply_notes("r1")[0])

    def _fake_agents(self):
        async def run_agent(**kw):
            return SimpleNamespace(ok=True, error="", text="")

        p = patch.object(apply, "agents", SimpleNamespace(run_agent=run_agent,
                                                          extract_json=lambda t: None))
        p.start()
        self.addCleanup(p.stop)

    def test_run_notes_the_count(self):
        self._fake_agents()
        dna.add("Palantir")
        res = asyncio.run(apply.run(RunContext("r1", queue_rows=list(self.rows))))
        self.assertEqual(res.counts["rows"], 3)
        self.assertTrue(any("do-not-apply list removed 2 queued job(s)" in n for n in res.notes),
                        res.notes)
        self.assertNotIn("r1", apply._DO_NOT_APPLY)

    def test_everything_blocked_is_skipped_with_the_note(self):
        self._fake_agents()
        dna.add(title_phrases=["software engineer"])
        dna.add(title_phrases=["quant"])
        dna.add(title_phrases=["quantum"])
        res = asyncio.run(apply.run(RunContext("r1", queue_rows=list(self.rows))))
        self.assertEqual(res.status, "skipped")
        self.assertTrue(any("removed 5 queued job(s)" in n for n in res.notes), res.notes)

    def test_run_notes_an_unreadable_list(self):
        self._fake_agents()
        self.path.mkdir(parents=True)
        res = asyncio.run(apply.run(RunContext("r1", queue_rows=list(self.rows))))
        self.assertEqual(res.counts["rows"], 5)
        self.assertTrue(any("unreadable" in n for n in res.notes), res.notes)


if __name__ == "__main__":
    unittest.main()
