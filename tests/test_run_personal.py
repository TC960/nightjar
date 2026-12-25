"""Tests for the discovery entrypoint (run_personal) — specifically deduplication.

Discovery has no spreadsheet of past postings to dedupe against, so it
dedupes within the run instead. Without this, one opening
reachable from two boards (or listed under several locations) becomes two
applications to the same role.
"""

from __future__ import annotations

import unittest

from jobbot import run_personal


def _row(company: str, title: str, location: str, apply_url: str) -> dict:
    return {
        "company": company,
        "title": title,
        "location": location,
        "apply_url": apply_url,
    }


class TestDedup(unittest.TestCase):
    def test_keeps_distinct_roles(self):
        rows = [
            _row("Lyft", "SWE Intern", "San Francisco", "https://x.com/a"),
            _row("Lyft", "Data Science Intern", "San Francisco", "https://x.com/b"),
            _row("Acme", "SWE Intern", "San Francisco", "https://x.com/c"),
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 3)

    def test_collapses_exact_repeat(self):
        row = _row("Initech", "Intern, Software Engineer", "Boston", "https://x.com/a")
        self.assertEqual(len(run_personal._dedup([row, dict(row)])), 1)

    def test_collapses_same_role_listed_under_two_locations(self):
        rows = [
            _row("Lyft", "DS Intern, Algorithms", "San Francisco", "https://x.com/same"),
            _row("Lyft", "DS Intern, Algorithms", "New York", "https://x.com/same"),
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 1)

    def test_collapses_per_office_requisitions(self):
        # One role opened as separate reqs per office: different city AND
        # different URL, so only the company|title key catches it. This is the
        # case that survived the watcher's two keys in a live run.
        rows = [
            _row("Lyft", "DS Intern, Algorithms", "San Francisco", "https://x.com/r1"),
            _row("Lyft", "DS Intern, Algorithms", "New York", "https://x.com/r2"),
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 1)

    def test_title_match_is_case_insensitive(self):
        rows = [
            _row("Lyft", "SWE Intern", "SF", "https://x.com/r1"),
            _row("lyft", "swe intern", "NY", "https://x.com/r2"),
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 1)

    def test_same_title_at_different_companies_is_not_a_duplicate(self):
        rows = [
            _row("Lyft", "SWE Intern", "SF", "https://x.com/r1"),
            _row("Acme", "SWE Intern", "SF", "https://x.com/r2"),
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 2)

    def test_collapses_cross_board_mirror(self):
        # Same opening surfaced via two boards: URLs differ, composite matches.
        rows = [
            _row("Acme", "SWE Intern", "SF", "https://boards.greenhouse.io/acme/1"),
            _row("Acme", "SWE Intern", "SF", "https://jobs.ashbyhq.com/acme/1"),
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 1)

    def test_first_occurrence_is_the_one_kept(self):
        first = _row("Lyft", "SWE Intern", "SF", "https://x.com/first")
        second = _row("Lyft", "SWE Intern", "SF", "https://x.com/second")
        kept = run_personal._dedup([first, second])
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["apply_url"], "https://x.com/first")

    def test_blank_fields_do_not_collapse_unrelated_rows(self):
        # Empty keys must not be treated as a match, or every row missing an
        # apply_url would collapse into one.
        rows = [
            _row("A Corp", "SWE Intern", "SF", ""),
            _row("B Corp", "DS Intern", "NY", ""),
        ]
        self.assertEqual(len(run_personal._dedup(rows)), 2)

    def test_empty_input(self):
        self.assertEqual(run_personal._dedup([]), [])

    def test_does_not_mutate_input(self):
        rows = [_row("Lyft", "SWE Intern", "SF", "https://x.com/a")]
        snapshot = [dict(r) for r in rows]
        run_personal._dedup(rows)
        self.assertEqual(rows, snapshot)


if __name__ == "__main__":
    unittest.main()
