"""Optional phone notifications: application confirmations and the run brief,
to a Telegram bot you create.

Off unless `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set (in `.env`).
Without them nothing here touches the network: every send returns False, and
the pipeline carries on with the brief on disk (out/runs/<run_id>/brief.md)
as the record.

## Why Telegram

The Bot API is one HTTPS POST from plain Python. No agent session and no
third-party relay are needed, and it takes free text and real file uploads
(`sendDocument`), so the PDF of each filled form can ride along. A Telegram
`ok: true` means the server accepted the message for that chat. (A relay that
was used before this reported success for messages that never arrived: a
confirmation channel that says "sent" while dropping messages is worse than
none, because silence then means nothing.)

## Where it is called

- `orchestrator/phases/notify.py`: one message per verified submission, then
  the filled-form PDF and the confirmation screenshot. Unconfigured, the
  phase is skipped and confirmations stay pending in sent.jsonl, so they go
  out once Telegram is set up.
- `orchestrator/phases/brief.py`: the one-message run summary. In prepare
  mode it also sends the DRYRUN form PDFs.

Every function says plainly when it did not send, and never pretends it did.
`notify()` is the quiet form for optional alerts: it returns False without a
word when Telegram is not configured.

## Setup (once, optional)

1. Create a bot with @BotFather and put its token in `.env` at the repo root
   as `TELEGRAM_BOT_TOKEN=...`. A shell `export` is not enough for scheduled
   runs, which never read your shell profile.
2. Send your bot any message, then run
   `.venv/bin/python -m jobbot.telegram setup`. It prints your chat id.
   Put it in `.env` as `TELEGRAM_CHAT_ID=...`.
3. `.venv/bin/python -m jobbot.telegram test` should arrive on your phone.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
from pathlib import Path

from . import config  # noqa: F401  -- loads .env as a side effect

_ROOT = Path(__file__).resolve().parent.parent
_API = "https://api.telegram.org/bot{token}/{method}"

#: Where the apply agent saves a PDF of each submitted application.
#: See docs/playbooks/overnight-agent.md, "Save the application as a PDF".
PDF_DIR = _ROOT / "out" / "applications" / "pdfs"

#: Telegram rejects a text message longer than this.
_MAX_TEXT = 4096
#: Bot API upload ceiling is 50MB; stay well under it.
_MAX_FILE_BYTES = 45 * 1024 * 1024


#: The only names read. Deliberately not generic ones like BOT_TOKEN or
#: CHAT_ID: a variable some other tool exported must never switch this on.
TOKEN_VARS = ("TELEGRAM_BOT_TOKEN",)
CHAT_VARS = ("TELEGRAM_CHAT_ID",)


def _first_env(names: tuple[str, ...]) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def _creds() -> tuple[str, str]:
    """Token and chat id from the environment or `.env`.

    A shell `export` is NOT enough for a scheduled run: launchd and cron
    start jobs without reading your shell profile, so only `.env` reaches them.
    """
    return _first_env(TOKEN_VARS), _first_env(CHAT_VARS)


def configured() -> bool:
    token, chat = _creds()
    return bool(token and chat)


def _chunks(text: str, limit: int = _MAX_TEXT) -> list[str]:
    """Split on line boundaries so a long brief does not get rejected."""
    text = text.strip() or "(empty)"
    out: list[str] = []
    cur = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:  # a single oversized line
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        if len(cur) + len(line) > limit:
            out.append(cur)
            cur = ""
        cur += line
    if cur:
        out.append(cur)
    return [c.rstrip("\n") for c in out]


def _under_test_runner() -> bool:
    """True when a test framework is loaded in this process.

    The pipeline itself never imports unittest or pytest, so this only fires
    in tests. It is here, not just in tests/test_00_*, because running ONE test
    module skips that guard: single-module test runs from agent worktrees once
    found the real .env by upward search and sent ~20 "brief" / "Dry run"
    messages to a real phone.
    """
    return ("unittest" in sys.modules or "_pytest" in sys.modules) and \
        os.environ.get("JOBBOT_TELEGRAM_ALLOW_IN_TESTS") != "1"


def _post(method: str, data: dict, files: dict | None = None) -> tuple[dict | None, str]:
    """The one HTTP POST to the Bot API (`_call`).

    Returns (decoded body, "") or (None, why not). Never raises. Under a test
    runner it refuses to touch the real network; a test that mocks
    `requests.post` still exercises this code.
    """
    token, _ = _creds()
    if not token:
        return None, "TELEGRAM_BOT_TOKEN is not set in .env"
    try:
        import requests

        if _under_test_runner() and getattr(requests.post, "__module__", "") == "requests.api":
            return None, f"network disabled under a test runner (Telegram {method})"
        resp = requests.post(
            _API.format(token=token, method=method), data=data, files=files, timeout=60
        )
        body = resp.json()
    except Exception as exc:
        # requests puts the request URL -- /bot<token>/<method> -- in its
        # error text, and callers print it: a timeout once wrote the bot
        # token into the orchestrator's stdout log. Never let it out.
        return None, f"{type(exc).__name__}: {exc}".replace(token, "<token>")
    if not isinstance(body, dict):
        return None, f"unexpected Telegram response: {str(body)[:200]}"
    return body, ""


def _call(method: str, data: dict, files: dict | None = None) -> tuple[bool, str]:
    """POST to the Bot API. Returns (ok, detail). Never raises."""
    body, err = _post(method, data, files)
    if body is None:
        return False, err
    if body.get("ok"):
        return True, "ok"
    return False, str(body.get("description") or body)


def notify(text: str) -> bool:
    """Send `text` if Telegram is configured; otherwise do nothing, quietly.

    For optional alerts (the fast lane's one line per application, the neo
    evening check). Returns True only when Telegram accepted every part.
    """
    if not configured():
        return False
    return send_text(text)


def send_text(text: str, reply_markup: dict | None = None) -> bool:
    """Send text, split into as many messages as it needs. Never raises.
    `reply_markup` (an inline keyboard) rides on the last message."""
    if not configured():
        print("TELEGRAM NOT CONFIGURED: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
        return False
    _, chat = _creds()
    all_ok = True
    parts = _chunks(text)
    for i, part in enumerate(parts):
        data = {"chat_id": chat, "text": part, "disable_web_page_preview": "true"}
        if reply_markup and i == len(parts) - 1:
            data["reply_markup"] = json.dumps(reply_markup)
        ok, detail = _call("sendMessage", data)
        if not ok:
            print(f"TELEGRAM SEND FAILED: {detail}")
            all_ok = False
    return all_ok


def send_document(path: Path, caption: str = "", filename: str = "") -> bool:
    """Upload one file. Never raises."""
    if not configured():
        print("TELEGRAM NOT CONFIGURED: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
        return False
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        print(f"TELEGRAM: cannot read {path}: {exc}")
        return False
    if size > _MAX_FILE_BYTES:
        print(f"TELEGRAM: {path.name} is {size} bytes, over the upload limit; skipped")
        return False
    _, chat = _creds()
    try:
        with path.open("rb") as fh:
            ok, detail = _call(
                "sendDocument",
                {"chat_id": chat, "caption": caption[:1024]},
                files={"document": (filename or path.name, fh)},
            )
    except OSError as exc:
        ok, detail = False, str(exc)
    if not ok:
        print(f"TELEGRAM UPLOAD FAILED for {path.name}: {detail}")
    return ok


_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")


def send_photo(path: Path, caption: str = "", filename: str = "") -> bool:
    """Upload an image so it shows inline in the chat. Never raises.

    Telegram rejects photos over 10MB or with extreme aspect ratios (a
    full-page screenshot often is one). Those fall back to `sendDocument`, so
    the file still arrives.
    """
    if not configured():
        print("TELEGRAM NOT CONFIGURED: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")
        return False
    path = Path(path)
    _, chat = _creds()
    try:
        with path.open("rb") as fh:
            ok, detail = _call("sendPhoto", {"chat_id": chat, "caption": caption[:1024]},
                               files={"photo": (filename or path.name, fh)})
    except OSError as exc:
        ok, detail = False, str(exc)
    if ok:
        return True
    print(f"TELEGRAM photo refused for {path.name} ({detail}); sending as a file")
    return send_document(path, caption=caption, filename=filename)


def artifacts_for(job_id: str) -> list[Path]:
    """Every PDF and screenshot a worker saved for this job, PDFs first.

    Workers name them `<company>-<job_id>.pdf` (the filled form, before the
    click) and `<company>-<job_id>-confirmation.png` (the page after it).
    Dry-run captures (`DRYRUN-*`) are never included.
    """
    job_id = str(job_id or "").strip()
    if not job_id:
        return []
    try:
        hits = [p for p in PDF_DIR.glob(f"*{job_id}*")
                if p.is_file() and not p.name.startswith("DRYRUN-")
                and p.suffix.lower() in (".pdf",) + _IMAGE_SUFFIXES]
    except OSError:
        return []
    return sorted(hits, key=lambda p: (p.suffix.lower() != ".pdf", p.name))


def send_file(path: Path, caption: str = "", filename: str = "") -> bool:
    """Photo for an image, document for anything else. `filename` is what
    Telegram shows; the file on disk keeps its own name."""
    if Path(path).suffix.lower() in _IMAGE_SUFFIXES:
        return send_photo(path, caption, filename)
    return send_document(path, caption, filename)


def _readable_location(raw: str) -> str:
    from .notify import _readable_location as f
    return f(raw or "")


def display_name(row: dict, suffix: str, dry: bool = False) -> str:
    """"Acme – Software Engineer – San Francisco (dry run).pdf".

    The on-disk slug ("DRYRUN-acme-gh-4000000003") tells a reader nothing.
    """
    parts = [str(row.get("company") or "").strip(), str(row.get("title") or "").strip(),
             _readable_location(str(row.get("location") or ""))]
    name = " – ".join(p for p in parts if p) or "application"
    for ch in '/\\:*?"<>|':
        name = name.replace(ch, "-")
    name = name[:110].rstrip(" -–")
    return f"{name}{' (dry run)' if dry else ''}{suffix}"


def _profile_label(name: str) -> str:
    """"full_time" -> "full-time": the application profile as a caption reads it."""
    return str(name).replace("_", "-")


def caption_for(row: dict, dry: bool = False) -> str:
    lines = []
    if dry:
        lines.append("🧪 DRY RUN — filled, NOT submitted")
    lines.append(f"{row.get('company') or '?'} — {row.get('title') or '?'}")
    loc = _readable_location(str(row.get("location") or ""))
    if loc:
        lines.append(f"📍 {loc}")
    prof = row.get("application_profile")
    if prof:
        resume = Path(str(row.get("resume_pdf") or "")).name
        label = _profile_label(prof)
        lines.append(f"Profile: {label}, grad {row.get('expected_graduation', '?')}"
                     + (f", {resume}" if resume else ""))
    kw = _keywords_line(row)
    if kw:
        lines.append(kw)
    if row.get("apply_url"):
        lines.append(str(row["apply_url"]))
    return "\n".join(lines)


def _keywords_line(row: dict) -> str:
    """Which skills this company's resume front-loaded (docs/ats-keywords.md).
    Empty when the base resume was sent. Never raises."""
    try:
        from . import ats_keywords
        return ats_keywords.keywords_line(row)
    except Exception:
        return ""


def answers_path(pdf: Path) -> Path:
    """The field dump a worker saves beside each form PDF (worker_prompt.answers_block)."""
    pdf = Path(pdf)
    return pdf.with_name(pdf.stem + "-answers.json")


def _answer_value(value) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value if str(v).strip())
    return str(value or "").strip()


def format_answers(path: Path, row: dict | None = None, dry: bool = False) -> str:
    """Every question and the answer that was filled, as plain text.

    A form PDF cuts long text boxes off, so the full answers go to Telegram as
    text. Blank optional fields are left out; a blank REQUIRED field is
    flagged. Returns "" if the file is missing or unreadable.
    """
    import json

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    fields = data.get("fields") if isinstance(data, dict) else None
    if not isinstance(fields, list):
        return ""
    row = row or {}
    head = f"{row.get('company') or '?'} — {row.get('title') or '?'}" if row else Path(path).stem
    lines = [f"📝 {'DRY RUN, not submitted — ' if dry else ''}What was filled: {head}", ""]
    for f in fields:
        if not isinstance(f, dict) or f.get("kind") == "password":
            continue
        label = str(f.get("label") or "").strip() or "(unlabelled field)"
        value = _answer_value(f.get("value"))
        if not value:
            if f.get("required"):
                lines.append(f"⚠️ {label}: (blank, required)")
            continue
        lines.append(f"• {label}\n  {value}")
    errors = [e for e in (data.get("errors") or []) if str(e).strip()]
    if errors:
        lines += ["", "⚠️ Form showed: " + " | ".join(str(e) for e in errors[:5])]
    return "\n".join(lines)


def row_for_capture(path: Path, rows: list[dict]) -> dict | None:
    """The slice row whose job_id is in this capture's file name."""
    stem = Path(path).stem
    best = None
    for r in rows:
        jid = str(r.get("job_id") or "").strip()
        if not jid:
            continue
        for key in (jid, jid.replace("::", "-"), jid.replace(":", "-")):
            if key and key in stem and (best is None or len(jid) > len(str(best.get("job_id")))):
                best = r
    return best


def application_pdfs(since: str | None = None, pattern: str = "*.pdf") -> list[Path]:
    """PDFs of submitted applications, oldest first.

    `since` is an ISO date; only files modified on or after it are returned.
    Filenames carry no date, so modification time is what dates them.
    """
    try:
        files = sorted(PDF_DIR.glob(pattern), key=lambda p: p.stat().st_mtime)
    except OSError:
        return []
    if not since:
        return files
    cutoff = datetime.datetime.fromisoformat(since).timestamp()
    return [p for p in files if p.stat().st_mtime >= cutoff]


def send_pdfs(since: str | None = None, pattern: str = "*.pdf") -> tuple[int, int]:
    """Upload application PDFs. Returns (sent, found)."""
    files = application_pdfs(since, pattern)
    sent = sum(1 for p in files if send_document(p, caption=p.stem))
    return sent, len(files)


def pdf_for(job_id: str) -> str:
    """Path of the filled-form PDF a worker saved for this job, or "".

    The verifier stores it in the ledger row, because the verifier and not the
    worker writes the ledger.
    """
    pdfs = [p for p in artifacts_for(job_id) if p.suffix.lower() == ".pdf"]
    if not pdfs:
        return ""
    best = max(pdfs, key=lambda p: p.stat().st_mtime)
    try:
        return str(best.relative_to(_ROOT))
    except ValueError:
        return str(best)


def send_brief(header: str = "", today: str | None = None) -> bool:
    """The legacy standing-state brief as text (`python -m jobbot.telegram brief`).

    PDFs are not attached here: each one already went out with its own
    confirmation message.
    """
    from . import brief

    today = today or datetime.date.today().isoformat()
    text = brief.render(today)
    if header:
        text = f"{header}\n\n{text}"
    return send_text(text)


def announce_application(row: dict) -> bool:
    """One message per submitted application, then its PDF and screenshots.

    Called from the orchestrator's notify phase. A missing PDF is said out
    loud rather than skipped, so a run that stopped capturing them shows up at
    once. Returns True only if the text AND every attachment were accepted.
    """
    company = str(row.get("company") or "?").strip()
    title = str(row.get("title") or "?").strip()
    lines = [f"Applied: {company} - {title}"]
    if row.get("location"):
        lines.append(str(row["location"]))
    if row.get("score"):
        lines.append(f"score {row['score']}/100")
    kw = _keywords_line(row)
    if kw:
        lines.append(kw)
    if row.get("apply_url"):
        lines.append(str(row["apply_url"]))

    files: list[Path] = []
    pdf = str(row.get("pdf") or "").strip()
    if pdf:
        p = Path(pdf) if Path(pdf).is_absolute() else _ROOT / pdf
        if p.is_file():
            files.append(p)
    for p in artifacts_for(row.get("job_id", "")):
        if p not in files:
            files.append(p)
    if not any(p.suffix.lower() == ".pdf" for p in files):
        lines.append("NO PDF of this application was saved.")

    ok = send_text("\n".join(lines))
    if not ok:
        return False
    for p in files:
        suffix = ("-confirmation" if "confirmation" in p.stem else "") + p.suffix
        ok = send_file(p, caption=f"{company} - {title}",
                       filename=display_name(row, suffix)) and ok
    # The full answers as text: the PDF cuts long ones off.
    for p in files:
        if p.suffix.lower() == ".pdf":
            text = format_answers(answers_path(p), row)
            if text:
                ok = send_text(text) and ok
            break
    return ok


def send_run_brief(text: str, mode: str, since_ts: float | None = None,
                   rows: list[dict] | None = None, reply_markup: dict | None = None) -> bool:
    """The orchestrator's end-of-run brief, plus the dry-run captures in
    prepare mode (nothing was submitted, so the notify phase sent nothing)."""
    ok = send_text(text, reply_markup=reply_markup)
    if mode == "prepare":
        try:
            # PDFs and screenshots only: the -answers.json beside each one is
            # sent as text below, not as an attachment.
            caps = sorted(p for p in PDF_DIR.glob("DRYRUN-*")
                          if p.is_file() and p.suffix.lower() in (".pdf",) + _IMAGE_SUFFIXES
                          and (since_ts is None or p.stat().st_mtime >= since_ts))
        except OSError:
            caps = []
        if not caps:
            send_text("Dry run: no DRYRUN form captures were saved. Check needs-review/.")
            return False
        for p in caps:
            row = row_for_capture(p, rows or [])
            if row:
                ok = send_file(p, caption=caption_for(row, dry=True),
                               filename=display_name(row, p.suffix, dry=True)) and ok
            else:
                ok = send_file(p, caption=p.stem) and ok
            text = format_answers(answers_path(p), row, dry=True)
            if text:
                ok = send_text(text) and ok
    return ok


def _setup() -> int:
    """Print the chat id of whoever last messaged the bot."""
    token, _ = _creds()
    if not token:
        print("Set TELEGRAM_BOT_TOKEN in .env first (from @BotFather).")
        return 1
    try:
        import requests

        body = requests.get(_API.format(token=token, method="getUpdates"), timeout=30).json()
    except Exception as exc:
        print(f"getUpdates failed: {exc}")
        return 1
    chats = {}
    for upd in body.get("result", []):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if "id" in chat:
            chats[chat["id"]] = chat.get("username") or chat.get("title") or chat.get("first_name")
    if not chats:
        print("No messages yet. Send your bot any message in Telegram, then rerun this.")
        return 1
    for cid, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={cid}    # {name}")
    return 0


_USAGE = """usage: python -m jobbot.telegram <command>

  setup                 print your chat id after you message the bot
  test                  send a test message
  text "<message>"      send a message
  brief ["<header>"]    send the standing-state brief as text
  pdfs [YYYY-MM-DD]     upload application PDFs (all, or modified since a date)
  dryrun [YYYY-MM-DD]   upload the prepare-mode (DRYRUN-*) form PDFs
"""


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print(_USAGE)
        return 2
    cmd, rest = argv[0], argv[1:]
    if cmd == "setup":
        return _setup()
    if cmd == "test":
        return 0 if send_text("jobbot: Telegram is wired up.") else 1
    if cmd == "text":
        return 0 if send_text(" ".join(rest)) else 1
    if cmd == "brief":
        return 0 if send_brief(header=" ".join(rest)) else 1
    if cmd == "pdfs":
        sent, found = send_pdfs(since=rest[0] if rest else None)
        print(f"{sent}/{found} PDF(s) uploaded from {PDF_DIR}")
        return 0 if sent == found else 1
    if cmd == "dryrun":
        since = rest[0] if rest else None
        sent, found = send_pdfs(since=since, pattern="DRYRUN-*.pdf")
        if not found:
            send_text("jobbot dry run: no DRYRUN form PDFs were saved. "
                      "Read needs-review/ and the apply log.")
        print(f"{sent}/{found} dry-run PDF(s) uploaded from {PDF_DIR}")
        return 0 if found and sent == found else 1
    print(_USAGE)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
