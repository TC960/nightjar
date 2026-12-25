import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jobbot import telegram


class ChunkTest(unittest.TestCase):
    def test_short_text_is_one_message(self):
        self.assertEqual(telegram._chunks("hello"), ["hello"])

    def test_splits_on_lines_under_limit(self):
        text = "\n".join(f"line {i}" for i in range(50))
        parts = telegram._chunks(text, limit=40)
        self.assertTrue(all(len(p) <= 40 for p in parts))
        self.assertEqual("\n".join(parts), text)

    def test_oversized_single_line_is_cut(self):
        parts = telegram._chunks("x" * 100, limit=30)
        self.assertTrue(all(len(p) <= 30 for p in parts))
        self.assertEqual("".join(parts), "x" * 100)


class CredentialNamesTest(unittest.TestCase):
    def test_only_the_documented_names_are_read(self):
        clean = {n: "" for n in telegram.TOKEN_VARS + telegram.CHAT_VARS}
        clean.update({"TELEGRAM_BOT_TOKEN": "a", "TELEGRAM_CHAT_ID": "1"})
        with mock.patch.dict(os.environ, clean):
            self.assertEqual(telegram._creds(), ("a", "1"))

    def test_generic_names_never_switch_it_on(self):
        clean = {n: "" for n in telegram.TOKEN_VARS + telegram.CHAT_VARS}
        clean.update({"BOT_TOKEN": "b", "CHAT_ID": "1", "TELEGRAM_TOKEN": "c"})
        with mock.patch.dict(os.environ, clean):
            self.assertFalse(telegram.configured())


class UnconfiguredTest(unittest.TestCase):
    """Missing credentials must fail loudly, never report a send."""

    def setUp(self):
        self._env = mock.patch.dict(
            os.environ, {n: "" for n in telegram.TOKEN_VARS + telegram.CHAT_VARS}
        )
        self._env.start()

    def tearDown(self):
        self._env.stop()

    def test_send_text_returns_false(self):
        with mock.patch.object(telegram, "_call") as call:
            self.assertFalse(telegram.send_text("hi"))
            call.assert_not_called()

    def test_cli_exit_code_is_nonzero(self):
        self.assertEqual(telegram.main(["test"]), 1)

    def test_optional_notify_sends_nothing(self):
        with mock.patch.object(telegram, "_call") as call:
            self.assertFalse(telegram.notify("hi"))
            call.assert_not_called()


class SendTest(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(
            os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "42"}
        )
        self._env.start()
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_dir = telegram.PDF_DIR
        telegram.PDF_DIR = Path(self._tmp.name)

    def tearDown(self):
        telegram.PDF_DIR = self._orig_dir
        self._tmp.cleanup()
        self._env.stop()

    def test_api_error_is_a_failure(self):
        with mock.patch.object(telegram, "_call", return_value=(False, "chat not found")):
            self.assertFalse(telegram.send_text("hi"))

    def test_notify_sends_when_configured(self):
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertTrue(telegram.notify("hi"))
        self.assertEqual(call.call_args.args[1]["text"], "hi")

    def test_long_text_sends_every_chunk(self):
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertTrue(telegram.send_text("a\n" * 5000))
        self.assertGreater(call.call_count, 1)
        for c in call.call_args_list:
            self.assertEqual(c.args[1]["chat_id"], "42")

    def test_pdfs_filtered_by_date(self):
        old = telegram.PDF_DIR / "old-1.pdf"
        new = telegram.PDF_DIR / "new-2.pdf"
        old.write_bytes(b"%PDF")
        new.write_bytes(b"%PDF")
        os.utime(old, (0, 0))
        self.assertEqual(telegram.application_pdfs(), [old, new])
        self.assertEqual(telegram.application_pdfs(since="2020-01-01"), [new])

    def test_dryrun_sends_only_dryrun_pdfs(self):
        (telegram.PDF_DIR / "DRYRUN-acme-1.pdf").write_bytes(b"%PDF")
        (telegram.PDF_DIR / "acme-2.pdf").write_bytes(b"%PDF")
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertEqual(telegram.main(["dryrun"]), 0)
        docs = [c for c in call.call_args_list if c.args[0] == "sendDocument"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0].kwargs["files"]["document"][0], "DRYRUN-acme-1.pdf")

    def test_dryrun_with_no_pdfs_says_so(self):
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertEqual(telegram.main(["dryrun"]), 1)
        self.assertIn("no DRYRUN", call.call_args_list[0].args[1]["text"])

    def test_brief_is_text_only(self):
        (telegram.PDF_DIR / "acme-1.pdf").write_bytes(b"%PDF")
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertTrue(telegram.send_brief(header="run done"))
        methods = [c.args[0] for c in call.call_args_list]
        self.assertNotIn("sendDocument", methods)
        self.assertIn("run done", call.call_args_list[0].args[1]["text"])

    def test_announce_attaches_pdf(self):
        pdf = telegram.PDF_DIR / "acme-1.pdf"
        pdf.write_bytes(b"%PDF")
        row = {"company": "Acme", "title": "SWE Intern", "pdf": str(pdf)}
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertTrue(telegram.announce_application(row))
        methods = [c.args[0] for c in call.call_args_list]
        self.assertEqual(methods, ["sendMessage", "sendDocument"])
        self.assertIn("Acme - SWE Intern", call.call_args_list[0].args[1]["text"])
        self.assertNotIn("NO PDF", call.call_args_list[0].args[1]["text"])

    def test_announce_says_when_pdf_is_missing(self):
        row = {"company": "Acme", "title": "SWE Intern", "pdf": "out/nope.pdf"}
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            telegram.announce_application(row)
        methods = [c.args[0] for c in call.call_args_list]
        self.assertEqual(methods, ["sendMessage"])
        self.assertIn("NO PDF", call.call_args_list[0].args[1]["text"])


class ArtifactTest(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(
            os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "42"}
        )
        self._env.start()
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_dir = telegram.PDF_DIR
        telegram.PDF_DIR = Path(self._tmp.name)

    def tearDown(self):
        telegram.PDF_DIR = self._orig_dir
        self._tmp.cleanup()
        self._env.stop()

    def test_announce_sends_pdf_then_screenshot_by_job_id(self):
        d = telegram.PDF_DIR
        (d / "acme-j77-confirmation.png").write_bytes(b"png")
        (d / "acme-j77.pdf").write_bytes(b"%PDF")
        (d / "DRYRUN-acme-j77.pdf").write_bytes(b"%PDF")   # never sent with a real one
        (d / "other-j78.pdf").write_bytes(b"%PDF")
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            ok = telegram.announce_application({"job_id": "j77", "company": "Acme", "title": "SWE"})
        self.assertTrue(ok)
        self.assertEqual([c.args[0] for c in call.call_args_list],
                         ["sendMessage", "sendDocument", "sendPhoto"])
        # Telegram shows a readable name, not the on-disk slug.
        self.assertEqual(call.call_args_list[1].kwargs["files"]["document"][0], "Acme – SWE.pdf")
        self.assertEqual(call.call_args_list[2].kwargs["files"]["photo"][0],
                         "Acme – SWE-confirmation.png")

    def test_refused_photo_falls_back_to_document(self):
        (telegram.PDF_DIR / "acme-j1-confirmation.png").write_bytes(b"png")
        replies = {"sendPhoto": (False, "PHOTO_INVALID_DIMENSIONS")}
        with mock.patch.object(telegram, "_call",
                               side_effect=lambda m, *a, **k: replies.get(m, (True, "ok"))) as call:
            ok = telegram.announce_application({"job_id": "j1", "company": "Acme", "title": "SWE"})
        self.assertTrue(ok)
        self.assertEqual([c.args[0] for c in call.call_args_list],
                         ["sendMessage", "sendPhoto", "sendDocument"])

    def test_failed_attachment_means_not_delivered(self):
        (telegram.PDF_DIR / "acme-j1.pdf").write_bytes(b"%PDF")
        replies = {"sendDocument": (False, "too big")}
        with mock.patch.object(telegram, "_call",
                               side_effect=lambda m, *a, **k: replies.get(m, (True, "ok"))):
            self.assertFalse(telegram.announce_application(
                {"job_id": "j1", "company": "Acme", "title": "SWE"}))

    def test_pdf_for_returns_the_form_pdf_only(self):
        (telegram.PDF_DIR / "acme-j5-confirmation.png").write_bytes(b"png")
        self.assertEqual(telegram.pdf_for("j5"), "")
        (telegram.PDF_DIR / "acme-j5.pdf").write_bytes(b"%PDF")
        self.assertTrue(telegram.pdf_for("j5").endswith("acme-j5.pdf"))

    def test_prepare_brief_sends_dryrun_captures(self):
        (telegram.PDF_DIR / "DRYRUN-acme-j1.pdf").write_bytes(b"%PDF")
        (telegram.PDF_DIR / "acme-j2.pdf").write_bytes(b"%PDF")
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertTrue(telegram.send_run_brief("brief", "prepare"))
        docs = [c for c in call.call_args_list if c.args[0] == "sendDocument"]
        self.assertEqual([d.kwargs["files"]["document"][0] for d in docs], ["DRYRUN-acme-j1.pdf"])

    def test_clean_brief_is_text_only(self):
        (telegram.PDF_DIR / "DRYRUN-acme-j1.pdf").write_bytes(b"%PDF")
        with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call:
            self.assertTrue(telegram.send_run_brief("brief", "clean"))
        self.assertEqual([c.args[0] for c in call.call_args_list], ["sendMessage"])


if __name__ == "__main__":
    unittest.main()


class TestReadableNames(unittest.TestCase):
    """The on-disk slug "DRYRUN-globex-gh-4000000003" tells a reader nothing."""

    ROW = {"job_id": "gh-4000000003", "company": "Globex", "title": "Software Engineer",
           "location": "US | Texas | Houston", "application_profile": "full_time",
           "expected_graduation": "May 2027", "resume_pdf": "/x/resume.pdf",
           "apply_url": "https://job-boards.greenhouse.io/globex/jobs/4000000003"}

    def test_display_name_is_company_role_location(self):
        self.assertEqual(telegram.display_name(self.ROW, ".pdf", dry=True),
                         "Globex – Software Engineer – Houston, Texas (dry run).pdf")

    def test_display_name_strips_path_characters(self):
        row = dict(self.ROW, title="ML/AI Engineer: Infra")
        self.assertNotIn("/", telegram.display_name(row, ".pdf"))

    def test_caption_says_dry_run_and_profile(self):
        cap = telegram.caption_for(self.ROW, dry=True)
        self.assertIn("NOT submitted", cap)
        self.assertIn("full-time, grad May 2027, resume.pdf", cap)

    def test_capture_matched_to_its_row(self):
        other = dict(self.ROW, job_id="gh-1", company="Other")
        got = telegram.row_for_capture(Path("DRYRUN-globex-gh-4000000003.pdf"), [other, self.ROW])
        self.assertEqual(got["company"], "Globex")
        self.assertIsNone(telegram.row_for_capture(Path("DRYRUN-x-gh-999.pdf"), [self.ROW]))


class TestAnswersText(unittest.TestCase):
    """A form PDF cuts long answers off; send them as text."""

    def setUp(self):
        import json, tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.pdf = self.dir / "hooli-as-1.pdf"
        self.pdf.write_bytes(b"%PDF")
        long = "word " * 300
        (self.dir / "hooli-as-1-answers.json").write_text(json.dumps({"fields": [
            {"label": "Full Name", "value": "Alex Jordan Rivera", "kind": "text", "required": True},
            {"label": "Why Hooli?", "value": long.strip(), "kind": "textarea", "required": True},
            {"label": "Visa?", "value": ["Yes"], "kind": "toggle", "required": True},
            {"label": "Cover Letter", "value": "", "kind": "file", "required": False},
            {"label": "LinkedIn", "value": "", "kind": "url", "required": True},
            {"label": "Password", "value": "hunter2", "kind": "password", "required": True},
        ], "errors": []}))

    def tearDown(self):
        self._tmp.cleanup()

    def test_full_long_answer_blank_required_flagged_optional_and_password_left_out(self):
        text = telegram.format_answers(telegram.answers_path(self.pdf),
                                       {"company": "Hooli", "title": "FDE"})
        self.assertIn("Hooli — FDE", text)
        self.assertIn(("word " * 300).strip(), text)       # not truncated
        self.assertIn("• Visa?\n  Yes", text)
        self.assertIn("⚠️ LinkedIn: (blank, required)", text)
        self.assertNotIn("Cover Letter", text)
        self.assertNotIn("hunter2", text)

    def test_missing_file_gives_empty(self):
        self.assertEqual(telegram.format_answers(self.dir / "nope-answers.json"), "")

    def test_announce_sends_answers_after_the_pdf(self):
        orig = telegram.PDF_DIR
        telegram.PDF_DIR = self.dir
        try:
            with mock.patch.object(telegram, "_call", return_value=(True, "ok")) as call, \
                    mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "1"}):
                ok = telegram.announce_application({"job_id": "as-1", "company": "Hooli", "title": "FDE"})
        finally:
            telegram.PDF_DIR = orig
        self.assertTrue(ok)
        methods = [c.args[0] for c in call.call_args_list]
        self.assertEqual(methods[:2], ["sendMessage", "sendDocument"])
        self.assertIn("What was filled", call.call_args_list[-1].args[1]["text"])


class TestCodeLevelGuard(unittest.TestCase):
    """Single-module test runs skip tests/test_00_no_telegram.py and once
    messaged a real bot. The guard in _post must hold on its own."""

    def test_real_network_refused_even_with_creds_and_unstubbed_call(self):
        real_call = getattr(telegram, "_UNGUARDED", {}).get("_call", telegram._call)
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "1"}):
            ok, detail = real_call("sendMessage", {"chat_id": "1", "text": "x"})
        self.assertFalse(ok)
        self.assertIn("test runner", detail)

    def test_network_error_never_carries_the_bot_token(self):
        # A Telegram timeout once printed the full request URL, token
        # included, into the orchestrator's stdout log.
        real_call = getattr(telegram, "_UNGUARDED", {}).get("_call", telegram._call)
        boom = ConnectionError("Max retries exceeded with url: /bot123:SECRETtoken/sendMessage")
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:SECRETtoken", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch("requests.post", side_effect=boom):
            ok, detail = real_call("sendMessage", {"chat_id": "1", "text": "x"})
        self.assertFalse(ok)
        self.assertNotIn("SECRETtoken", detail)
        self.assertIn("<token>", detail)

    def test_mocked_requests_still_reach_the_code(self):
        real_call = getattr(telegram, "_UNGUARDED", {}).get("_call", telegram._call)
        resp = mock.Mock()
        resp.json.return_value = {"ok": True, "result": {"message_id": 1}}
        with mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "1"}), \
                mock.patch("requests.post", return_value=resp):
            self.assertEqual(real_call("sendMessage", {"chat_id": "1", "text": "x"}), (True, "ok"))
