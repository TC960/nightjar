"""Tests for jobbot.tailor (resume VARIANT SELECTION + latexmk compile, not
generation).

Fully offline: the anthropic client and subprocess are both mocked entirely
(no network calls, no real API key, no real latexmk/pdfinfo invocation).
Covers: variant selection mapped by custom_id (including out-of-order
results), an invalid/hallucinated variant name falling back to the default,
latexmk-missing graceful degradation, compile-failure graceful degradation,
multi-page output being flagged loudly, identical variants across multiple
rows compiling only once, and the resume_tailoring settings (search.yml).
The variants and sources are fictional fixtures in a temp dir.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

from jobbot import personal_config, profile, tailor

BASE = tailor.DEFAULT_VARIANT


def _row(company: str = "Acme", job_id: str = "job-1", **extra) -> dict:
    row = {
        "job_id": job_id,
        "source": "greenhouse",
        "title": "Software Engineer New Grad",
        "company": company,
        "apply_url": f"https://example.com/{company}",
        "location": "San Francisco, CA",
        "arrangement": "onsite",
        "role_domain": "SWE",
        "job_type": "newgrad",
        "date_posted": "2026-01-01T00:00:00+00:00",
        "description": "<p>Build things.</p><ul><li>Python</li></ul>",
    }
    row.update(extra)
    return row


def _succeeded_result(custom_id: str, variant: str, reason: str):
    payload = {"variant": variant, "reason": reason}
    text_block = SimpleNamespace(type="text", text=json.dumps(payload))
    message = SimpleNamespace(content=[text_block], usage=None)
    result = SimpleNamespace(type="succeeded", message=message)
    return SimpleNamespace(custom_id=custom_id, result=result)


def _mock_client(results_list):
    client = MagicMock()
    client.messages.batches.create.return_value = SimpleNamespace(
        id="batch_123", processing_status="in_progress"
    )
    client.messages.batches.retrieve.return_value = SimpleNamespace(
        id="batch_123", processing_status="ended"
    )
    client.messages.batches.results.return_value = results_list
    return client


_VARIANTS = ("ml", "data", "fullstack")
_FAKE_VARIANTS = {
    BASE: "Software engineering (the default)",
    "ml": "Machine Learning variant",
    "data": "Data engineering variant",
    "fullstack": "Full-stack web variant",
}


def _settings(tex_dir: Path | None = None, variants=_VARIANTS, enabled=True, **kw) -> tailor.Settings:
    tex_dir = tex_dir or Path("/nonexistent/tex")
    return tailor.Settings(enabled=enabled, tex_dir=tex_dir,
                           sources=kw.pop("sources", {"full_time": tex_dir / "resume.tex"}),
                           variants=tuple(variants), **kw)


def _profile_pdf(name: str) -> Path:
    return Path(profile.application_profile(name)["resume_pdf"])


class _FakeLatexmk:
    """Stands in for subprocess.run: writes a PDF + log into whatever -outdir
    latexmk was given (never a hard-coded path), records every outdir, and
    answers pdfinfo with a failure so the page count comes from the log."""

    def __init__(self, pages_line: str = "Output written on x.pdf (1 page, 1 bytes).\n",
                 returncode: int = 0, write_pdf: bool = True):
        self.pages_line = pages_line
        self.returncode = returncode
        self.write_pdf = write_pdf
        self.outdirs: list[Path] = []
        self.pdf_bytes = b"%PDF-1.4 fresh build\n"

    def __call__(self, cmd, cwd=None, capture_output=True, timeout=120, text=True, env=None):
        if cmd and cmd[0] == "pdfinfo":
            return SimpleNamespace(returncode=1, stdout="", stderr="no pdfinfo in tests")
        outdir = Path(next(a for a in cmd if a.startswith("-outdir="))[len("-outdir="):])
        self.outdirs.append(outdir)
        stem = Path(cmd[-1]).stem
        if self.write_pdf:
            outdir.mkdir(parents=True, exist_ok=True)
            (outdir / f"{stem}.pdf").write_bytes(self.pdf_bytes)
            (outdir / f"{stem}.log").write_text(self.pages_line, encoding="utf-8")
        return SimpleNamespace(returncode=self.returncode, stdout="", stderr="")


class _TailorTestBase(unittest.TestCase):
    """Common setup: isolate env vars, PERSONAL_TAILORING_ENABLED, the
    resume_tailoring settings and the on-disk build directory so tests never
    touch a real ANTHROPIC_API_KEY, real latexmk, or the real out/ tree."""

    def setUp(self):
        self._orig_enabled = personal_config.PERSONAL_TAILORING_ENABLED
        self._orig_key = os.environ.pop("ANTHROPIC_API_KEY", None)

        self._tmpdir = tempfile.TemporaryDirectory()
        self._build_dir_patch = patch.object(
            tailor, "_BUILD_DIR", Path(self._tmpdir.name) / "resumes"
        )
        self._build_dir_patch.start()

        self._settings_patch = patch.object(
            tailor, "settings", return_value=_settings(Path(self._tmpdir.name) / "latex-src")
        )
        self._settings_patch.start()

        # Default: variant catalog always discoverable, unless a test overrides it.
        self._variants_patch = patch.object(
            tailor, "_discover_variants", return_value=dict(_FAKE_VARIANTS)
        )
        self._variants_patch.start()

    def tearDown(self):
        personal_config.PERSONAL_TAILORING_ENABLED = self._orig_enabled
        if self._orig_key is not None:
            os.environ["ANTHROPIC_API_KEY"] = self._orig_key
        else:
            os.environ.pop("ANTHROPIC_API_KEY", None)
        self._variants_patch.stop()
        self._settings_patch.stop()
        self._build_dir_patch.stop()
        self._tmpdir.cleanup()


class TestGracefulDegradation(_TailorTestBase):
    def test_empty_rows_returns_empty(self):
        self.assertEqual(tailor.tailor_batch([]), [])

    def test_missing_api_key_degrades_gracefully(self):
        rows = [_row("Acme"), _row("Beta")]
        result = tailor.tailor_batch(rows)
        self.assertEqual(result, rows)
        for r in result:
            self.assertNotIn("resume_variant", r)
            self.assertNotIn("resume_pdf", r)
            self.assertNotIn("tailor_notes", r)

    def test_tailoring_disabled_flag_skips_tailoring(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_TAILORING_ENABLED = False
        rows = [_row("Acme")]
        result = tailor.tailor_batch(rows)
        self.assertEqual(result, rows)
        self.assertNotIn("resume_variant", result[0])

    def test_no_resume_tailoring_section_skips_tailoring(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_TAILORING_ENABLED = True
        for cfg in (tailor.Settings(), _settings(enabled=False), _settings(variants=())):
            with self.subTest(cfg=cfg), patch.object(tailor, "settings", return_value=cfg), \
                    patch("anthropic.Anthropic") as client:
                rows = [_row("Acme")]
                self.assertEqual(tailor.tailor_batch(rows), rows)
                client.assert_not_called()

    def test_no_variant_catalog_degrades_gracefully(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_TAILORING_ENABLED = True
        with patch.object(tailor, "_discover_variants", return_value={}):
            rows = [_row("Acme")]
            result = tailor.tailor_batch(rows)
        self.assertEqual(result, rows)
        self.assertNotIn("resume_variant", result[0])

    def test_client_construction_failure_degrades_gracefully(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_TAILORING_ENABLED = True
        rows = [_row("Acme")]
        with patch("anthropic.Anthropic", side_effect=RuntimeError("no client")):
            result = tailor.tailor_batch(rows)
        self.assertEqual(result, rows)
        self.assertNotIn("resume_variant", result[0])

    def test_batch_poll_timeout_degrades_gracefully(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        personal_config.PERSONAL_TAILORING_ENABLED = True
        rows = [_row("Stuck")]
        fake_client = _mock_client([])
        fake_client.messages.batches.retrieve.return_value = SimpleNamespace(
            id="batch_123", processing_status="in_progress"
        )
        with patch("anthropic.Anthropic", return_value=fake_client), patch(
            "jobbot.tailor._MAX_POLL_SEC", 0
        ):
            result = tailor.tailor_batch(rows)
        self.assertEqual(result, rows)
        self.assertNotIn("resume_variant", result[0])

    def test_tailor_resume_missing_api_key_degrades_gracefully(self):
        row = _row("Solo")
        result = tailor.tailor_resume(row)
        self.assertEqual(result, row)
        self.assertNotIn("resume_variant", result)

    def test_select_variant_missing_api_key_defaults_to_base(self):
        variant, reason = tailor.select_variant(_row("Solo"))
        self.assertEqual(variant, BASE)
        self.assertIn(BASE, reason.lower())

    def test_select_variant_never_raises_on_client_failure(self):
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        with patch("anthropic.Anthropic", side_effect=RuntimeError("boom")):
            variant, reason = tailor.select_variant(_row("Solo"))
        self.assertEqual(variant, BASE)
        self.assertTrue(reason)


class TestVariantSelectionMapping(_TailorTestBase):
    """Selection is mocked at the anthropic-client layer; compilation is
    mocked at the build_variant_pdf layer so these stay pure classification
    tests with zero subprocess involvement."""

    def setUp(self):
        super().setUp()
        personal_config.PERSONAL_TAILORING_ENABLED = True
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"
        self._compile_patch = patch.object(
            tailor, "build_variant_pdf", side_effect=lambda variant, out_dir: f"/fake/{variant}.pdf"
        )
        self._mock_compile = self._compile_patch.start()

    def tearDown(self):
        self._compile_patch.stop()
        super().tearDown()

    def test_results_mapped_by_custom_id_out_of_order(self):
        rows = [_row("Alpha", "j0"), _row("Beta", "j1"), _row("Gamma", "j2")]
        # Results returned in a scrambled order relative to row index.
        results_list = [
            _succeeded_result("row-2", "data", "gamma fits data"),
            _succeeded_result("row-0", BASE, "alpha fits the default"),
            _succeeded_result("row-1", "ml", "beta fits ml"),
        ]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailored = tailor.tailor_batch(rows)

        by_company = {r["company"]: r for r in tailored}
        self.assertEqual(by_company["Alpha"]["resume_variant"], BASE)
        self.assertEqual(by_company["Alpha"]["tailor_notes"], "alpha fits the default")
        self.assertEqual(by_company["Beta"]["resume_variant"], "ml")
        self.assertEqual(by_company["Gamma"]["resume_variant"], "data")
        for r in tailored:
            self.assertIn("resume_pdf", r)

    def test_requests_are_haiku55_without_sampling_params(self):
        fake_client = _mock_client([_succeeded_result("row-0", BASE, "fits")])
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailor.tailor_batch([_row("Acme", "j0")])
        params = fake_client.messages.batches.create.call_args.kwargs["requests"][0]["params"]
        self.assertEqual(params["model"], "claude-haiku-5-5")
        for key in ("temperature", "top_p", "top_k"):
            self.assertNotIn(key, params)
        self.assertEqual(params["output_config"]["effort"], "medium")
        self.assertGreaterEqual(params["max_tokens"], 2000)
        self.assertEqual(params["messages"][-1]["role"], "user")

    def test_refused_result_defaults_to_base(self):
        result = _succeeded_result("row-0", "ml", "fits ml")
        result.result.message.stop_reason = "refusal"
        with patch("anthropic.Anthropic", return_value=_mock_client([result])):
            tailored = tailor.tailor_batch([_row("Acme", "j0")])
        self.assertEqual(tailored[0]["resume_variant"], BASE)

    def test_does_not_mutate_input_rows(self):
        rows = [_row("Acme", "j0")]
        results_list = [_succeeded_result("row-0", BASE, "ok")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailor.tailor_batch(rows)
        self.assertNotIn("resume_variant", rows[0])

    def test_missing_result_for_a_row_defaults_to_base(self):
        rows = [_row("Present", "j0"), _row("Missing", "j1")]
        results_list = [_succeeded_result("row-0", "ml", "present fits ml")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailored = tailor.tailor_batch(rows)

        self.assertEqual(len(tailored), 2)
        by_company = {r["company"]: r for r in tailored}
        self.assertEqual(by_company["Present"]["resume_variant"], "ml")
        self.assertEqual(by_company["Missing"]["resume_variant"], BASE)
        self.assertIn("resume_pdf", by_company["Missing"])

    def test_bad_json_result_defaults_to_base(self):
        rows = [_row("BadJson", "j0")]
        text_block = SimpleNamespace(type="text", text="not valid json{{{")
        message = SimpleNamespace(content=[text_block], usage=None)
        result = SimpleNamespace(type="succeeded", message=message)
        results_list = [SimpleNamespace(custom_id="row-0", result=result)]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailored = tailor.tailor_batch(rows)
        self.assertEqual(len(tailored), 1)
        self.assertEqual(tailored[0]["resume_variant"], BASE)

    def test_invalid_hallucinated_variant_falls_back_to_base(self):
        rows = [_row("Hallucinator", "j0")]
        # Model returns a variant name that does not exist in the catalog.
        results_list = [_succeeded_result("row-0", "quantum-blockchain-ninja", "made this up")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailored = tailor.tailor_batch(rows)
        self.assertEqual(tailored[0]["resume_variant"], BASE)
        self.assertIn("invalid", tailored[0]["tailor_notes"].lower())

    def test_tailor_resume_single_row_wraps_batch(self):
        row = _row("Solo", "job-1")
        results_list = [_succeeded_result("row-0", "fullstack", "solo fits fullstack")]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            result = tailor.tailor_resume(row)
        self.assertEqual(result["resume_variant"], "fullstack")
        self.assertEqual(result["tailor_notes"], "solo fits fullstack")
        self.assertEqual(result["resume_pdf"], "/fake/fullstack.pdf")

    def test_identical_variants_compile_only_once(self):
        rows = [_row("A", "j0"), _row("B", "j1"), _row("C", "j2")]
        # All three rows classify to the same variant.
        results_list = [
            _succeeded_result("row-0", "ml", "a fits ml"),
            _succeeded_result("row-1", "ml", "b fits ml"),
            _succeeded_result("row-2", "ml", "c fits ml"),
        ]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailored = tailor.tailor_batch(rows)

        # latexmk (via build_variant_pdf) invoked once total, not once per row.
        self.assertEqual(self._mock_compile.call_count, 1)
        for r in tailored:
            self.assertEqual(r["resume_pdf"], "/fake/ml.pdf")

    def test_mixed_variants_compile_once_per_distinct_variant(self):
        rows = [_row("A", "j0"), _row("B", "j1"), _row("C", "j2"), _row("D", "j3")]
        results_list = [
            _succeeded_result("row-0", "ml", "a"),
            _succeeded_result("row-1", BASE, "b"),
            _succeeded_result("row-2", "ml", "c"),
            _succeeded_result("row-3", BASE, "d"),
        ]
        fake_client = _mock_client(results_list)
        with patch("anthropic.Anthropic", return_value=fake_client):
            tailor.tailor_batch(rows)

        # Two distinct variants (ml, the default) across four rows -> one
        # compile: the default is the pinned base and is never compiled.
        self.assertEqual(self._mock_compile.call_count, 1)
        called_variants = {c.args[0] for c in self._mock_compile.call_args_list}
        self.assertEqual(called_variants, {"ml"})


class TestLatexmkDegradesGracefully(_TailorTestBase):
    """build_variant_pdf itself: missing latexmk, failed compile, and the
    multi-page warning, all with subprocess mocked out."""

    def setUp(self):
        super().setUp()
        self._source_dir = Path(self._tmpdir.name) / "latex-src"
        self._source_dir.mkdir(parents=True, exist_ok=True)
        (self._source_dir / "resume-data.tex").write_text(
            "% Data engineering variant\n\\input{resume-common}\n", encoding="utf-8"
        )
        self._source_dir_patch = patch.object(
            tailor, "_latex_source_dir", return_value=self._source_dir
        )
        self._source_dir_patch.start()

    def tearDown(self):
        self._source_dir_patch.stop()
        super().tearDown()

    def test_unknown_variant_returns_none(self):
        result = tailor.build_variant_pdf("not-a-real-variant", str(Path(self._tmpdir.name) / "out"))
        self.assertIsNone(result)

    def test_latexmk_missing_degrades_gracefully(self):
        with patch.object(tailor, "_find_latexmk", return_value=None):
            result = tailor.build_variant_pdf("data", str(Path(self._tmpdir.name) / "out"))
        self.assertIsNone(result)

    def test_missing_source_file_degrades_gracefully(self):
        with patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"):
            result = tailor.build_variant_pdf("ml", str(Path(self._tmpdir.name) / "out"))
        self.assertIsNone(result)

    def test_latexmk_invocation_raising_degrades_gracefully(self):
        with patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"), patch(
            "jobbot.tailor.subprocess.run", side_effect=OSError("no such file")
        ):
            result = tailor.build_variant_pdf("data", str(Path(self._tmpdir.name) / "out"))
        self.assertIsNone(result)

    def test_latexmk_nonzero_exit_degrades_gracefully(self):
        with patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"), patch(
            "jobbot.tailor.subprocess.run"
        ) as mock_run:
            mock_run.return_value = SimpleNamespace(returncode=1, stdout="", stderr="! LaTeX Error")
            result = tailor.build_variant_pdf("data", str(Path(self._tmpdir.name) / "out"))
        self.assertIsNone(result)

    def test_latexmk_success_one_page_returns_path(self):
        out_dir = Path(self._tmpdir.name) / "out"
        fake = _FakeLatexmk(pages_line="Output written on resume-data.pdf (1 page, 45678 bytes).\n")

        with patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"), patch(
            "jobbot.tailor.subprocess.run", side_effect=fake
        ):
            result = tailor.build_variant_pdf("data", str(out_dir))

        self.assertEqual(result, str((out_dir / "resume-data.pdf").resolve()))
        self.assertEqual((out_dir / "resume-data.pdf").read_bytes(), fake.pdf_bytes)

    def test_multipage_output_is_flagged_loudly_and_not_installed(self):
        # A two-page variant is refused, not installed with a warning. The
        # row falls back to the pinned one-page base instead.
        out_dir = Path(self._tmpdir.name) / "out"
        fake = _FakeLatexmk(pages_line="Output written on resume-data.pdf (2 pages, 91011 bytes).\n")

        with patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"), patch(
            "jobbot.tailor.subprocess.run", side_effect=fake
        ), patch("sys.stderr") as mock_stderr:
            result = tailor.build_variant_pdf("data", str(out_dir))

        self.assertIsNone(result)
        self.assertFalse((out_dir / "resume-data.pdf").exists())
        written = "".join(c.args[0] for c in mock_stderr.write.call_args_list if c.args)
        self.assertIn("WARNING", written)
        self.assertIn("2 page", written)

    def test_missing_page_count_in_log_is_flagged_and_not_installed(self):
        out_dir = Path(self._tmpdir.name) / "out"
        fake = _FakeLatexmk(pages_line="(no page count line here)\n")

        with patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"), patch(
            "jobbot.tailor.subprocess.run", side_effect=fake
        ), patch("sys.stderr") as mock_stderr:
            result = tailor.build_variant_pdf("data", str(out_dir))

        self.assertIsNone(result)
        self.assertFalse((out_dir / "resume-data.pdf").exists())
        written = "".join(c.args[0] for c in mock_stderr.write.call_args_list if c.args)
        self.assertIn("WARNING", written)

    def test_no_tex_dir_configured_returns_none(self):
        with patch.object(tailor, "_latex_source_dir", return_value=None), \
                patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"), \
                patch("jobbot.tailor.subprocess.run") as mock_run:
            self.assertIsNone(tailor.build_variant_pdf("data", str(Path(self._tmpdir.name) / "out")))
        mock_run.assert_not_called()


class TestFindLatexmk(unittest.TestCase):
    def test_override_env_var_wins(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_latexmk = Path(tmp) / "latexmk"
            fake_latexmk.write_text("#!/bin/sh\n")
            with patch.dict(os.environ, {"PERSONAL_LATEXMK_PATH": str(fake_latexmk)}):
                self.assertEqual(tailor._find_latexmk(), str(fake_latexmk))

    def test_falls_back_to_known_paths_when_not_on_path(self):
        with patch("shutil.which", return_value=None), patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PERSONAL_LATEXMK_PATH", None)
            with patch.object(Path, "exists", lambda self: str(self) == "/Library/TeX/texbin/latexmk"):
                self.assertEqual(tailor._find_latexmk(), "/Library/TeX/texbin/latexmk")

    def test_returns_none_when_nowhere_found(self):
        with patch("shutil.which", return_value=None), patch.object(Path, "exists", lambda self: False):
            os.environ.pop("PERSONAL_LATEXMK_PATH", None)
            self.assertIsNone(tailor._find_latexmk())


class TestVariantCatalog(unittest.TestCase):
    def test_discover_variants_reads_first_line_comment(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)
            (src / "resume.tex").write_text("% General software engineering\n", encoding="utf-8")
            (src / "resume-ml.tex").write_text("% Machine Learning variant\n", encoding="utf-8")
            (src / "resume-data.tex").write_text("% Data engineering variant\n", encoding="utf-8")
            with patch.object(tailor, "settings", return_value=_settings(src)):
                variants = tailor._discover_variants()
        self.assertEqual(list(variants)[0], BASE)
        self.assertEqual(variants[BASE], "General software engineering")
        self.assertEqual(variants.get("ml"), "Machine Learning variant")
        self.assertEqual(variants.get("data"), "Data engineering variant")
        # The third configured source is absent from this tmp dir -- skipped, not raised.
        self.assertNotIn("fullstack", variants)

    def test_discover_variants_empty_when_dir_missing(self):
        with patch.object(tailor, "settings", return_value=_settings(Path("/no/such/dir"))):
            variants = tailor._discover_variants()
        self.assertEqual(variants, {})

    def test_discover_variants_empty_without_variants_or_tex_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            for cfg in (_settings(Path(tmp), variants=()),
                        tailor.Settings(enabled=True, variants=("ml",))):
                with patch.object(tailor, "settings", return_value=cfg):
                    self.assertEqual(tailor._discover_variants(), {})


class TestSettings(unittest.TestCase):
    """resume_tailoring in search.yml: off when missing, paths resolved."""

    def _with(self, section):
        search = dict(profile.search())
        if section is None:
            search.pop("resume_tailoring", None)
        else:
            search["resume_tailoring"] = section
        return patch.object(profile, "search", return_value=search)

    def test_missing_section_means_off(self):
        with self._with(None):
            cfg = tailor.settings()
        self.assertFalse(cfg.enabled)
        self.assertIsNone(cfg.tex_dir)
        self.assertEqual(cfg.sources, {})
        self.assertEqual(cfg.variants, ())

    def test_enabled_must_be_true(self):
        for v in (None, False, "yes", 1):
            with self.subTest(enabled=v), self._with({"enabled": v, "tex_dir": "/r"}):
                self.assertFalse(tailor.settings().enabled)

    def test_paths_resolve_against_tex_dir_and_home(self):
        section = {"enabled": True, "tex_dir": "~/my-resume",
                   "sources": {"full_time": "resume.tex", "internship": "/abs/intern.tex"},
                   "variants": ["ml", "", BASE, "data"],
                   "graduation_text": {"internship": "Expected May 2028"}}
        with self._with(section):
            cfg = tailor.settings()
        home = Path("~/my-resume").expanduser()
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.tex_dir, home)
        self.assertEqual(cfg.sources, {"full_time": home / "resume.tex",
                                       "internship": Path("/abs/intern.tex")})
        self.assertEqual(cfg.variants, ("ml", "data"))  # the default name is not a variant
        self.assertEqual(cfg.graduation_text, {"internship": "Expected May 2028"})

    def test_relative_tex_dir_is_under_the_repo(self):
        with self._with({"enabled": True, "tex_dir": "resume-src"}):
            self.assertEqual(tailor.settings().tex_dir, tailor._REPO_ROOT / "resume-src")

    def test_unreadable_profile_means_off(self):
        with patch.object(profile, "search", side_effect=profile.ProfileError("missing")):
            self.assertFalse(tailor.settings().enabled)


class TestOutputPathDoesNotTouchSourceRepo(unittest.TestCase):
    def test_build_dir_is_pipeline_owned_not_source_repo(self):
        # _BUILD_DIR must never point inside the candidate's LaTeX sources.
        out = tailor._REPO_ROOT / "out"
        self.assertEqual(tailor._BUILD_DIR.relative_to(out).parts[:1], ("resumes",))


class TestPinnedBasesAreNeverCompiledOver(_TailorTestBase):
    """A nightly run once rebuilt a pinned base in place from a .tex that had
    changed, the base's bytes changed mid-run, and the night was lost. The
    default variant IS the full-time profile's resume_pdf, so it is never
    compiled; its rows get that path."""

    def setUp(self):
        super().setUp()
        personal_config.PERSONAL_TAILORING_ENABLED = True
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"

    def test_protected_set_is_every_profile_resume(self):
        self.assertEqual(tailor._pinned_base(), _profile_pdf(tailor.VARIANT_PROFILE))
        self.assertEqual(set(tailor._protected_bases()),
                         {Path(p["resume_pdf"]) for p in profile.application_profiles().values()})
        self.assertTrue(tailor._protected_bases())

    def test_base_rows_get_the_pinned_base_and_nothing_compiles(self):
        rows = [_row("A", "j0"), _row("B", "j1")]
        fake_client = _mock_client([
            _succeeded_result("row-0", BASE, "a fits the default"),
            _succeeded_result("row-1", BASE, "b fits the default"),
        ])
        with patch("anthropic.Anthropic", return_value=fake_client), patch.object(
            tailor, "build_variant_pdf"
        ) as mock_build:
            tailored = tailor.tailor_batch(rows)
        mock_build.assert_not_called()
        for r in tailored:
            self.assertEqual(r["resume_variant"], BASE)
            self.assertEqual(r["resume_pdf"], str(tailor._pinned_base()))

    def test_default_for_a_missing_result_is_the_pinned_base(self):
        rows = [_row("Missing", "j0")]
        with patch("anthropic.Anthropic", return_value=_mock_client([])), patch.object(
            tailor, "build_variant_pdf"
        ) as mock_build:
            tailored = tailor.tailor_batch(rows)
        mock_build.assert_not_called()
        self.assertEqual(tailored[0]["resume_pdf"], str(tailor._pinned_base()))

    def test_no_full_time_resume_skips_selection(self):
        rows = [_row("A", "j0")]
        with patch.object(tailor, "_pinned_base", return_value=None), \
                patch("anthropic.Anthropic") as client:
            self.assertEqual(tailor.tailor_batch(rows), rows)
        client.assert_not_called()

    def test_install_into_a_protected_path_raises(self):
        src = Path(self._tmpdir.name) / "built.pdf"
        src.write_bytes(b"%PDF fake")
        for dest in tailor._protected_bases():
            with self.assertRaises(tailor.ProtectedBaseError):
                tailor._install_pdf(src, dest)
        self.assertTrue(src.exists())  # refused before any move

    def test_build_variant_pdf_refuses_a_protected_destination_before_compiling(self):
        # Point the protected set at a temp tree so this can never reach the
        # real profile/ or out/ even if the guard were broken.
        fake_out = Path(self._tmpdir.name) / "fake-out" / "resumes"
        protected = (fake_out / "resume.pdf", fake_out / "resume-data.pdf")
        fake = _FakeLatexmk()
        with patch.object(tailor, "_protected_bases", return_value=protected), patch.object(
            tailor, "_find_latexmk", return_value="/fake/latexmk"
        ), patch("jobbot.tailor.subprocess.run", side_effect=fake):
            result = tailor.build_variant_pdf("data", str(fake_out))
        self.assertIsNone(result)
        self.assertEqual(fake.outdirs, [])  # latexmk never ran
        self.assertFalse(fake_out.exists())  # nothing was even created

    def test_a_variant_named_like_a_profile_resume_is_refused(self):
        # A variant called "intern" built into the internship resume's own
        # directory would overwrite that profile's resume_pdf.
        intern_pdf = _profile_pdf("internship")
        self.assertEqual(intern_pdf.name, "resume-intern.pdf")
        cfg = _settings(Path(self._tmpdir.name) / "latex-src", variants=("intern",))
        with patch.object(tailor, "settings", return_value=cfg), \
                patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk"), \
                patch("jobbot.tailor.subprocess.run") as mock_run:
            result = tailor.build_variant_pdf("intern", str(intern_pdf.parent))
        self.assertIsNone(result)
        mock_run.assert_not_called()


class TestPrivateBuildDirAndAtomicInstall(_TailorTestBase):
    """Two processes compiling the same jobname into one shared -outdir once
    hit `latexmk rc=12 ... didn't generate the expected log file`. Each
    compile now gets its own directory and the finished PDF is moved into
    place with os.replace."""

    def setUp(self):
        super().setUp()
        self._source_dir = Path(self._tmpdir.name) / "latex-src"
        self._source_dir.mkdir(parents=True, exist_ok=True)
        for v in ("data", "ml"):
            (self._source_dir / f"resume-{v}.tex").write_text(
                f"% {v} variant\n\\input{{resume-common}}\n", encoding="utf-8")
        self._src_patch = patch.object(tailor, "_latex_source_dir", return_value=self._source_dir)
        self._src_patch.start()
        self._latexmk_patch = patch.object(tailor, "_find_latexmk", return_value="/fake/latexmk")
        self._latexmk_patch.start()
        self.out_dir = (Path(self._tmpdir.name) / "install").resolve()

    def tearDown(self):
        self._latexmk_patch.stop()
        self._src_patch.stop()
        super().tearDown()

    def _leftover_build_dirs(self) -> list[Path]:
        root = self.out_dir / ".build"
        return list(root.iterdir()) if root.exists() else []

    def test_compiles_in_a_private_dir_then_installs(self):
        fake = _FakeLatexmk()
        with patch("jobbot.tailor.subprocess.run", side_effect=fake):
            result = tailor.build_variant_pdf("ml", str(self.out_dir))
        self.assertEqual(result, str(self.out_dir / "resume-ml.pdf"))
        self.assertEqual(len(fake.outdirs), 1)
        self.assertNotEqual(fake.outdirs[0], self.out_dir)
        self.assertEqual(fake.outdirs[0].parent, self.out_dir / ".build")
        self.assertEqual((self.out_dir / "resume-ml.pdf").read_bytes(), fake.pdf_bytes)
        # Only the PDF is installed; the log and aux files went with the temp dir.
        self.assertEqual(sorted(p.name for p in self.out_dir.iterdir()), [".build", "resume-ml.pdf"])
        self.assertEqual(self._leftover_build_dirs(), [])

    def test_two_builds_of_one_variant_never_share_an_outdir(self):
        fake = _FakeLatexmk()
        with patch("jobbot.tailor.subprocess.run", side_effect=fake):
            tailor.build_variant_pdf("ml", str(self.out_dir))
            tailor.build_variant_pdf("ml", str(self.out_dir))
        self.assertEqual(len(fake.outdirs), 2)
        self.assertNotEqual(fake.outdirs[0], fake.outdirs[1])

    def test_install_is_an_atomic_replace(self):
        fake = _FakeLatexmk()
        with patch("jobbot.tailor.subprocess.run", side_effect=fake), patch(
            "jobbot.tailor.os.replace", wraps=os.replace
        ) as mock_replace:
            tailor.build_variant_pdf("ml", str(self.out_dir))
        mock_replace.assert_called_once()
        src, dst = (Path(a) for a in mock_replace.call_args.args)
        self.assertEqual(dst, self.out_dir / "resume-ml.pdf")
        self.assertEqual(src.parent.parent, self.out_dir / ".build")

    def test_failed_compile_leaves_the_old_pdf_alone_and_cleans_up(self):
        self.out_dir.mkdir(parents=True)
        stale = self.out_dir / "resume-ml.pdf"
        stale.write_bytes(b"%PDF stale from an older .tex")
        fake = _FakeLatexmk(returncode=12)
        with patch("jobbot.tailor.subprocess.run", side_effect=fake):
            result = tailor.build_variant_pdf("ml", str(self.out_dir))
        self.assertIsNone(result)
        self.assertEqual(stale.read_bytes(), b"%PDF stale from an older .tex")
        self.assertEqual(self._leftover_build_dirs(), [])

    def test_invocation_error_cleans_up(self):
        with patch("jobbot.tailor.subprocess.run", side_effect=OSError("boom")):
            self.assertIsNone(tailor.build_variant_pdf("ml", str(self.out_dir)))
        self.assertEqual(self._leftover_build_dirs(), [])

    def test_multipage_build_is_not_installed_and_cleans_up(self):
        fake = _FakeLatexmk(pages_line="Output written on resume-ml.pdf (2 pages, 1 bytes).\n")
        with patch("jobbot.tailor.subprocess.run", side_effect=fake), patch("sys.stderr"):
            self.assertIsNone(tailor.build_variant_pdf("ml", str(self.out_dir)))
        self.assertFalse((self.out_dir / "resume-ml.pdf").exists())
        self.assertEqual(self._leftover_build_dirs(), [])


class TestNoStaleVariants(_TailorTestBase):
    """A failed compile must never leave a row pointing at an older PDF from
    another night's .tex. It falls back to the pinned base, and the row says
    DEFAULT_VARIANT so `ats_keywords.base_for_row` (a variant row's resume_pdf
    must be resume-<variant>.pdf) and the form agree with the file."""

    def setUp(self):
        super().setUp()
        personal_config.PERSONAL_TAILORING_ENABLED = True
        os.environ["ANTHROPIC_API_KEY"] = "sk-fake-key"

    def test_failed_variant_falls_back_to_the_pinned_base(self):
        install = Path(self._tmpdir.name) / "install"
        install.mkdir()
        (install / "resume-ml.pdf").write_bytes(b"%PDF stale")  # must be ignored
        rows = [_row("A", "j0")]
        with patch("anthropic.Anthropic",
                   return_value=_mock_client([_succeeded_result("row-0", "ml", "a fits ml")])), \
                patch.object(tailor, "build_variant_pdf", return_value=None):
            out = tailor.tailor_batch(rows, install_dir=install)
        r = out[0]
        self.assertEqual(r["resume_pdf"], str(tailor._pinned_base()))
        self.assertEqual(r["resume_variant"], BASE)
        self.assertIn("a fits ml", r["tailor_notes"])
        self.assertIn("resume-ml", r["tailor_notes"])
        self.assertIn("did not build", r["tailor_notes"])

    def test_fallback_row_is_accepted_by_ats_keywords_base_for_row(self):
        from jobbot import ats_keywords as A

        with patch("anthropic.Anthropic",
                   return_value=_mock_client([_succeeded_result("row-0", "ml", "a")])), \
                patch.object(tailor, "build_variant_pdf", return_value=None):
            row = tailor.tailor_batch([_row("A", "j0")])[0]
        row["application_profile"] = "full_time"
        base, why = A.base_for_row(row, _settings(Path("/src")))
        self.assertEqual(why, "")
        self.assertEqual(base.variant, BASE)
        self.assertEqual(base.tex, Path("/src/resume.tex"))
        self.assertEqual(base.pdf, tailor._pinned_base())

    def test_install_dir_is_passed_to_the_build(self):
        install = Path(self._tmpdir.name) / "install"
        with patch("anthropic.Anthropic",
                   return_value=_mock_client([_succeeded_result("row-0", "ml", "a")])), \
                patch.object(tailor, "build_variant_pdf", return_value="/x/resume-ml.pdf") as mb:
            out = tailor.tailor_batch([_row("A", "j0")], install_dir=install)
        mb.assert_called_once_with("ml", str(install))
        self.assertEqual(out[0]["resume_pdf"], "/x/resume-ml.pdf")

    def test_default_install_dir_is_build_dir(self):
        with patch("anthropic.Anthropic",
                   return_value=_mock_client([_succeeded_result("row-0", "ml", "a")])), \
                patch.object(tailor, "build_variant_pdf", return_value=None) as mb:
            tailor.tailor_batch([_row("A", "j0")])
        mb.assert_called_once_with("ml", str(tailor._BUILD_DIR))


class TestAtsCompileIsolation(unittest.TestCase):
    """ats_keywords._compile_latex gets the same treatment: private outdir,
    atomic move of the log then the PDF, never a protected base."""

    def setUp(self):
        from jobbot import ats_keywords as A

        self.A = A
        self._tmp = tempfile.TemporaryDirectory()
        self.d = (Path(self._tmp.name) / "tailored" / "gh-1").resolve()
        self.d.mkdir(parents=True)
        self.tex = self.d / "resume-ml.tex"
        self.tex.write_text("\\documentclass{article}\n", encoding="utf-8")
        self._lm = patch.object(A, "_find_latexmk", return_value="/fake/latexmk")
        self._lm.start()

    def tearDown(self):
        self._lm.stop()
        self._tmp.cleanup()

    def _leftovers(self) -> list[str]:
        return [p.name for p in self.d.iterdir() if p.name.startswith(".build")]

    def test_compiles_privately_then_moves_pdf_and_log(self):
        fake = _FakeLatexmk()
        with patch("jobbot.ats_keywords.subprocess.run", side_effect=fake):
            pdf, err = self.A._compile_latex(self.tex)
        self.assertEqual(err, "")
        self.assertEqual(pdf, self.d / "resume-ml.pdf")
        self.assertNotEqual(fake.outdirs[0], self.d)
        self.assertEqual(fake.outdirs[0].parent, self.d)
        self.assertEqual(pdf.read_bytes(), fake.pdf_bytes)
        # resume_gates.read_log reads <pdf>.log for the Overfull check.
        self.assertTrue((self.d / "resume-ml.log").exists())
        self.assertEqual(self._leftovers(), [])

    def test_failure_leaves_no_pdf_and_no_build_dir(self):
        fake = _FakeLatexmk(returncode=12)
        with patch("jobbot.ats_keywords.subprocess.run", side_effect=fake):
            pdf, err = self.A._compile_latex(self.tex)
        self.assertIsNone(pdf)
        self.assertIn("rc=12", err)
        self.assertFalse((self.d / "resume-ml.pdf").exists())
        self.assertEqual(self._leftovers(), [])

    def test_refuses_to_write_a_protected_base(self):
        protected = (self.d / "resume-ml.pdf",)
        fake = _FakeLatexmk()
        with patch.object(tailor, "_protected_bases", return_value=protected), \
                patch("jobbot.ats_keywords.subprocess.run", side_effect=fake):
            pdf, err = self.A._compile_latex(self.tex)
        self.assertIsNone(pdf)
        self.assertIn("protected", err)
        self.assertEqual(fake.outdirs, [])
        self.assertFalse((self.d / "resume-ml.pdf").exists())

    def test_build_dirs_it_uses_cannot_hold_a_protected_base(self):
        # Tailored builds land in tailored/<job>/, which is not a directory
        # any profile's resume_pdf lives in.
        A = self.A
        protected_dirs = {p.parent.resolve() for p in tailor._protected_bases()}
        self.assertTrue(protected_dirs)
        self.assertNotIn((A.TAILORED_DIR / "gh-1").resolve(), protected_dirs)

    def test_include_dir_goes_on_texinputs_after_the_build_dir(self):
        fake = _FakeLatexmk()
        seen = []

        def run(cmd, **kw):
            seen.append(kw.get("env"))
            return fake(cmd, **kw)

        src = Path(self._tmp.name) / "src"
        src.mkdir()
        with patch("jobbot.ats_keywords.subprocess.run", side_effect=run):
            pdf, err = self.A._compile_latex(self.tex, include_dir=src)
        self.assertEqual(err, "")
        parts = seen[0]["TEXINPUTS"].split(os.pathsep)
        self.assertEqual(parts[:2], [".", str(src.resolve())])
        with patch("jobbot.ats_keywords.subprocess.run", side_effect=run):
            self.A._compile_latex(self.tex)
        self.assertIsNone(seen[1])


if __name__ == "__main__":
    unittest.main()
