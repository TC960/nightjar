"""Per-job resume variant selection, and the resume_tailoring settings.

Sits downstream of `jobbot.ranker.score_jobs()`. Where the ranker answers
"how good a fit is this job", this module answers "which of the candidate's
existing resumes should go with this application".

Nothing here generates a resume. The candidate may keep hand-written LaTeX
variants (`resume-<name>.tex` in `resume_tailoring.tex_dir`, each listed in
`resume_tailoring.variants` in profile/search.yml and each kept to one
page). This module reads the one-line targeting comment at the top of each
variant ("% Machine learning roles"), asks a cheap classification model which
variant best matches a job posting, and compiles THAT variant with latexmk.
It never writes or edits resume content. With no variants configured it does
nothing and every row keeps the resume its application profile names.

`settings()` reads the `resume_tailoring:` section of search.yml for this
module and for ATS keyword tailoring (`jobbot.ats_keywords`). Tailoring is
OFF when the section is missing or `enabled` is not true.

Model: `claude-haiku-5-5` via the official `anthropic` SDK. Choosing among a
few labelled options given a job title/description is classification, not
writing, so this deliberately reuses `jobbot.ranker`'s cheaper model rather
than a writing-grade one.

Cost control:
  * Message Batches API (`client.messages.batches.*`) — 50% cheaper than
    synchronous calls, and this runs unattended on a nightly schedule so the
    extra latency is irrelevant.
  * Prompt caching on the variant catalog (identical across every row in a
    run) via an ephemeral `cache_control` breakpoint in the `system` block.
  * Structured output (`output_config.format` / `json_schema`), with the
    variant names as a hard `enum`, so the model cannot invent a variant.
  * Compilation is deterministic and local (no LLM involved), so it happens
    at most once per DISTINCT variant chosen in a run — `tailor_batch`
    caches by variant name and reuses the compiled PDF across every row that
    picked the same one.

Compilation reads the LaTeX sources in place from `tex_dir` but NEVER writes
there — `latexmk -outdir` always points at a private directory under this
pipeline's own `out/resumes/.build/`, and a finished one-page PDF is moved
into `out/resumes/` atomically. The default choice (`DEFAULT_VARIANT`) is
never compiled: it is the full-time profile's own `resume_pdf`, and no build
here may write any application profile's `resume_pdf` (a nightly rebuild of
a base once changed its bytes mid-run and failed the run's invariants).

Graceful degradation is mandatory: this module must NEVER raise to its
caller. `ANTHROPIC_API_KEY` is not set in every environment this pipeline
runs in, `latexmk` is not installed everywhere, and the Batch API and a
LaTeX compile can each fail for reasons outside our control. On any failure
this logs to stderr and returns the input rows with the default resume for
any variant that did not build (or entirely unchanged, for a total failure
upstream of selection) so a nightly run never crashes because tailoring was
unavailable.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import personal_config
from . import profile as _profile

_REPO_ROOT = Path(__file__).resolve().parent.parent

#: Where compiled resume PDFs land. This pipeline's own directory -- NEVER
#: the candidate's LaTeX source directory, which is read-only source material.
#: Each compile runs in its own directory under `<install dir>/.build/` and
#: only the finished one-page PDF is moved in (see build_variant_pdf).
_BUILD_DIR = _REPO_ROOT / "out" / "resumes"

#: The application profile whose rows may get a variant. Other profiles (an
#: internship resume says a different graduation date) always upload their
#: own resume_pdf.
VARIANT_PROFILE = "full_time"

#: The variant name meaning "the full-time profile's own resume_pdf". Never
#: compiled; offered to the classifier alongside the configured variants.
DEFAULT_VARIANT = "base"
_DEFAULT_VARIANT = DEFAULT_VARIANT


# ---------------------------------------------------------------------------
# Settings: the resume_tailoring section of search.yml
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Settings:
    """`resume_tailoring:` in profile/search.yml, resolved to absolute paths.

    enabled          -- master switch for variant selection and ATS keywords
    tex_dir          -- directory of the LaTeX sources (read-only); variants,
                        pool-check and core-propose read it
    sources          -- application profile -> the .tex its resume_pdf was
                        compiled from; a profile not listed is never
                        keyword-tailored. Files a source \\input's resolve
                        from that source's own directory.
    variants         -- names of extra variants, tex_dir/resume-<name>.tex
    graduation_text  -- profile -> text a tailored PDF must contain (default:
                        that profile's expected_graduation)
    """
    enabled: bool = False
    tex_dir: Path | None = None
    sources: dict[str, Path] = field(default_factory=dict)
    variants: tuple[str, ...] = ()
    graduation_text: dict[str, str] = field(default_factory=dict)


def _resolve(p, base: Path | None = None) -> Path:
    path = Path(str(p)).expanduser()
    return path if path.is_absolute() else (base or _REPO_ROOT) / path


def settings() -> Settings:
    """Read at call time, so a test that switches profiles sees the change.
    Never raises: an unreadable profile means tailoring is off."""
    try:
        raw = _profile.search().get("resume_tailoring") or {}
    except Exception as exc:
        print(f"[tailor] could not read search.yml ({exc}); resume tailoring off", file=sys.stderr)
        return Settings()
    if not isinstance(raw, dict):
        return Settings()
    tex_dir = _resolve(raw["tex_dir"]) if raw.get("tex_dir") else None
    sources = {str(k): _resolve(v, tex_dir) for k, v in (raw.get("sources") or {}).items() if v}
    variants = tuple(str(v).strip() for v in (raw.get("variants") or [])
                     if str(v).strip() and str(v).strip() != DEFAULT_VARIANT)
    grad = {str(k): str(v) for k, v in (raw.get("graduation_text") or {}).items() if v}
    return Settings(enabled=raw.get("enabled") is True, tex_dir=tex_dir, sources=sources,
                    variants=variants, graduation_text=grad)


def _profile_resume(name: str) -> Path | None:
    try:
        pdf = _profile.application_profile(name).get("resume_pdf")
    except Exception:
        return None
    return Path(pdf) if pdf else None


def _pinned_base() -> Path | None:
    """The default variant's PDF: the full-time profile's resume_pdf."""
    return _profile_resume(VARIANT_PROFILE)


def _protected_bases() -> tuple[Path, ...]:
    """Files no build here may ever write: every application profile's
    resume_pdf. Rebuilding one is a deliberate, by-hand act."""
    try:
        profs = _profile.application_profiles()
    except Exception:
        return ()
    return tuple(Path(p["resume_pdf"]) for p in profs.values() if p.get("resume_pdf"))


class ProtectedBaseError(RuntimeError):
    """A build tried to install over a pinned base resume."""


def _refuse_protected(dest: Path) -> None:
    """Raise if `dest` is one of the pinned bases. Defence in depth: the
    default variant is already never compiled, but no future caller should be
    able to point an install at a base either."""
    target = Path(dest).expanduser().resolve()
    for p in _protected_bases():
        if target == Path(p).expanduser().resolve():
            raise ProtectedBaseError(f"refusing to write the pinned base {p}")


def _install_pdf(src: Path, dest: Path) -> None:
    """Move a finished build into place. `os.replace` is atomic on one
    filesystem (the build dir sits inside the install dir, so it always is):
    a reader sees the old PDF or the new one, never half of one."""
    _refuse_protected(dest)
    os.replace(src, dest)


def _variant_names() -> list[str]:
    """The configured variants (not including DEFAULT_VARIANT)."""
    return list(settings().variants)


_MODEL = "claude-haiku-5-5"
#: The variant + reason JSON is ~100 tokens; the rest is room for Haiku 5.5's
#: adaptive thinking, which shares max_tokens. Effort matches the ranker's
#: (ranker._EFFORT): at "low" Haiku 5.5 answered before thinking and
#: contradicted itself on a ranker smoke test.
_MAX_TOKENS = 2500
_EFFORT = "medium"
_POLL_INTERVAL_SEC = 10
# 10 min, not 30. A stalled batch here only means falling back to the default
# resume -- the one the apply agent checks for anyway -- so a long wait buys
# nothing and delays the applying phase.
_MAX_POLL_SEC = 10 * 60

#: Description budget for the job-posting side of the selection prompt. This
#: is a classification task among a few labelled options, not a writing task,
#: so it needs far less posting context than a generation prompt would.
_MAX_DESCRIPTION_CHARS = 2000

#: latexmk is installed by MacTeX but is NOT on PATH in non-interactive
#: shells (cron, launchd, CI). Try PATH first, then these known locations.
_LATEXMK_FALLBACK_PATHS = [
    "/Library/TeX/texbin/latexmk",
    "/usr/local/texbin/latexmk",
    "/opt/homebrew/bin/latexmk",
    "/usr/bin/latexmk",
]

_PAGE_COUNT_RE = re.compile(r"Output written on .*\((\d+)\s+page")


def _variant_schema(variant_names: list[str]) -> dict:
    return {
        "type": "object",
        "properties": {
            "variant": {"type": "string", "enum": list(variant_names)},
            "reason": {"type": "string"},
        },
        "required": ["variant", "reason"],
        "additionalProperties": False,
    }


_SYSTEM_PREAMBLE = (
    "You are a resume-variant selector for a single job-seeking candidate who "
    "maintains several hand-written, pre-built LaTeX resumes, each tuned to "
    "target a different kind of role. You do NOT write, edit, or paraphrase any "
    "resume content -- your only job is to pick the single existing variant "
    "that best matches the job posting you are given.\n\n"
    "Respond with ONLY the requested JSON: the chosen variant's exact name (one "
    "of the enum values) and a short one-sentence reason for the choice.\n\n"
)


# ---------------------------------------------------------------------------
# Variant catalog (reads the LaTeX sources, never writes to them)
# ---------------------------------------------------------------------------


def _latex_source_dir() -> Path | None:
    """resume_tailoring.tex_dir, or None when it is not configured."""
    return settings().tex_dir


def _variant_tex_path(variant: str, source_dir: Path | None = None) -> Path:
    source_dir = source_dir if source_dir is not None else _latex_source_dir()
    return Path(source_dir or ".") / f"resume-{variant}.tex"


def _first_comment(path: Path) -> str:
    """The text of a leading "% ..." line, or ""."""
    first = path.read_text(encoding="utf-8").splitlines()[:1]
    return first[0].lstrip("%").strip() if first and first[0].startswith("%") else ""


def _discover_variants() -> dict[str, str]:
    """Read the one-line targeting comment from each variant's .tex source.

    Returns {variant_name: description}, e.g. {"ml": "Machine Learning
    variant"}, with DEFAULT_VARIANT (the full-time profile's own resume)
    first. Variants whose source file can't be read are skipped (and logged);
    an empty dict means there is nothing to choose between (no variant
    configured, or none readable). Never raises."""
    cfg = settings()
    source_dir = cfg.tex_dir
    if source_dir is None or not cfg.variants:
        return {}
    out: dict[str, str] = {}
    for name in cfg.variants:
        path = _variant_tex_path(name, source_dir)
        try:
            out[name] = _first_comment(path) or name
        except Exception as exc:
            print(
                f"[tailor] could not read variant descriptor for {name!r} at {path}: {exc}",
                file=sys.stderr,
            )
    if not out:
        return {}
    desc = ""
    base_src = cfg.sources.get(VARIANT_PROFILE)
    if base_src is not None:
        try:
            desc = _first_comment(base_src)
        except Exception:
            desc = ""
    return {DEFAULT_VARIANT: desc or "General resume (the default)", **out}


def _variant_catalog_text(variants: dict[str, str]) -> str:
    lines = ["Available resume variants (choose exactly one):"]
    for name, desc in variants.items():
        lines.append(f"- {name}: {desc}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Job posting summary (for the classification prompt)
# ---------------------------------------------------------------------------


def _html_to_text(raw: str) -> str:
    """Flatten ATS description HTML into plain text with real line breaks."""
    text = re.sub(r"(?i)</(li|p|div|h[1-6]|tr)\s*>", "\n", raw)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _job_posting_summary(row: dict) -> str:
    lines = [
        f"Title: {row.get('title', '')}",
        f"Company: {row.get('company', '')}",
        f"Role domain: {row.get('role_domain', '')}",
        f"Job type: {row.get('job_type', '')}",
    ]
    description = _html_to_text(row.get("description") or row.get("_description") or "")
    if description:
        if len(description) > _MAX_DESCRIPTION_CHARS:
            description = description[:_MAX_DESCRIPTION_CHARS] + " …[truncated]"
        lines += ["", "--- JOB DESCRIPTION ---", description]
    else:
        lines += ["", "--- JOB DESCRIPTION ---", "(not available for this posting)"]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Batch classification
# ---------------------------------------------------------------------------


def _build_variant_requests(rows: list[dict], variants: dict[str, str]):
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    schema = _variant_schema(list(variants.keys()))
    system = [
        {
            "type": "text",
            "text": _SYSTEM_PREAMBLE + _variant_catalog_text(variants),
            "cache_control": {"type": "ephemeral"},
        }
    ]

    requests = []
    for idx, row in enumerate(rows):
        requests.append(
            Request(
                custom_id=f"row-{idx}",
                params=MessageCreateParamsNonStreaming(
                    model=_MODEL,
                    max_tokens=_MAX_TOKENS,
                    system=system,
                    messages=[
                        {
                            "role": "user",
                            "content": (
                                "Choose the best-fitting resume variant for this job "
                                "posting:\n\n" + _job_posting_summary(row)
                            ),
                        }
                    ],
                    output_config={"format": {"type": "json_schema", "schema": schema},
                                   "effort": _EFFORT},
                ),
            )
        )
    return requests


def _parse_variant_result(text: str, valid_names: set[str]) -> tuple[str, str]:
    data = json.loads(text)
    variant = str(data.get("variant", "")).strip()
    reason = str(data.get("reason", ""))[:500]
    if variant not in valid_names:
        print(
            f"[tailor] model returned invalid/hallucinated variant {variant!r} "
            f"(not in {sorted(valid_names)}) — defaulting to {_DEFAULT_VARIANT!r}",
            file=sys.stderr,
        )
        prefix = f"{reason} " if reason else ""
        return _DEFAULT_VARIANT, prefix + (f"(invalid variant {variant!r} returned by model — "
                                           f"defaulted to {_DEFAULT_VARIANT})")
    return variant, reason


def _run_variant_batch(rows: list[dict], variants: dict[str, str]) -> dict[int, tuple[str, str]]:
    """Submit, poll, and collect a variant-selection Message Batch.

    Returns a dict mapping row index -> (variant, reason). Rows with no
    successful, parseable result are omitted (caller fills in the default
    variant for those)."""
    import anthropic

    valid_names = set(variants.keys())
    client = anthropic.Anthropic()
    requests = _build_variant_requests(rows, variants)

    batch = client.messages.batches.create(requests=requests)
    print(
        f"[tailor] submitted variant-selection batch {batch.id} ({len(requests)} request(s))",
        file=sys.stderr,
    )

    # Transient API errors on a poll or the results stream are retried, as in
    # ranker.run_batch: on 2026-10-11 one timed-out poll threw a whole paid
    # batch away there.
    from .ranker import _with_retry, answer_text

    batch_id = batch.id
    deadline = time.monotonic() + _MAX_POLL_SEC
    while True:
        batch = _with_retry(lambda: client.messages.batches.retrieve(batch_id),
                            f"poll {batch_id}", "tailor")
        if batch.processing_status == "ended":
            break
        if time.monotonic() > deadline:
            raise TimeoutError(
                f"variant-selection batch {batch.id} did not finish within {_MAX_POLL_SEC}s"
            )
        time.sleep(_POLL_INTERVAL_SEC)

    def collect() -> dict[int, tuple[str, str]]:
        # A stream that dies part-way is fetched again from the start; results
        # are keyed by index, so that is idempotent.
        out: dict[int, tuple[str, str]] = {}
        for result in client.messages.batches.results(batch_id):
            custom_id = getattr(result, "custom_id", "") or ""
            if not custom_id.startswith("row-"):
                continue
            try:
                idx = int(custom_id[len("row-") :])
            except ValueError:
                continue

            if getattr(result.result, "type", None) != "succeeded":
                continue

            try:
                msg = result.result.message
                text = answer_text(msg)
                variant, reason = _parse_variant_result(text, valid_names)
            except Exception as exc:
                print(f"[tailor] malformed variant-selection result for {custom_id}: {exc}",
                      file=sys.stderr)
                continue

            out[idx] = (variant, reason)
        return out

    return _with_retry(collect, f"results of {batch_id}", "tailor")


def select_variant(row: dict) -> tuple[str, str]:
    """Choose the best-fitting existing resume variant for one job posting.

    Standalone single-row convenience wrapper (`tailor_batch` classifies all
    rows in one Batch call instead of calling this in a loop, for cost
    reasons). Never raises; defaults to (DEFAULT_VARIANT, <reason>) on any failure --
    missing API key, unreadable variant catalog, batch failure, or a
    malformed/missing result."""
    try:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            return _DEFAULT_VARIANT, f"ANTHROPIC_API_KEY not set — defaulted to {_DEFAULT_VARIANT}"

        variants = _discover_variants()
        if not variants:
            return _DEFAULT_VARIANT, f"no resume variant catalog available — defaulted to {_DEFAULT_VARIANT}"

        selections = _run_variant_batch([row], variants)
        hit = selections.get(0)
        if hit is None:
            return _DEFAULT_VARIANT, f"no variant-selection result — defaulted to {_DEFAULT_VARIANT}"
        return hit
    except Exception as exc:
        print(f"[tailor] select_variant failed ({exc}) — defaulting to {_DEFAULT_VARIANT}",
              file=sys.stderr)
        return _DEFAULT_VARIANT, f"variant selection failed ({exc}) — defaulted to {_DEFAULT_VARIANT}"


# ---------------------------------------------------------------------------
# LaTeX compilation
# ---------------------------------------------------------------------------


def _find_latexmk() -> str | None:
    """Resolve the latexmk binary. Never raises.

    latexmk (MacTeX) is NOT on PATH in non-interactive shells, so this tries
    an explicit override, then PATH, then a list of known install locations."""
    override = os.environ.get("PERSONAL_LATEXMK_PATH", "").strip()
    if override and Path(override).exists():
        return override

    which_hit = shutil.which("latexmk")
    if which_hit:
        return which_hit

    for candidate in _LATEXMK_FALLBACK_PATHS:
        if Path(candidate).exists():
            return candidate
    return None


def _page_count_via_pdfinfo(pdf_path: Path) -> int | None:
    """Authoritative page count from the PDF itself. Never raises."""
    try:
        proc = subprocess.run(
            ["pdfinfo", str(pdf_path)], capture_output=True, text=True, timeout=20
        )
    except Exception:
        return None
    if proc.returncode != 0:
        return None
    m = re.search(r"^Pages:\s+(\d+)", proc.stdout, re.M)
    return int(m.group(1)) if m else None


def _parse_page_count(log_path: Path, pdf_path: Path | None = None) -> int | None:
    """Page count for a compiled variant. Never raises; None if undeterminable.

    Prefers `pdfinfo` on the artifact, because the log is not reliable here:
    LaTeX hard-wraps log lines at ~79 characters, so with a long -outdir the
    "Output written on <path> (1 page, ...)" line splits and the page count
    lands on the following line. A short output path happens to stay on one
    line, a long private build directory does not.

    The log remains a fallback for environments without poppler, with the
    newline-unwrapping applied so it survives the same wrap.
    """
    if pdf_path is not None:
        pages = _page_count_via_pdfinfo(pdf_path)
        if pages is not None:
            return pages

    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        print(f"[tailor] could not read latexmk log at {log_path}: {exc}", file=sys.stderr)
        return None
    # Undo LaTeX's hard wrap before matching.
    unwrapped = re.sub(r"\n(?!\n)", "", text)
    matches = _PAGE_COUNT_RE.findall(unwrapped)
    if not matches:
        return None
    return int(matches[-1])  # the last "Output written" line is the final pass


def build_variant_pdf(variant: str, out_dir: str) -> str | None:
    """Compile `variant` with latexmk and install it as `out_dir/resume-<variant>.pdf`.
    Never raises.

    Runs `latexmk -pdf -interaction=nonstopmode -halt-on-error
    -outdir=<dir> resume-<variant>.tex` from `resume_tailoring.tex_dir`, so
    any file the variant `\\input`s resolves there. The source directory is
    never written to.

    latexmk writes into a private `tempfile.mkdtemp` under `out_dir/.build/`,
    never into `out_dir` itself: two processes compiling the same jobname into
    one shared directory once failed with rc=12 ("didn't generate the expected
    log file"). Only a build that is exactly one page is moved into place,
    with `os.replace`; the private directory is always removed. A failed or
    multi-page build installs nothing and leaves whatever was there.

    Refuses (returns None, before compiling) when the destination is a pinned
    base (any application profile's resume_pdf).

    Returns the installed PDF path, or None on any failure (unknown variant,
    protected destination, missing latexmk, missing source, a failed compile,
    or a page count other than 1)."""
    if variant not in _variant_names():
        print(f"[tailor] unknown resume variant {variant!r} — cannot compile", file=sys.stderr)
        return None

    # MUST be absolute. latexmk runs with cwd set to the LaTeX source
    # directory (so `\input` files resolve), which means a relative -outdir
    # resolves against the SOURCE directory, not ours: latexmk then writes the
    # build there, exits 0, and our existence check -- looking at the
    # pipeline-relative path -- reports a failure that never happened.
    out_dir_path = Path(out_dir).expanduser().resolve()
    dest = out_dir_path / f"resume-{variant}.pdf"
    try:
        _refuse_protected(dest)
    except ProtectedBaseError as exc:
        print(f"[tailor] {exc} — not compiling variant {variant!r}", file=sys.stderr)
        return None

    latexmk = _find_latexmk()
    if not latexmk:
        print(
            "[tailor] latexmk not found (checked PATH and known MacTeX locations) — "
            "skipping PDF compile",
            file=sys.stderr,
        )
        return None

    source_dir = _latex_source_dir()
    if source_dir is None:
        print("[tailor] resume_tailoring.tex_dir is not set — cannot compile", file=sys.stderr)
        return None
    tex_path = _variant_tex_path(variant, source_dir)
    if not tex_path.exists():
        print(f"[tailor] resume source not found: {tex_path}", file=sys.stderr)
        return None

    try:
        build_root = out_dir_path / ".build"
        build_root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f"resume-{variant}-", dir=build_root))
    except Exception as exc:
        print(f"[tailor] could not create a build directory under {out_dir}: {exc}", file=sys.stderr)
        return None
    try:
        return _compile_and_install(variant, latexmk, source_dir, tex_path, work, dest)
    except Exception as exc:
        print(f"[tailor] build of variant {variant!r} failed: {exc}", file=sys.stderr)
        return None
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _compile_and_install(variant: str, latexmk: str, source_dir: Path, tex_path: Path,
                         work: Path, dest: Path) -> str | None:
    """build_variant_pdf's compile step, in the private `work` directory."""
    cmd = [
        latexmk,
        "-pdf",
        "-interaction=nonstopmode",
        "-halt-on-error",
        # Force a rebuild. latexmk keeps dependency state (.fdb_latexmk) beside
        # the SOURCE, which the candidate's own builds also populate.
        # Without -g it reads that state, concludes the document is up to date,
        # exits 0, and writes nothing into our -outdir -- a silent no-op that
        # looks like success and leaves no PDF. A few seconds per distinct
        # variant per run is worth not depending on someone else's build cache.
        "-g",
        f"-outdir={work}",
        tex_path.name,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(source_dir),
            capture_output=True,
            timeout=120,
            text=True,
        )
    except Exception as exc:
        print(f"[tailor] latexmk invocation failed for variant {variant!r}: {exc}", file=sys.stderr)
        return None

    pdf_path = work / f"resume-{variant}.pdf"
    log_path = work / f"resume-{variant}.log"

    if proc.returncode != 0 or not pdf_path.exists():
        stderr_tail = (proc.stderr or "")[-800:]
        print(
            f"[tailor] latexmk failed for variant {variant!r} (rc={proc.returncode}): {stderr_tail}",
            file=sys.stderr,
        )
        return None

    pages = _parse_page_count(log_path, pdf_path)
    if pages != 1:
        print(
            "[tailor] !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!",
            file=sys.stderr,
        )
        print(
            f"[tailor] WARNING: compiled resume variant {variant!r} is "
            f"{pages if pages is not None else 'an UNKNOWN number of'} page(s) — "
            f"expected EXACTLY 1. Not installed; its rows get the default resume.",
            file=sys.stderr,
        )
        print(
            "[tailor] !!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!",
            file=sys.stderr,
        )
        # Refused rather than installed with a warning. The default resume
        # is one page and always there; a two-page upload is not worth a
        # slightly better-matched variant.
        return None

    _install_pdf(pdf_path, dest)
    return str(dest)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def tailor_batch(rows: list[dict], install_dir: str | Path | None = None) -> list[dict]:
    """Select a resume variant and compile it for many jobs at once. Never raises.

    Returns rows with added keys 'resume_variant' (str), 'tailor_notes'
    (str, the selection reason) and 'resume_pdf' (path str) for every row a
    classification result was produced for (rows the batch didn't return a
    result for still get the DEFAULT_VARIANT rather than being left out).
    Compilation happens at most once per distinct variant chosen and is
    reused across every row that picked the same one.

    DEFAULT_VARIANT is never compiled: its rows get the pinned base, the
    full-time profile's resume_pdf (`_pinned_base()`). A variant that does not
    build -- failed compile, not one page, latexmk missing -- falls back to
    that same pinned base, with 'resume_variant' set to DEFAULT_VARIANT and the
    reason in 'tailor_notes'. Never to whatever older `resume-<variant>.pdf` an
    earlier night left on disk: that was built from an older .tex.

    `install_dir` is where compiled variants are installed (default
    `_BUILD_DIR`, i.e. out/resumes/); tests pass a temp dir.

    On total failure upstream of classification (tailoring disabled or not
    configured, no variants, missing API key, no variant catalog readable, no
    full-time resume_pdf, or the classification batch itself failing) the
    input rows are returned completely unchanged."""
    if not rows:
        return []

    if not getattr(personal_config, "PERSONAL_TAILORING_ENABLED", True):
        print("[tailor] PERSONAL_TAILORING_ENABLED is False — skipping tailoring", file=sys.stderr)
        return list(rows)

    cfg = settings()
    if not cfg.enabled or not cfg.variants:
        print("[tailor] no resume variants configured (search.yml resume_tailoring) — "
              "skipping variant selection", file=sys.stderr)
        return list(rows)

    pinned = _pinned_base()
    if pinned is None:
        print(f"[tailor] search.yml application profile {VARIANT_PROFILE!r} has no resume_pdf — "
              "skipping variant selection", file=sys.stderr)
        return list(rows)

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print(
            "[tailor] ANTHROPIC_API_KEY not set — skipping tailoring, returning rows unchanged",
            file=sys.stderr,
        )
        return list(rows)

    variants = _discover_variants()
    if not variants:
        print(
            "[tailor] no resume variant catalog available — skipping tailoring, "
            "returning rows unchanged",
            file=sys.stderr,
        )
        return list(rows)

    try:
        selections = _run_variant_batch(rows, variants)
    except Exception as exc:
        print(
            f"[tailor] variant-selection batch failed ({exc}) — returning rows unchanged",
            file=sys.stderr,
        )
        return list(rows)

    install = str(install_dir if install_dir is not None else _BUILD_DIR)
    compiled: dict[str, str | None] = {_DEFAULT_VARIANT: str(pinned)}
    out: list[dict] = []
    for idx, row in enumerate(rows):
        enriched = dict(row)
        hit = selections.get(idx)
        if hit is None:
            variant, reason = (_DEFAULT_VARIANT, "no variant-selection result for this row — "
                                                 f"defaulted to {_DEFAULT_VARIANT}")
            print(
                f"[tailor] {reason} (row {idx}, company={row.get('company', '')!r})",
                file=sys.stderr,
            )
        else:
            variant, reason = hit

        enriched["resume_variant"] = variant
        enriched["tailor_notes"] = reason

        if variant not in compiled:
            compiled[variant] = build_variant_pdf(variant, install)
        pdf_path = compiled[variant]
        if pdf_path:
            enriched["resume_pdf"] = pdf_path
        else:
            # The row says DEFAULT_VARIANT too: ats_keywords.base_for_row
            # builds a variant row from resume-<variant>.tex only when
            # resume_pdf is resume-<variant>.pdf -- the file and the row must
            # agree.
            enriched["resume_variant"] = _DEFAULT_VARIANT
            enriched["resume_pdf"] = str(pinned)
            enriched["tailor_notes"] = (
                f"{reason} [resume-{variant}.pdf did not build — "
                f"sent the pinned base {pinned.name}]"
            )

        out.append(enriched)

    return out


def tailor_resume(row: dict) -> dict:
    """Select and compile a resume for one job. Never raises.

    Returns the row with added keys 'resume_variant' (str), 'tailor_notes'
    (str), and 'resume_pdf' (path str, on a successful compile). Thin
    wrapper around tailor_batch() with a single row -- see there for
    degradation details."""
    try:
        results = tailor_batch([row])
        if results:
            return results[0]
    except Exception as exc:  # pragma: no cover - tailor_batch is defensive itself
        print(f"[tailor] tailor_resume failed unexpectedly: {exc}", file=sys.stderr)
    return dict(row)
