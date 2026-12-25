"""ATS keyword tailoring (docs/ats-keywords.md).

The diff guard is the point of this file: a tailored .tex must be byte-identical
to its base outside the Skills section, and no word outside the reviewed pool
may reach the Skills section. Nothing here touches the network, Telegram, the
real out/ or data/ directories, or anyone's resume sources: the pool and core
are the fictional example profile's (profile.example/skills_*.yml) and every
resume is a fixture written to a temp dir.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from profiles import use_profile

from jobbot import ats_keywords as A
from jobbot import profile, tailor

ALL_GATES = ("tex_outside_skills", "pool_only", "core_kept", "compiled", "one_page", "overfull_hbox",
             "skills_lines", "layout", "bottom_margin", "fonts", "text_outside_skills", "graduation")

HAS_TEX = all(shutil.which(b) or Path(f"/Library/TeX/texbin/{b}").exists()
              for b in ("latexmk",)) and all(shutil.which(b) for b in ("pdfinfo", "pdftotext"))


def grad(name: str) -> str:
    """The active profile's expected graduation for an application profile
    (the example's, or a fixture's where a class switches profile)."""
    return profile.application_profile(name)["expected_graduation"]


GROUPED_TEMPLATE = r"""% Software engineering (the default)
\input{resume-common}

\begin{document}

\makeresumeheader

\section{Education}

    \begin{twocolentry}{
        Expected @GRAD@
    }
        \textbf{Example State University}
    \end{twocolentry}

\section{Skills}
    \begin{onecolentry}
        \skillgroup{Languages}{Python, TypeScript, SQL}
    \end{onecolentry}
    \begin{onecolentry}
        \skillgroup{ML \& AI}{PyTorch, LangChain, OpenAI API, scikit-learn, Hugging Face}
    \end{onecolentry}
    \begin{onecolentry}
        \skillgroup{Infrastructure}{AWS, Docker, Spark}
    \end{onecolentry}
    \begin{onecolentry}
        \skillgroup{Web \& Data}{React, FastAPI, PostgreSQL}
    \end{onecolentry}

\section{Work Experience}
    \begin{onecolentry}
        \begin{highlights}
            \item Built a deduplication service with Kafka-free Python tooling on AWS, cutting the nightly job to 40 minutes.
            \item Applied machine learning to document classification in a university lab.
        \end{highlights}
    \end{onecolentry}

\section{Projects}
        \projecttitle{Trailmix}{React, FastAPI, Postgres}{https://x}{https://y}

\end{document}
"""


def grouped(profile_name: str = "internship") -> str:
    return GROUPED_TEMPLATE.replace("@GRAD@", grad(profile_name))


GROUPED = grouped("internship")

FLAT_TEMPLATE = r"""% Machine learning roles
\input{resume-common}
\begin{document}
\section{Education}
Expected @GRAD@
\section{Skills}
    \begin{onecolentry}
        Python, TypeScript, React, FastAPI, PyTorch, LLMs, SQL, PostgreSQL, AWS, Docker, Terraform
    \end{onecolentry}

\section{Work Experience}
Built things.
\end{document}
"""


def flat() -> str:
    return FLAT_TEMPLATE.replace("@GRAD@", grad("full_time"))


def skillsep() -> str:
    """Lists that share rendered lines through a separator macro."""
    return grouped("internship").replace(
        "\\skillgroup{Infrastructure}{AWS, Docker, Spark}\n    \\end{onecolentry}\n    \\begin{onecolentry}\n"
        "        \\skillgroup{Web \\& Data}",
        "\\skillgroup{Infrastructure}{AWS, Docker, Spark} \\skillsep \\skillgroup{Web \\& Data}")


#: Built from the example profile at import, for tests whose dates do not matter.
FLAT = flat()
SKILLSEP = skillsep()

POSTING = """Software Engineer, Platform
We build on Amazon Web Services with Kubernetes and Go. You know Python, Spark and SQL,
Postgres, Kafka and Terraform. Pytorch, machine learning or large language models a plus.
Spark joy on our R&D team; you will react quickly to incidents in our CI/CD pipelines."""


def cfg_for(tex_dir: Path, sources: dict[str, Path] | None = None, variants=("ml",),
            enabled: bool = True, **kw) -> tailor.Settings:
    return tailor.Settings(enabled=enabled, tex_dir=tex_dir,
                           sources=sources if sources is not None else {"full_time": tex_dir / "resume.tex"},
                           variants=tuple(variants), **kw)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pool = A.load_pool(approved_path=Path("/nonexistent/approved.yml"))
        cls.vocab = A.load_vocab(cls.pool)

    def match(self, text, company="Acme", title="Software Engineer"):
        return A.match_posting({"title": title, "company": company}, text, self.pool, self.vocab)


class TestProfileFiles(Base):
    def test_pool_and_core_come_from_the_profile(self):
        self.assertEqual(A._pool_file(), profile.path("skills_pool.yml"))
        self.assertEqual(A._core_file(), profile.path("skills_core.yml"))
        self.assertEqual(A._approved_file(), profile.path("skills_approved.yml"))
        self.assertTrue(self.pool)
        self.assertTrue({"Python", "PyTorch", "AWS", "Spark"} <= {t.name for t in self.pool})

    def test_a_profile_without_a_pool_tailors_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(A.load_pool(pool_path=Path(d) / "none.yml",
                                         approved_path=Path(d) / "none.yml"), [])
            bad = Path(d) / "bad.yml"
            bad.write_text("skills: [: not yaml", encoding="utf-8")
            self.assertEqual(A.load_pool(pool_path=bad, approved_path=Path(d) / "none.yml"), [])


class TestMatching(Base):
    def test_pool_and_vocab_are_disjoint(self):
        pool_spell = {s.lower() for t in self.pool for s in t.spellings}
        for t in self.vocab:
            self.assertFalse(any(s.lower() in pool_spell for s in t.spellings), t.name)

    def test_posting_keywords_and_spellings(self):
        m, u = self.match(POSTING)
        self.assertIn("AWS", m)
        self.assertEqual(m["AWS"]["spellings"], ["Amazon Web Services"])
        self.assertEqual(m["PostgreSQL"]["spellings"], ["Postgres"])
        self.assertEqual(m["LLMs"]["spellings"], ["large language models"])
        self.assertIn("PyTorch", m)
        self.assertIn("Machine Learning", m)
        self.assertIn("Spark", m)      # "Python, Spark and SQL" is a list
        for k in ("Kubernetes", "Go", "Kafka", "Terraform"):
            self.assertIn(k, u)
            self.assertNotIn(k, m)

    def test_ordinary_words_are_not_skills(self):
        m, u = self.match("Spark joy on our R&D team. You react quickly to alerts. Click the modal dialog.")
        for k in ("Spark", "React"):
            self.assertNotIn(k, m, k)
        self.assertNotIn("R", u)

    def test_listed_short_terms_count(self):
        m, u = self.match("Tools: Spark, Python. Languages: C/C++, R.")
        for k in ("Spark", "Python"):
            self.assertIn(k, m, k)
        for k in ("C", "C++", "R"):    # report-only context terms obey the same rule
            self.assertIn(k, u, k)

    def test_boundaries(self):
        m, u = self.match("We use PostgreSQL, GitHub and PySpark.")
        self.assertNotIn("SQL", m)     # not inside PostgreSQL
        self.assertNotIn("Spark", m)   # not inside PySpark
        self.assertIn("GitHub", u)
        self.assertNotIn("Git", u)     # not inside GitHub

    def test_only_pool_spellings_are_recorded(self):
        # Rule 1: the posting's raw text never reaches the resume, only the
        # pool name/alias it matched.
        m, _ = self.match("Experience with Amazon-Web-Services, React.js and PYTORCH.")
        pool_spellings = {s for t in self.pool for s in t.spellings}
        for rec in m.values():
            for s in rec["spellings"]:
                self.assertIn(s, pool_spellings)
        self.assertEqual(m["AWS"]["spellings"], ["Amazon Web Services"])
        self.assertEqual(m["PyTorch"]["spellings"], ["PyTorch"])
        self.assertEqual(m["React"]["spellings"], ["React.js"])
        t = A.tailor_tex(GROUPED, m, self.pool)
        self.assertIn("AWS (Amazon Web Services)", t.tex)
        self.assertIn("React (React.js)", t.tex)
        self.assertNotIn("Amazon-Web-Services", t.tex)
        self.assertNotIn("PYTORCH", t.tex)
        self.assertEqual(A.foreign_skill_words(t.skills_before, t.skills_after, self.pool), [])

    def test_company_name_is_not_a_skill(self):
        m, _ = self.match("Docker is hiring. Python a plus.", company="Docker")
        self.assertNotIn("Docker", m)
        self.assertIn("Python", m)


class TestDiffGuard(Base):
    def _check(self, base, text):
        m, u = self.match(text)
        t = A.tailor_tex(base, m, self.pool)
        self.assertIsNotNone(t)
        # Byte-identical outside the Skills section, computed independently of
        # outside_skills_identical().
        head = base.index(r"\section{Skills}")
        nxt_base = base.index(r"\section", head + 5)
        nxt_new = t.tex.index(r"\section", head + 5)
        self.assertEqual(base[:head], t.tex[:head])
        self.assertEqual(base[nxt_base:], t.tex[nxt_new:])
        self.assertTrue(A.outside_skills_identical(base, t.tex))
        # No token outside the pool (or the base section) reached Skills.
        self.assertEqual(A.foreign_skill_words(t.skills_before, t.skills_after, self.pool), [])
        before = set(A._words(t.skills_before))
        words = set(A._words(t.skills_after))
        for k in u:
            if k.lower() not in before:
                self.assertNotIn(k.lower(), words)
        return t

    def test_grouped_resume(self):
        t = self._check(GROUPED, POSTING)
        self.assertIn(r"\skillgroup{Languages}{Python, SQL, TypeScript}", t.tex)
        self.assertIn("AWS (Amazon Web Services), Spark, Docker", t.tex)
        self.assertIn("PostgreSQL (Postgres)", t.tex)
        self.assertIn("LLMs (large language models)", t.skills_after)   # added, posting spelling
        self.assertIn("{PyTorch", t.skills_after)  # case-only difference: the resume's spelling kept
        self.assertNotIn("Pytorch", t.skills_after)
        self.assertNotIn("Kafka", t.skills_after)   # in the experience bullet, not a pool skill
        self.assertEqual(t.added, ["Machine Learning", "LLMs (large language models)"])

    def test_flat_resume(self):
        t = self._check(FLAT, POSTING)
        body = t.skills_after.strip()
        # AWS is the posting's first skill, written the posting's way.
        self.assertTrue(body.split("\n")[1].strip().startswith(
            "AWS (Amazon Web Services), Python, Spark, SQL, PostgreSQL (Postgres)"), body)
        # A base item outside the pool stays where it was, untouched.
        self.assertTrue(body.split("\n")[1].strip().endswith("Docker, Terraform"), body)

    def test_front_loading_is_in_posting_order(self):
        m, _ = self.match("Docker, then AWS and Spark.")
        t = A.tailor_tex(GROUPED, m, self.pool)
        self.assertIn(r"\skillgroup{Infrastructure}{Docker, AWS, Spark}", t.tex)

    def test_nothing_matched_means_nothing_changes(self):
        m, _ = self.match("We value kindness and curiosity.")
        t = A.tailor_tex(GROUPED, m, self.pool)
        self.assertEqual(t.tex, GROUPED)

    def test_swap_drops_only_unrequested_items_and_never_grows_a_group(self):
        m, _ = self.match("Machine learning, LLMs and PyTorch.", title="Machine Learning Engineer")
        t = A.tailor_tex(GROUPED, m, self.pool, swap=True)
        self.assertTrue(t.added)
        before = {sl.label: sl for sl in A.skill_lists(GROUPED)}
        for sl in A.skill_lists(t.tex):
            self.assertLessEqual(len(", ".join(sl.items)), len(", ".join(before[sl.label].items)))
        for d in t.dropped:
            self.assertFalse(set(x.name for x in A.item_terms(d, self.pool)) & set(m), d)
        self.assertLessEqual(len(t.dropped), 2 * len(t.added))
        self.assertEqual(A.foreign_skill_words(t.skills_before, t.skills_after, self.pool), [])

    def test_every_fixture_shape(self):
        m, _ = self.match(POSTING)
        for name, base in (("grouped", GROUPED), ("flat", FLAT), ("skillsep", SKILLSEP)):
            with self.subTest(fixture=name):
                self.assertNotEqual(A.skill_lists(base), [])
                for swap in (False, True):
                    t = A.tailor_tex(base, m, self.pool, swap=swap)
                    self.assertTrue(A.outside_skills_identical(base, t.tex))
                    self.assertEqual(A.foreign_skill_words(t.skills_before, t.skills_after, self.pool), [])


class TestSourcesOnDisk(Base):
    """pool-check and core-propose over a fixture source directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = Path(self.tmp.name)
        (self.src / "resume.tex").write_text(grouped("full_time"), encoding="utf-8")
        (self.src / "resume-ml.tex").write_text(FLAT, encoding="utf-8")
        (self.src / "resume-common.tex").write_text(_Fixture.COMMON, encoding="utf-8")

    def test_only_tex_files_with_a_skills_section_are_sources(self):
        self.assertEqual(sorted(A._source_texts(self.src)), ["resume-ml.tex", "resume.tex"])

    def test_pool_traces_to_the_sources(self):
        r = A.pool_check(self.src, self.pool)
        self.assertEqual(r["untraced"], [], "a pool skill appears in none of the resumes")
        self.assertIn("Terraform", r["uncovered"])   # listed, but no pool entry covers it
        invented = self.pool + A._terms_from(["Haskell"], "pool")
        self.assertEqual(A.pool_check(self.src, invented)["untraced"], ["Haskell"])

    def test_core_proposal_is_deterministic_and_well_formed(self):
        r = A.propose_core(self.src, self.pool, base_tex=self.src / "resume.tex")
        self.assertEqual(r, A.propose_core(self.src, self.pool, base_tex=self.src / "resume.tex"))
        self.assertEqual(r["sources"], 2)
        self.assertEqual(r["min_sources"], 2)  # three quarters of 2, rounded up
        self.assertTrue(set(r["core"]) <= {t.name for t in self.pool})
        self.assertTrue(all(r["breadth"][k] >= 2 for k in r["wide"]))
        self.assertEqual(r["lead"][:2], ["Python", "TypeScript"])
        self.assertIn("Docker", r["wide"])
        self.assertNotIn("Spark", r["wide"])  # only one of the two resumes lists it
        self.assertEqual(A.propose_core(self.src, self.pool)["lead"], [])  # no base given

    def test_breadth_counts_resumes(self):
        A._BREADTH.pop(str(self.src), None)
        b = A.skill_breadth(self.src, self.pool)
        self.assertEqual(b["Python"], 2)
        self.assertEqual(b["Spark"], 1)
        self.assertEqual(A.skill_breadth(None, self.pool), {})


class TestApprovals(unittest.TestCase):
    def test_approved_skill_becomes_matchable_and_leaves_the_report(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "skills_approved.yml"
            before = A.load_pool(approved_path=path)
            vocab = A.load_vocab(before)
            m, u = A.match_posting({"title": "", "company": "X"}, "Kafka and Python.", before, vocab)
            self.assertIn("Kafka", u)
            self.assertNotIn("Kafka", m)
            self.assertTrue(A.approve_skill("Kafka", ["Apache Kafka"], "data", path=path))
            self.assertFalse(A.approve_skill("kafka", path=path))
            after = A.load_pool(approved_path=path)
            vocab = A.load_vocab(after)
            m, u = A.match_posting({"title": "", "company": "X"}, "Kafka and Python.", after, vocab)
            self.assertIn("Kafka", m)
            self.assertNotIn("Kafka", u)

    def test_malformed_approvals_fall_back_to_the_pool(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "skills_approved.yml"
            path.write_text("skills: [: not yaml", encoding="utf-8")
            self.assertEqual(len(A.load_pool(approved_path=path)),
                             len(A.load_pool(approved_path=Path(d) / "none.yml")))


class TestStoreAndBoards(unittest.TestCase):
    def test_store_merges_and_prunes(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "desc.jsonl"
            A.store_descriptions([{"job_id": "old", "description": "x"}], path, today="2026-08-01")
            A.store_descriptions([{"job_id": "new", "description": "y"}, {"job_id": "e", "description": ""}],
                                 path, today="2026-09-27")
            got = A._read_store(path)
            self.assertEqual(set(got), {"new"})

    def test_default_store_is_never_written_under_tests(self):
        with patch.object(A, "DESCRIPTIONS_PATH", Path("/nonexistent/should-not-write.jsonl")):
            self.assertEqual(A.store_descriptions([{"job_id": "a", "description": "b"}]), 0)

    def test_board_of(self):
        self.assertEqual(A.board_of("https://job-boards.greenhouse.io/acmeco/jobs/8171041"),
                         ("greenhouse", "acmeco", "8171041"))
        self.assertEqual(A.board_of("https://jobs.ashbyhq.com/acme%20widgets/00000000-0000-4000-8000-000000000003/application"),
                         ("ashby", "acme widgets", "00000000-0000-4000-8000-000000000003"))
        self.assertIsNone(A.board_of("https://boards.greenhouse.io/embed/job_app?token=8106224"))
        self.assertIsNone(A.board_of("https://acme.wd5.myworkdayjobs.com/x"))


class TestBaseForRow(unittest.TestCase):
    def setUp(self):
        self.cfg = cfg_for(Path("/src"), sources={"full_time": Path("/src/resume.tex"),
                                                  "internship": Path("/intern/resume-intern.tex")})

    def test_profile_source(self):
        base, why = A.base_for_row({"application_profile": "internship",
                                    "resume_pdf": "/p/resume-intern.pdf"}, self.cfg)
        self.assertEqual(why, "")
        self.assertEqual((base.profile, base.variant, base.tex, base.pdf),
                         ("internship", tailor.DEFAULT_VARIANT, Path("/intern/resume-intern.tex"),
                          Path("/p/resume-intern.pdf")))

    def test_configured_variant(self):
        base, why = A.base_for_row({"application_profile": "full_time", "resume_variant": "ml",
                                    "resume_pdf": "/out/resume-ml.pdf"}, self.cfg)
        self.assertEqual(why, "")
        self.assertEqual((base.variant, base.tex), ("ml", Path("/src/resume-ml.tex")))

    def test_full_time_variant_must_match_its_pdf(self):
        base, why = A.base_for_row({"application_profile": "full_time", "resume_variant": "ml",
                                    "resume_pdf": "/x/resume.pdf"}, self.cfg)
        self.assertIsNone(base)
        self.assertIn("resume-ml.pdf", why)

    def test_unconfigured_variant_name_builds_from_the_profile_source(self):
        # The text_outside_skills gate refuses it if the PDF is not that source's.
        base, _ = A.base_for_row({"application_profile": "internship", "resume_variant": "intern",
                                  "resume_pdf": "/p/resume-intern.pdf"}, self.cfg)
        self.assertEqual(base.tex, Path("/intern/resume-intern.tex"))

    def test_refusals(self):
        for row, needle in (
                ({"resume_pdf": "/p/resume.pdf"}, "application_profile"),
                ({"application_profile": "contract", "resume_pdf": "/p/r.pdf"}, "contract"),
                ({"application_profile": "internship", "resume_variant": "ml",
                  "resume_pdf": "/out/resume-ml.pdf"}, "variant")):
            with self.subTest(row=row):
                base, why = A.base_for_row(row, self.cfg)
                self.assertIsNone(base)
                self.assertIn(needle, why)

    def test_graduation_want(self):
        self.assertEqual(A.graduation_want("internship", self.cfg), grad("internship"))
        cfg = cfg_for(Path("/src"), graduation_text={"internship": "Class of 2028"})
        self.assertEqual(A.graduation_want("internship", cfg), "Class of 2028")
        self.assertEqual(A.graduation_want("no-such-profile", self.cfg), "")


class _Fixture(Base):
    """A self-contained resume (own resume-common.tex) under a temp dir."""

    COMMON = r"""\documentclass[10pt]{article}
\usepackage[margin=1in]{geometry}
\pagestyle{empty}
\newcommand{\skillgroup}[2]{\textbf{#1:} #2}
\newcommand{\skillsep}{ $\bullet$ }
\newcommand{\makeresumeheader}{}
\newcommand{\projecttitle}[4]{\textbf{#1} #2}
\newenvironment{onecolentry}{\par}{\par}
\newenvironment{twocolentry}[1]{\par #1\par}{\par}
\newenvironment{highlights}{\begin{itemize}}{\end{itemize}}
"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.intern_dir = root / "intern-src"
        self.src_dir = root / "src"
        self.out_root = root / "tailored"
        self.run_dir = root / "runs" / "r1"
        for d in (self.intern_dir, self.src_dir):
            d.mkdir(parents=True)
            (d / "resume-common.tex").write_text(self.COMMON, encoding="utf-8")
        (self.intern_dir / "resume-intern.tex").write_text(grouped("internship"), encoding="utf-8")
        (self.src_dir / "resume.tex").write_text(grouped("full_time"), encoding="utf-8")
        self.cfg = cfg_for(self.src_dir, sources={"internship": self.intern_dir / "resume-intern.tex",
                                                  "full_time": self.src_dir / "resume.tex"})
        self.desc = root / "desc.jsonl"
        self.desc.write_text("", encoding="utf-8")

    def base_pdf(self, d: Path, name: str) -> Path:
        pdf, err = A._compile_latex(d / f"{name}.tex")
        self.assertIsNotNone(pdf, err)
        return pdf

    def row(self, jid="gh-1", internship=True, pdf: Path | None = None):
        prof = {"application_profile": "internship"} if internship else \
            {"application_profile": "full_time", "resume_variant": tailor.DEFAULT_VARIANT}
        return {"job_id": jid, "company": "Acme", "title": "Software Engineer Intern",
                "description": POSTING, "resume_pdf": str(pdf or ""), **prof}

    def tailor(self, rows, **kw):
        return A.tailor_slices(self.run_dir, {"greenhouse": rows}, {"greenhouse": 10},
                               out_root=self.out_root, cfg=kw.pop("cfg", self.cfg),
                               descriptions_path=self.desc, pool=kw.pop("pool", self.pool),
                               vocab=self.vocab, run_id="r1", fetch_missing=False, **kw)


class TestBuildMocked(_Fixture):
    """Compile, page count and PDF text are mocked: runs everywhere."""

    def test_two_pages_on_every_rung_falls_back_to_the_base_resume(self):
        base = self.intern_dir / "resume-intern.pdf"
        base.write_bytes(b"%PDF base")

        def fake_compile(tex_path, **_):
            pdf = tex_path.with_suffix(".pdf")
            pdf.write_bytes(b"%PDF tailored")
            return pdf, ""

        text = f"Education\nExpected {grad('internship')}\nSkills\nPython\nWork Experience\nBuilt\n"
        with patch.object(A, "_compile_latex", side_effect=fake_compile), \
                patch.object(A, "_page_count", return_value=2), \
                patch.object(A, "_pdftotext", return_value=text):
            new, summary = self.tailor([self.row(pdf=base)])
        r = new["greenhouse"][0]
        self.assertEqual(r["resume_pdf"], str(base))           # base kept
        self.assertEqual(r["ats_keywords"]["status"], "fallback")
        self.assertEqual(summary["fallback"], 1)
        self.assertEqual(list(self.out_root.glob("*/*.pdf")), [])  # nothing unrecorded left
        self.assertEqual(A.tailored_violations(self.run_dir, new["greenhouse"], self.out_root), [])

    def test_a_crash_mid_build_leaves_no_unrecorded_file(self):
        base = self.intern_dir / "resume-intern.pdf"
        base.write_bytes(b"%PDF base")

        def crash(row, *a, **k):
            d = self.out_root / A.slug(row["job_id"])
            d.mkdir(parents=True, exist_ok=True)
            (d / "resume-intern.pdf").write_bytes(b"%PDF half-built")
            raise RuntimeError("boom")

        with patch.object(A, "build_for_row", side_effect=crash):
            new, summary = self.tailor([self.row(pdf=base)])
        self.assertEqual(new["greenhouse"][0]["resume_pdf"], str(base))
        self.assertEqual(summary["fallback"], 1)
        self.assertEqual(list(self.out_root.glob("*/*.pdf")), [])
        self.assertEqual(A.tailored_violations(self.run_dir, new["greenhouse"], self.out_root), [])

    def test_unmatched_keywords_are_reported_not_added(self):
        base = self.intern_dir / "resume-intern.pdf"
        base.write_bytes(b"%PDF base")
        with patch.object(A, "_compile_latex", return_value=(None, "no latex here")), \
                patch.object(A, "_pdftotext", return_value="Skills\nx\nWork Experience\n"):
            new, summary = self.tailor([self.row(pdf=base)])
        info = new["greenhouse"][0]["ats_keywords"]
        for k in ("Go", "Kafka", "Terraform"):
            self.assertIn(k, info["unmatched"])
            self.assertIn(k, summary["unmatched"])
        self.assertTrue(any("NOT in your skills pool" in n for n in A.summary_notes(summary)))

    def test_no_description_keeps_the_base(self):
        base = self.intern_dir / "resume-intern.pdf"
        base.write_bytes(b"%PDF base")
        row = dict(self.row(pdf=base), description="")
        new, summary = self.tailor([row])
        self.assertEqual(new["greenhouse"][0]["resume_pdf"], str(base))
        self.assertEqual(summary["skipped"], 1)

    def test_a_profile_without_a_source_keeps_the_base(self):
        base = self.intern_dir / "resume-intern.pdf"
        base.write_bytes(b"%PDF base")
        cfg = cfg_for(self.src_dir, sources={"full_time": self.src_dir / "resume.tex"})
        new, summary = self.tailor([self.row(pdf=base)], cfg=cfg)
        r = new["greenhouse"][0]
        self.assertEqual(r["resume_pdf"], str(base))
        self.assertEqual(r["ats_keywords"]["status"], "skipped")
        self.assertIn("internship", r["ats_keywords"]["reason"])

    def test_rows_beyond_the_ceiling_are_not_built(self):
        base = self.intern_dir / "resume-intern.pdf"
        base.write_bytes(b"%PDF base")
        rows = [dict(self.row(jid=f"gh-{i}", pdf=base), description="") for i in range(3)]
        new, summary = A.tailor_slices(self.run_dir, {"greenhouse": rows}, {"greenhouse": 1},
                                       out_root=self.out_root, cfg=self.cfg, descriptions_path=self.desc,
                                       pool=self.pool, vocab=self.vocab, fetch_missing=False)
        self.assertEqual(summary["skipped"], 1)
        self.assertNotIn("ats_keywords", new["greenhouse"][2])

    def test_real_out_dir_is_never_used_under_a_test_runner(self):
        rows = [self.row()]
        new, summary = A.tailor_slices(self.run_dir, {"greenhouse": rows}, {"greenhouse": 5})
        self.assertIs(new["greenhouse"], rows)
        self.assertTrue(any("test runner" in n for n in summary["notes"]))

    def test_off_unless_resume_tailoring_is_enabled(self):
        rows = [self.row()]
        for cfg in (tailor.Settings(), cfg_for(self.src_dir, enabled=False)):
            with self.subTest(cfg=cfg), patch.object(A, "build_for_row") as build:
                new, summary = self.tailor(rows, cfg=cfg)
                build.assert_not_called()
                self.assertIs(new["greenhouse"], rows)
                self.assertTrue(any("off" in n for n in summary["notes"]), summary["notes"])
        self.assertIsNone(A.run_manifest(self.run_dir))

    def test_no_sources_or_no_pool_keeps_every_base(self):
        rows = [self.row()]
        for kw in ({"cfg": cfg_for(self.src_dir, sources={}, variants=())}, {"pool": []}):
            with self.subTest(kw=list(kw)), patch.object(A, "build_for_row") as build:
                new, summary = self.tailor(rows, **kw)
                build.assert_not_called()
                self.assertIs(new["greenhouse"], rows)
                self.assertTrue(summary["notes"])

    def test_default_settings_come_from_search_yml(self):
        with patch.object(tailor, "settings", return_value=tailor.Settings()) as s:
            new, summary = A.tailor_slices(self.run_dir, {"greenhouse": [self.row()]}, {"greenhouse": 5},
                                           out_root=self.out_root, pool=self.pool, vocab=self.vocab,
                                           fetch_missing=False)
        s.assert_called()
        self.assertTrue(any("off" in n for n in summary["notes"]))


@unittest.skipUnless(HAS_TEX, "latexmk / pdfinfo / pdftotext not installed")
@use_profile("two_graduation_dates")
class TestBuildReal(_Fixture):
    """Real latexmk + pdfinfo + pdftotext on a self-contained fixture, on a
    profile whose internship and full-time graduation dates differ."""

    def test_intern_build_is_one_page_says_its_date_and_passes_the_invariant(self):
        base = self.base_pdf(self.intern_dir, "resume-intern")
        new, summary = self.tailor([self.row(pdf=base)])
        r = new["greenhouse"][0]
        self.assertEqual(r["ats_keywords"]["status"], "tailored", r["ats_keywords"])
        pdf = Path(r["resume_pdf"])
        self.assertEqual(pdf.name, "resume-intern.pdf")            # the employer sees this name
        self.assertEqual(pdf.parent.parent, self.out_root)
        self.assertEqual(A._page_count(pdf), 1)
        text = A._pdftotext(pdf)
        self.assertIn(f"Expected {grad('internship')}", text)
        self.assertNotIn(grad("full_time"), text)
        self.assertIn("Languages: Python, SQL, TypeScript", text)
        # The source's resume-common.tex was found through TEXINPUTS, not copied.
        self.assertFalse((pdf.parent / "resume-common.tex").exists())
        m = A.job_manifest("gh-1", self.out_root)
        # Every gate ran and passed on the build that was accepted.
        self.assertEqual(set(m["gates"]), set(ALL_GATES))
        self.assertTrue(all(g["pass"] for g in m["gates"].values()), m["gates"])
        self.assertEqual(m["gates"]["graduation"]["want"], grad("internship"))
        self.assertEqual(m["sha256"], A.sha256_file(pdf))
        self.assertEqual(m["size"], pdf.stat().st_size)
        self.assertEqual(m["profile"], "internship")
        self.assertEqual(m["include_dir"], str(self.intern_dir))
        self.assertIn("+", m["skills_diff"])
        self.assertEqual(A.tailored_violations(self.run_dir, new["greenhouse"], self.out_root), [])

        # A worker-row pointing at an unlisted file, a tampered file, a stray
        # file, and an internship row uploading a build of another profile's
        # base are all caught.
        stray = self.out_root / "gh-evil" / "resume.pdf"
        stray.parent.mkdir()
        stray.write_bytes(b"%PDF forged")
        v = A.tailored_violations(self.run_dir, new["greenhouse"] + [dict(r, job_id="x", resume_pdf=str(stray))],
                                  self.out_root)
        self.assertTrue(any("did not produce" in x for x in v))
        self.assertTrue(any("not a recorded build" in x for x in v))
        stray.unlink()
        v = A.tailored_violations(self.run_dir, [dict(r, application_profile="full_time")], self.out_root)
        self.assertTrue(any("internship profile's base" in x for x in v), v)
        pdf.write_bytes(pdf.read_bytes() + b"\n")
        v = A.tailored_violations(self.run_dir, new["greenhouse"], self.out_root)
        self.assertTrue(any("changed after it was built" in x for x in v))

    def test_full_time_build_says_its_date(self):
        base = self.base_pdf(self.src_dir, "resume")
        new, _ = self.tailor([self.row(internship=False, pdf=base)])
        r = new["greenhouse"][0]
        self.assertEqual(r["ats_keywords"]["status"], "tailored", r["ats_keywords"])
        self.assertEqual(Path(r["resume_pdf"]).name, "resume.pdf")
        self.assertIn(f"Expected {grad('full_time')}", A._pdftotext(Path(r["resume_pdf"])))

    def test_a_base_with_the_wrong_date_falls_back(self):
        # The internship profile must never upload a resume with the full-time date.
        (self.intern_dir / "resume-intern.tex").write_text(grouped("full_time"), encoding="utf-8")
        base = self.base_pdf(self.intern_dir, "resume-intern")
        new, _ = self.tailor([self.row(pdf=base)])
        r = new["greenhouse"][0]
        self.assertEqual(r["ats_keywords"]["status"], "fallback")
        self.assertIn(grad("internship"), r["ats_keywords"]["reason"])
        self.assertEqual(r["resume_pdf"], str(base))
        self.assertEqual(list(self.out_root.glob("*/*.pdf")), [])

    def test_a_drifted_source_falls_back(self):
        # The base PDF says something the .tex no longer does: never send that.
        base = self.base_pdf(self.intern_dir, "resume-intern")
        tex = self.intern_dir / "resume-intern.tex"
        tex.write_text(grouped().replace("cutting the nightly", "reducing the nightly"), encoding="utf-8")
        new, summary = self.tailor([self.row(pdf=base)])
        r = new["greenhouse"][0]
        self.assertEqual(r["ats_keywords"]["status"], "fallback")
        self.assertEqual(r["resume_pdf"], str(base))
        self.assertEqual(list(self.out_root.glob("*/*.pdf")), [])

    def test_real_two_pages_falls_back(self):
        filler = "\n".join(r"\item Line of filler text to overflow the page." for _ in range(60))
        big = grouped().replace(r"\item Built a", filler + "\n" + r"\item Built a")
        (self.intern_dir / "resume-intern.tex").write_text(big, encoding="utf-8")
        base = self.base_pdf(self.intern_dir, "resume-intern")
        new, _ = self.tailor([self.row(pdf=base)])
        r = new["greenhouse"][0]
        self.assertEqual(r["ats_keywords"]["status"], "fallback")
        self.assertEqual(r["resume_pdf"], str(base))


ML_POSTING = """Machine Learning Engineer. You bring machine learning depth:
LLMs and PyTorch in production, Python, and the OpenAI API."""


class TestCoreAndSwap(Base):
    """Core skills are never removed; swap drops only optional, unmentioned
    skills, least relevant first."""

    def core(self):
        return A.load_core(self.pool)

    def test_example_core_file_names_pool_skills(self):
        core = self.core()
        names = {t.name for t in self.pool}
        self.assertTrue(core)
        self.assertTrue(core <= names)
        self.assertIn("Python", core)
        self.assertNotIn("LangChain", core)

    def test_unknown_core_name_is_ignored_and_missing_file_keeps_everything(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "core.yml"
            p.write_text("core: [Python, Not A Skill]\n", encoding="utf-8")
            self.assertEqual(A.load_core(self.pool, p), {"Python"})
            everything = A.load_core(self.pool, Path(d) / "none.yml")
            self.assertEqual(everything, {t.name for t in self.pool})

    def test_core_is_never_removed_even_under_pressure(self):
        m, _ = self.match(ML_POSTING + " Kafka, Airflow, Go, React, Next.js, FastAPI, Flask, Node.js.",
                          title="Machine Learning Engineer")
        core = self.core()
        # A tight budget on every list forces as much dropping as the swap allows.
        budgets = {i: 10 for i in range(len(A.skill_lists(GROUPED)))}
        t = A.tailor_tex(GROUPED, m, self.pool, swap=True, core=core, budgets=budgets)
        self.assertEqual(A.core_missing(GROUPED, t.tex, self.pool, core), [])
        for sl in A.skill_lists(GROUPED):
            for item in sl.items:
                if A.is_core_item(item, self.pool, core):
                    self.assertIn(item.split(" (")[0], t.skills_after, item)
        for d in t.dropped:
            self.assertFalse(A.is_core_item(d, self.pool, core), d)
        # and nothing the posting names was dropped
        for d in t.dropped:
            self.assertFalse({x.name for x in A.item_terms(d, self.pool)} & set(m), d)

    def test_swap_drops_unmentioned_optional_skills_first_and_keeps_mentioned_ones(self):
        m, _ = self.match(ML_POSTING, title="Machine Learning Engineer")
        core = self.core()
        t = A.tailor_tex(GROUPED, m, self.pool, swap=True, core=core)
        self.assertTrue(t.added)
        self.assertTrue(t.dropped)
        # OpenAI API is optional but the posting names it: kept, and moved up.
        self.assertIn("OpenAI API", t.skills_after)
        self.assertNotIn("OpenAI API", t.dropped)
        # Dropped items come only from the unmentioned optional ones of the ML list.
        self.assertTrue(set(t.dropped) <= {"LangChain", "scikit-learn", "Hugging Face"}, t.dropped)
        # Items naming no pool skill have no affinity and go before a pool skill.
        self.assertEqual(t.dropped[0], "Hugging Face")
        self.assertEqual(A.foreign_skill_words(t.skills_before, t.skills_after, self.pool), [])
        self.assertTrue(A.outside_skills_identical(GROUPED, t.tex))

    def test_least_relevant_optional_goes_first(self):
        # ML list: LLMs, LangChain, OpenAI API are optional and share the
        # posting's category, so breadth decides: OpenAI API is on 1 resume;
        # LLMs and LangChain tie on 2 and the later one (LangChain) goes first.
        tex = GROUPED.replace("{PyTorch, LangChain, OpenAI API, scikit-learn, Hugging Face}",
                              "{PyTorch, LLMs, LangChain, OpenAI API}")
        m, _ = self.match("Machine learning and PyTorch.")
        breadth = {"LLMs": 2, "LangChain": 2, "OpenAI API": 1}
        base_len = len(", ".join(A.skill_lists(tex)[1].items))
        t = A.tailor_tex(tex, m, self.pool, swap=True, core=self.core(), breadth=breadth,
                         budgets={0: 999, 1: base_len, 2: 999, 3: 999})
        self.assertTrue(t.dropped)
        order = ["OpenAI API", "LangChain", "LLMs"]
        # whatever was dropped is a prefix of the least-relevant-first order
        self.assertEqual(t.dropped, order[:len(t.dropped)])

    def test_budget_lets_additions_fit_without_dropping(self):
        m, _ = self.match(ML_POSTING, title="Machine Learning Engineer")
        roomy = {i: 500 for i in range(4)}
        t = A.tailor_tex(GROUPED, m, self.pool, swap=True, core=self.core(), budgets=roomy)
        self.assertEqual(t.dropped, [])
        self.assertIn("Machine Learning", t.skills_after)

    def test_no_swap_never_drops(self):
        m, _ = self.match(ML_POSTING, title="Machine Learning Engineer")
        tight = {i: 20 for i in range(4)}
        t = A.tailor_tex(GROUPED, m, self.pool, swap=False, core=set(), budgets=tight)
        self.assertEqual(t.dropped, [])
        for sl in A.skill_lists(GROUPED):
            for item in sl.items:
                self.assertIn(item.split(" (")[0], t.skills_after)


class TestFormatGates(unittest.TestCase):
    """resume_gates on fixtures: every gate can fail."""

    TSV_HEAD = "level\tpage_num\tpar_num\tblock_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"

    def tsv(self, rows):
        out = [self.TSV_HEAD, "1\t1\t0\t0\t0\t0\t0\t0\t612\t792\t-1\t###PAGE###\n"]
        for x, y, w, text in rows:
            out.append(f"5\t1\t0\t0\t0\t0\t{x}\t{y}\t{w}\t10\t100\t{text}\n")
        return "".join(out)

    BASE = [(30, 50, 40, "Education"), (30, 62, 200, "Example State"), (500, 62, 78, "Expected"),
            (30, 90, 40, "Skills"),
            (30, 105, 50, "Languages:"), (85, 105, 200, "Python, SQL, TypeScript"),
            (30, 117, 30, "Data:"), (65, 117, 150, "PostgreSQL, Spark"),
            (30, 140, 60, "Work"), (95, 140, 60, "Experience"), (30, 155, 300, "Built things.")]

    def meas(self, rows, fonts=("A|Type 1|Custom|yes",)):
        from jobbot import resume_gates as G
        words = G.parse_tsv(self.tsv(rows))
        return G.measure(Path("x.pdf"), "Skills", "Work Experience", ["Languages", "Data"],
                         words=words, fonts=list(fonts))

    def compare(self, new_rows, base_over=(), new_over=(), fonts=("A|Type 1|Custom|yes",)):
        from jobbot import resume_gates as G
        return G.compare(self.meas(self.BASE), self.meas(new_rows, fonts), list(base_over), list(new_over))

    def test_identical_passes_everything(self):
        g = self.compare(list(self.BASE))
        self.assertTrue(all(v["pass"] for v in g.values()), g)
        self.assertEqual(set(g), {"overfull_hbox", "skills_lines", "layout", "bottom_margin", "fonts"})

    def test_measure_maps_lists_to_lines(self):
        m = self.meas(self.BASE)
        self.assertEqual(m.region, (3, 5))
        self.assertEqual(m.groups, [(0, 0), (1, 1)])

    def test_a_new_wrap_fails_skills_lines_and_layout(self):
        rows = [r for r in self.BASE if r[1] < 117] + [
            (30, 117, 50, "SQL"),  # Languages wrapped onto a second line
            (30, 129, 30, "Data:"), (65, 129, 150, "PostgreSQL, Spark"),
            (30, 152, 60, "Work"), (95, 152, 60, "Experience"), (30, 167, 300, "Built things.")]
        g = self.compare(rows)
        self.assertFalse(g["skills_lines"]["pass"])
        self.assertEqual(g["skills_lines"]["wrapped"], [0, 1])
        self.assertFalse(g["layout"]["pass"])
        self.assertFalse(g["bottom_margin"]["pass"])

    def test_a_shifted_heading_fails_layout(self):
        rows = [(x, y + (1.0 if t == "Work" or t == "Experience" else 0), w, t) for x, y, w, t in self.BASE]
        g = self.compare(rows)
        self.assertFalse(g["layout"]["pass"])
        self.assertIn("Work Experience", g["layout"]["first_diff"])
        self.assertTrue(g["skills_lines"]["pass"])

    def test_tiny_jitter_is_tolerated(self):
        rows = [(x + 0.2, y + 0.2, w, t) for x, y, w, t in self.BASE]
        self.assertTrue(self.compare(rows)["layout"]["pass"])

    def test_bottom_margin(self):
        rows = list(self.BASE) + [(30, 700, 100, "Extra")]
        g = self.compare(rows)
        self.assertFalse(g["bottom_margin"]["pass"])

    def test_fonts(self):
        g = self.compare(list(self.BASE), fonts=("A|Type 1|Custom|yes", "LMMono10-Regular|Type 1|Custom|yes"))
        self.assertFalse(g["fonts"]["pass"])
        self.assertEqual(g["fonts"]["added"], ["LMMono10-Regular|Type 1|Custom|yes"])

    def test_new_overfull_hbox_fails_but_one_the_base_has_does_not(self):
        g = self.compare(list(self.BASE), base_over=["in paragraph 10--12"],
                         new_over=["in paragraph 10--12", "in paragraph 21--22"])
        self.assertFalse(g["overfull_hbox"]["pass"])
        self.assertEqual(g["overfull_hbox"]["new"], ["in paragraph 21--22"])
        g = self.compare(list(self.BASE), base_over=["in paragraph 10--12"], new_over=["in paragraph 10--12"])
        self.assertTrue(g["overfull_hbox"]["pass"])

    def test_unmeasurable_fails_closed(self):
        from jobbot import resume_gates as G
        bad = G.Measure(error="pdftotext -tsv failed")
        g = G.compare(self.meas(self.BASE), bad, [], None)
        self.assertFalse(any(v["pass"] for v in g.values()), g)
        missing_label = G.measure(Path("x"), "Skills", "Work Experience", ["Languages", "Nope"],
                                  words=G.parse_tsv(self.tsv(self.BASE)), fonts=[])
        self.assertIsNone(missing_label.groups)

    def test_overfull_log_parsing(self):
        from jobbot import resume_gates as G
        log = ("Overfull \\hbox (3.2pt too wide) in paragraph at lines 21--22\n"
               "[]\\T1/bch/m/n/10 LLMs\n"
               "Overfull \\hbox (0.5pt too wide) detected at line 40\n"
               "Underfull \\hbox (badness 10000) in paragraph at lines 5--6\n")
        self.assertEqual(G.overfull_hboxes(log), ["in paragraph 21--22", "detected 40"])

    def test_pdffonts_parsing_drops_subset_prefix(self):
        from jobbot import resume_gates as G
        out = ("name                                 type              encoding         emb sub uni object ID\n"
               "------------------------------------ ----------------- ---------------- --- --- --- ---------\n"
               "SMHXYI+CharterBT-Bold                Type 1            Custom           yes yes yes     23  0\n"
               "ABCDEF+Foo                           CID Type 0C       Identity-H       yes yes yes     24  0\n"
               "QWERTY+CharterBT-Bold                Type 1            Custom           yes yes yes     40  0\n")
        self.assertEqual(G.parse_pdffonts(out), ["CharterBT-Bold|Type 1|Custom|yes",
                                                 "Foo|CID Type 0C|Identity-H|yes"])

    def test_skillsep_lists_share_lines(self):
        from jobbot import resume_gates as G
        rows = [(30, 90, 40, "Skills"),
                (30, 105, 50, "Languages:"), (85, 105, 60, "Python"), (150, 105, 5, "•"),
                (160, 105, 30, "ML:"), (195, 105, 380, "PyTorch, a very long list"),
                (30, 117, 100, "continues"), (140, 117, 5, "•"), (150, 117, 40, "Data:"), (195, 117, 50, "Spark"),
                (30, 140, 60, "Work"), (95, 140, 60, "Experience")]
        m = G.measure(Path("x"), "Skills", "Work Experience", ["Languages", "ML", "Data"],
                      words=G.parse_tsv(self.tsv(rows)), fonts=[])
        self.assertEqual(m.groups, [(0, 0), (0, 1), (1, 1)])
        self.assertEqual(m.owns_line_end, [False, False, True])
        b = G.budgets(m, [6, 30, 5])
        self.assertEqual(b[0], 6)      # shares its line: no slack to use
        self.assertEqual(b[1], 30)
        self.assertGreater(b[2], 5)    # the last list ends a line with room


class TestGatesInTheBuild(_Fixture):
    """A failing format gate sends the base resume and is recorded."""

    def _run(self, compare_results, pages=1):
        base = self.intern_dir / "resume-intern.pdf"
        base.write_bytes(b"%PDF base")
        from jobbot import resume_gates as G

        def fake_compile(tex_path, **_):
            pdf = tex_path.with_suffix(".pdf")
            pdf.write_bytes(b"%PDF tailored " + tex_path.read_bytes()[-40:])
            return pdf, ""

        text = f"Education\nExpected {grad('internship')}\nSkills\nPython\nWork Experience\nBuilt\n"
        results = iter(compare_results)

        def fake_compare(*a, **k):
            try:
                return next(results)
            except StopIteration:
                return compare_results[-1]

        ok = G.Measure(region=(1, 2), groups=[(0, 0)] * 4, owns_line_end=[True] * 4, char_w=5,
                       right_edge=500, lines=[G.Line(0, 0, 100, 10, "x")] * 3)
        with patch.object(A, "_compile_latex", side_effect=fake_compile), \
                patch.object(A, "_page_count", return_value=pages), \
                patch.object(A, "_pdftotext", return_value=text), \
                patch.object(G, "measure", return_value=ok), \
                patch.object(G, "read_log", return_value=""), \
                patch.object(G, "compare", side_effect=fake_compare):
            return self.tailor([self.row(pdf=base)], swap=True, core=A.load_core(self.pool))

    @staticmethod
    def gates(**fail):
        g = {k: {"pass": True} for k in ("overfull_hbox", "skills_lines", "layout", "bottom_margin", "fonts")}
        for k, v in fail.items():
            g[k] = {"pass": False, **v}
        return g

    def test_each_format_gate_failure_falls_back_to_the_base(self):
        for gate in ("overfull_hbox", "skills_lines", "layout", "bottom_margin", "fonts"):
            with self.subTest(gate=gate):
                new, summary = self._run([self.gates(**{gate: {"wrapped": [0]}})])
                r = new["greenhouse"][0]
                self.assertEqual(r["resume_pdf"], str(self.intern_dir / "resume-intern.pdf"))
                self.assertEqual(r["ats_keywords"]["status"], "fallback")
                self.assertIn(gate, summary["gates_failed"])
                self.assertTrue(any(gate in n for n in A.summary_notes(summary)))
                rm = A.run_manifest(self.run_dir)
                self.assertFalse(rm["entries"][0]["gates"][gate])
                self.assertIn(gate, rm["entries"][0]["gates_failed"])
                self.assertEqual(list(self.out_root.glob("*/*.pdf")), [])

    def test_two_pages_falls_back(self):
        new, summary = self._run([self.gates()], pages=2)
        self.assertEqual(new["greenhouse"][0]["ats_keywords"]["status"], "fallback")
        self.assertIn("one_page", summary["gates_failed"])

    def test_a_wrap_is_retried_smaller_and_then_accepted(self):
        new, summary = self._run([self.gates(skills_lines={"wrapped": [0, 1, 2, 3]}), self.gates()])
        r = new["greenhouse"][0]
        self.assertEqual(r["ats_keywords"]["status"], "tailored", r["ats_keywords"])
        m = A.job_manifest("gh-1", self.out_root)
        self.assertTrue(all(g["pass"] for g in m["gates"].values()))
        self.assertEqual(set(m["gates"]), set(ALL_GATES))
        built = [a for a in m["attempts"] if a.get("gates")]
        self.assertEqual(built[0]["result"], "gates failed: skills_lines")
        self.assertEqual(built[1]["tighten"], 1)
        self.assertEqual(A.tailored_violations(self.run_dir, new["greenhouse"], self.out_root), [])

    def test_no_expected_graduation_skips_only_that_gate(self):
        with patch.object(A, "graduation_want", return_value=""):
            new, _ = self._run([self.gates()])
        m = A.job_manifest("gh-1", self.out_root)
        self.assertEqual(new["greenhouse"][0]["ats_keywords"]["status"], "tailored")
        self.assertTrue(m["gates"]["graduation"]["pass"])
        self.assertEqual(m["gates"]["graduation"]["want"], "")


@unittest.skipUnless(HAS_TEX, "latexmk / pdfinfo / pdftotext not installed")
@use_profile("two_graduation_dates")
class TestEveryFixtureBuild(Base):
    """Real builds of every fixture resume shape: whatever the ladder picks
    either passes every gate, independently re-measured here, or is the base.
    On a profile whose two graduation dates differ, so each shape is built
    as the profile its date names."""

    POSTING = ML_POSTING + (" Docker, AWS, React, TypeScript, PostgreSQL, Spark, "
                            "LangChain, FastAPI, SQL. Postgres and Amazon Web Services.")

    def test_every_shape(self):
        from concurrent.futures import ThreadPoolExecutor
        from jobbot import resume_gates as G

        core = A.load_core(self.pool)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        src = root / "src"
        src.mkdir()
        (src / "resume-common.tex").write_text(_Fixture.COMMON, encoding="utf-8")
        shapes = {"resume.tex": grouped("full_time"), "resume-intern.tex": grouped("internship"),
                  "resume-ml.tex": flat(), "resume-data.tex": skillsep()}
        for name, text in shapes.items():
            (src / name).write_text(text, encoding="utf-8")
        breadth = A.skill_breadth(src, self.pool)

        def one(name):
            d = root / Path(name).stem
            d.mkdir()
            shutil.copy(src / name, d / name)
            shutil.copy(src / "resume-common.tex", d / "resume-common.tex")
            base_pdf, err = A._compile_latex(d / name)
            if base_pdf is None:
                return name, None, err
            text = A._pdftotext(base_pdf) or ""
            prof = "internship" if f"Expected {grad('internship')}" in text else "full_time"
            base = A.Base(prof, tailor.DEFAULT_VARIANT, d / name, base_pdf)
            m = A.build_for_row({"job_id": f"t-{Path(name).stem}", "company": "Acme", "title": "ML Engineer"},
                                self.POSTING, base, root / "out", self.pool, self.vocab,
                                core=core, breadth=breadth, swap=True, cfg=cfg_for(src))
            return name, (m, base), ""

        with ThreadPoolExecutor(max_workers=4) as ex:
            results = list(ex.map(one, shapes))
        self.assertEqual(len(results), 4)
        tailored = 0
        for name, got, err in results:
            with self.subTest(shape=name):
                self.assertIsNotNone(got, err)
                m, base = got
                self.assertIn(m["status"], ("tailored", "unchanged", "fallback", "no_match"), m["reason"])
                if m["status"] != "tailored":
                    self.assertEqual(list((root / "out").glob(f"t-{Path(name).stem}/*.pdf")), [])
                    continue
                tailored += 1
                pdf = Path(m["pdf"])
                self.assertTrue(all(g["pass"] for g in m["gates"].values()), m["gates"])
                self.assertEqual(A._page_count(pdf), 1)
                self.assertEqual(A.core_missing(base.tex.read_text(), pdf.with_suffix(".tex").read_text(),
                                                self.pool, core), [])
                sec = A.skills_section(base.tex.read_text())
                labels = [sl.label for sl in A.skill_lists(base.tex.read_text())]
                g = G.compare(G.measure(base.pdf, sec[2], sec[3], labels),
                              G.measure(pdf, sec[2], sec[3], labels), [], [])
                self.assertTrue(all(v["pass"] for k, v in g.items()), g)
        self.assertGreater(tailored, 0)


class TestTelegramLine(unittest.TestCase):
    def test_line_names_front_loaded_and_added(self):
        row = {"ats_keywords": {"status": "tailored", "front_loaded": ["Python", "AWS", "React"],
                                "added": ["React"]}}
        self.assertEqual(A.keywords_line(row), "ATS keywords: Python, AWS (+React)")

    def test_nothing_when_base_was_sent(self):
        self.assertEqual(A.keywords_line({"ats_keywords": {"status": "fallback"}}), "")
        self.assertEqual(A.keywords_line({"job_id": "gh-1"}), "")  # real out/ never read in tests

    def test_caption_and_confirmation_carry_it(self):
        from jobbot import telegram

        row = {"company": "Acme", "title": "SWE", "application_profile": "full_time",
               "expected_graduation": grad("full_time"), "resume_pdf": "/x/tailored/gh-1/resume.pdf",
               "ats_keywords": {"status": "tailored", "front_loaded": ["Python"], "added": []}}
        self.assertIn("ATS keywords: Python", telegram.caption_for(row))
        sent = []
        with patch.object(telegram, "send_text", side_effect=lambda t: sent.append(t) or True), \
                patch.object(telegram, "artifacts_for", return_value=[]):
            telegram.announce_application(dict(row, job_id="gh-1"))
        self.assertIn("ATS keywords: Python", sent[0])


class TestWorkerCannotWriteResumes(unittest.TestCase):
    def test_hooks(self):
        from jobbot.orchestrator.phases import apply

        deny = apply.deny_resume_write
        for cmd in ("cp /tmp/x.pdf out/resumes/tailored/gh-1/resume.pdf",
                    "echo x > /home/user/nightjar/out/resumes/resume.pdf",
                    "rm out/resumes/tailored/gh-1/resume.pdf",
                    "python -c \"open('out/resumes/x.pdf','wb')\"",
                    "cd out/resumes/tailored/gh-1 && latexmk resume.tex"):
            self.assertIsNotNone(deny("Bash", {"command": cmd}), cmd)
        self.assertIsNotNone(deny("Bash", {"command": "cat /tmp/x.pdf >> out/resumes/resume.pdf"}))
        for cmd in ("stat -f%z out/resumes/tailored/gh-1/resume.pdf 2>/dev/null",
                    "ls -l out/resumes/ > /tmp/listing.txt",
                    "stat -f%z out/resumes/tailored/gh-1/resume.pdf",
                    "wc -c /home/user/nightjar/out/resumes/resume-intern.pdf",
                    "shasum -a 256 out/resumes/tailored/gh-1/resume.pdf"):
            self.assertIsNone(deny("Bash", {"command": cmd}), cmd)
        path = "/home/user/nightjar/out/resumes/tailored/tmp/x.pdf"
        self.assertIsNotNone(deny("Write", {"file_path": path}))
        self.assertIsNotNone(apply.deny_outside_writable("Write", {"file_path": path}))
        self.assertIn(deny, apply.hooks_for(__import__("jobbot.orchestrator.contracts", fromlist=["x"])
                                            .RunContext("r"), "greenhouse"))


class TestInvariantWiring(unittest.TestCase):
    def test_check_reports_an_unlisted_tailored_resume(self):
        from jobbot.orchestrator import contracts as C, invariants

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            runs, tailored = root / "runs", root / "tailored"
            (runs / "r1" / "slices").mkdir(parents=True)
            fake = tailored / "gh-1" / "resume.pdf"
            fake.parent.mkdir(parents=True)
            fake.write_bytes(b"%PDF forged")
            (runs / "r1" / "slices" / "greenhouse.jsonl").write_text(
                json.dumps({"job_id": "gh-1", "resume_pdf": str(fake)}) + "\n", encoding="utf-8")
            with patch.object(C, "RUNS", runs), patch.object(C, "RESUMES_TAILORED", tailored), \
                    patch.object(invariants, "_size_violations", return_value=[]), \
                    patch.object(invariants, "_secret_violations", return_value=[]), \
                    patch.object(C, "SENT", root / "sent.jsonl"), patch.object(C, "ATTEMPTS", root / "a.jsonl"):
                v = invariants.check(invariants.Baseline(), "r1", after="apply")
        self.assertTrue(any("did not produce" in x for x in v), v)
        self.assertTrue(any("not a recorded build" in x for x in v), v)


if __name__ == "__main__":
    unittest.main()
