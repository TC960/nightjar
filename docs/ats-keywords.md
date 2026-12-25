# ATS keyword tailoring

Before each application, rebuild only the **Skills section** of your LaTeX
resume so the skills the posting asks for come first, written the way the
posting spells them. Projects, bullets, dates and everything else stay
byte-identical, and the result must look exactly like your base resume or the
base resume is sent instead.

It is optional and **off by default**. You need a LaTeX resume (with
`latexmk`, and poppler's `pdftotext` / `pdfinfo` / `pdffonts`) and a skills
pool. Without them every application uploads the PDF its application profile
names (`search.yml` → `application_profiles.<name>.resume_pdf`), unchanged.

| Piece | Where |
|---|---|
| Code | `jobbot/ats_keywords.py` (matching, rewriting, building), `jobbot/resume_gates.py` (format gates), `jobbot/tailor.py` (settings, optional variant selection) |
| Settings | `profile/search.yml` → `resume_tailoring:` |
| Skills pool | `profile/skills_pool.yml` (what may be written) |
| Core skills | `profile/skills_core.yml` (never removed) |
| Later approvals | `profile/skills_approved.yml` (written by `approve`) |
| Report-only vocabulary | `jobbot/ats_vocabulary.yml` (generic, ships with the code) |
| Switches | `.env`: `ATS_KEYWORDS_ENABLED=0` turns tailoring off; `ATS_KEYWORDS_SWAP=0` turns off the swap (§3) |

`profile.example/` has a fictional `skills_pool.yml` and `skills_core.yml` to
copy.

---

## Setup

1. Add a `resume_tailoring:` section to `profile/search.yml`:

   ```yaml
   resume_tailoring:
     enabled: true
     # Your LaTeX sources. Read only: nothing is ever written here.
     tex_dir: ~/resume
     # The .tex each application profile's resume_pdf was compiled from (a
     # file name in tex_dir, or an absolute path). A profile not listed is
     # never tailored. Files a source \input's resolve from its own directory.
     sources:
       full_time: resume.tex
       internship: resume-intern.tex
     # Optional: hand-written variants for full-time rows, tex_dir/resume-<name>.tex,
     # each starting with a "% what it targets" line. A model picks one per job.
     variants: []
     # Optional: text each profile's tailored PDF must contain. Default: the
     # profile's expected_graduation.
     graduation_text: {}
   ```

   Leave the section out (or `enabled: false`) and nothing is tailored.

2. Write `profile/skills_pool.yml`: every skill on your resumes, with the
   other names postings use for it (§1). Check it:

       python -m jobbot.ats_keywords pool-check

3. Write `profile/skills_core.yml`: the skills that must stay on every
   resume. A starting point:

       python -m jobbot.ats_keywords core-propose

4. Make sure each `resume_pdf` in `application_profiles` is a fresh build of
   the `.tex` named in `sources`. The builder compares the two and refuses to
   tailor when they differ.

---

## The three rules

1. **Only skills you actually have.** Every keyword that can appear comes from
   your reviewed pool. A posting keyword that is not in the pool is **never**
   added; it is reported so you can approve it.
2. **Only the Skills section changes.** Education, experience, projects,
   bullets, dates, header and achievements stay byte-identical in the `.tex`.
   Tailoring = reorder the Skills items so the posting's terms come first,
   write a skill the way the posting spells it, and add a pool skill the
   posting asks for that this resume's Skills section leaves out, when it
   still fits, or (swap on) in place of an optional skill the posting does
   not mention. Core skills are never removed. The result must look exactly
   like the base apart from the Skills text (§4, hard gates).
3. **Safety.** Built before apply, from the base the row's application
   profile names, exactly one page, recorded in a manifest, checked by an
   invariant. A browser worker only uploads `row["resume_pdf"]`; it never
   generates a file.

---

## 1. The skills pool: `profile/skills_pool.yml`

**A reviewed file, not derived at build time.** Deriving it from your `.tex`
every night would silently widen what may be written on your resume whenever
a source changed, with no review. The aliases (`Amazon Web Services` -> AWS,
`Postgres` -> PostgreSQL) and the matching flags (`R`, `C`, `Spark` are also
ordinary words) are judgement that cannot be derived.

It stays honest by a check, not by trust:

    python -m jobbot.ats_keywords pool-check [--source-dir DIR]

reads every `.tex` in `resume_tailoring.tex_dir` that has a Skills section
(Skills items, the tech list in each `\projecttitle{Name}{tech, ...}` header,
and the bullets) and reports (a) any pool entry whose name and aliases appear
in **none** of them (something invented; exit code 1), and (b) any Skills or
project item no pool entry covers (a skill you added; review it and add it).

Each entry:

```yaml
- name: PostgreSQL          # how it is written when added
  aliases: [Postgres]       # other ways a posting writes the SAME skill
  category: data            # language | web | ml | infra | data | research
  case_sensitive: false     # true for words that are also ordinary (React)
  context: false            # true for R, C, Spark, ...: only counts in a
                            # list next to another skill
```

Aliases are equivalent names only. "vector database" is not an alias of a
particular vector database.

### Approving a skill later: `profile/skills_approved.yml`

Same entry shape, merged into the pool at load:

    python -m jobbot.ats_keywords approve "Go" --alias Golang --category language

`ats_keywords.approve_skill(name, aliases, category, note)` is the one hook.

---

## 2. Posting keywords

Discovery stores each job description in `data/job_descriptions.jsonl` (job_id
-> text, 30 days), beside the queue rather than inside it. For rows from
sources that carry no description, the builder fetches the public posting
from the same read-only board APIs discovery uses (Greenhouse, Ashby, Lever),
one request per board, and stores it. A row with no description (Workday,
custom career sites) is not tailored and keeps its base resume.

Matching is **deterministic**, no model:

- The posting text is title + description, HTML flattened.
- Each pool entry compiles to one regex over its name and aliases with
  skill-aware boundaries (`C++`, `Next.js`, `CI/CD` work; `C` does not match
  `C++`/`C#`; `SQL` does not match inside `PostgreSQL`; `Spark` does not
  match inside `PySpark`).
- `case_sensitive` entries only match their exact case (`React`, not "react
  to"); any short all-caps spelling (`ML`, `AWS`) is case-sensitive on its
  own.
- `context` entries only count inside a list: another skill next to them
  with nothing but separators between (`Python, R, SQL`, `C/C++`, `R and
  SQL`). `R&D`, `Series C`, "Spark joy" do not count.
- The company's own name never counts.
- Only the pool's own spelling of a match is recorded (`Amazon-Web-Services`
  in a posting is written as the alias `Amazon Web Services`).

**Unmatched** keywords come from `jobbot/ats_vocabulary.yml`, common
screened-for tech terms. A vocabulary term the posting names and your pool
does not cover is reported in the run brief, never written.

---

## 3. Rewriting the Skills section

The Skills section is the text from `\section{Skills}` (or `Technical
Skills`) to the next `\section`. Two shapes are understood:

- `\skillgroup{Label}{a, b, c}` buckets (several may share a line through a
  separator macro such as `\skillsep`);
- one flat comma list inside a `\begin{onecolentry} ... \end{onecolentry}`.

Only the comma lists are touched; labels, macros, environments and whitespace
are preserved, and everything outside the section is copied through unchanged
(asserted byte for byte before compiling). Per list:

1. **Front-load.** Items whose skill the posting names move to the front, in
   the order the posting first mentions them. The rest keep their order.
2. **Posting spelling.** If the posting spells a skill differently, not just
   in case, its spelling is added in parentheses: `PostgreSQL (Postgres)`,
   `AWS (Amazon Web Services)`. A case-only difference keeps yours.
3. **Add.** A pool skill the posting names but this Skills section leaves out
   is added (at most 8), in the group whose label fits its category (a flat
   list: among the front-loaded items). Labels never change; groups are not
   reordered.

**The page is full vertically, not horizontally.** A one-page resume usually
has no vertical slack, so a Skills list that wraps onto one more line pushes
the page to two; but most lists end short of the right margin. The builder
measures each list's unused width in the base PDF (`resume_gates.budgets`) and
a list may grow into that and no further. A list that shares its last line
with the next one gets no extra room.

### Core and optional skills, and the swap

- **Core** (`profile/skills_core.yml`): never removed from any tailored
  resume. An item is core when it names a core skill (`AWS (Lambda, S3)`
  names AWS). `core-propose` suggests every pool skill listed in at least
  three quarters of your resume sources, plus the first 2 items of each
  Skills group of the full-time source; edit the file freely. A missing file
  means everything is core and nothing is ever dropped.
- **Optional**: everything else. With the swap on, an optional skill **the
  posting does not mention** may make room for a pool skill it asks for.
  Nothing the posting names is dropped.
- **Which optional skill goes first** (lowest first): fewest of the posting's
  skills in its category (an unmentioned ML tool matters more on an ML
  posting), then fewest of your resumes listing it, then latest in your list.
  At most 2 drops per addition and 1 per respelling; when that cannot pay,
  the latest posting spelling is reverted, then the latest-mentioned addition
  removed, and it tries again.

Swap off (`ATS_KEYWORDS_SWAP=0`): additions only where they fit in the list's
unused width, nothing ever dropped.

---

## 4. Building the PDF, before apply

The apply phase calls `ats_keywords.tailor_slices()` after building each
portal's slice. Only the rows a worker can reach that night are built; four
compiles run in parallel.

| Row | Base `.tex` | Base PDF |
|---|---|---|
| any application profile listed in `sources` | `resume_tailoring.sources.<profile>` | the row's `resume_pdf` (that profile's `resume_pdf`) |
| full-time row carrying a variant (§5) | `tex_dir/resume-<variant>.tex` | `out/resumes/resume-<variant>.pdf` |

The source directory is read-only: the tailored `.tex` is written to
`out/resumes/tailored/<job>/` and compiled there, with the source's own
directory on `TEXINPUTS` so its `\input` files, classes and styles resolve.
The output keeps the base's file name (`.../tailored/<job>/resume.pdf`),
because the employer sees the file name.

**The ladder** (first build that passes every gate wins, else the base PDF):
`swap` (additions + posting spellings, paid for by dropping optional
unmentioned skills; only with the swap on) -> `add` (additions + spellings
that fit the measured width) -> `respell` (reorder + spellings) -> `reorder`.
A build that fails a format gate is rebuilt up to 3 times asking the lists
that wrapped (or grew) for 6 fewer characters each time.

**Hard gates, all must pass.** Every result is in the per-job manifest, and
pass/fail per gate in the run's `ats_keywords.json`:

| Gate | Check |
|---|---|
| `tex_outside_skills` | the `.tex` outside the Skills section is byte-identical to the base |
| `pool_only` | every word in the new Skills section is in the base section or a pool name/alias |
| `core_kept` | every core skill the base lists is still listed |
| `compiled` | latexmk succeeded |
| `one_page` | `pdfinfo` says exactly 1 page |
| `overfull_hbox` | no `Overfull \hbox` in the tailored build's log that a fresh build of the base lacks |
| `skills_lines` | every Skills list starts and ends on the same rendered line as in the base (`pdftotext -tsv` word boxes) |
| `layout` | every line outside the Skills lists has the same text at the same x and y (±0.5 pt) as the base PDF |
| `bottom_margin` | the lowest text on the page is no lower than the base's |
| `fonts` | `pdffonts` lists the same fonts (subset prefixes ignored) |
| `text_outside_skills` | `pdftotext` equals the base PDF's outside Skills (also catches a `.tex` that drifted from its PDF) |
| `graduation` | the PDF contains the profile's `graduation_text`, else its `expected_graduation` (passes with a note when neither is set) |

The first three are checked before compiling; a failure there is a bug and
ends the job. A failed `text_outside_skills` or `graduation` also ends it. A
measurement that cannot be made (a tool fails, a heading or label is not found
in the PDF) fails its gate: in doubt, the base resume goes. Rejected PDFs are
deleted, so nothing unrecorded is left in `tailored/`.

### Manifests

- `out/resumes/tailored/<job>/manifest.json`: status (`tailored` |
  `unchanged` | `no_match` | `skipped` | `fallback`; only `tailored` changes
  the upload), reason, profile, base `.tex` and PDF paths and sha256, the
  tailored `.tex` sha256, the unified diff of the Skills section, keywords
  front-loaded / added / re-spelled / dropped / matched / unmatched, pages,
  output path, sha256 and size, and each ladder attempt.
  `python -m jobbot.ats_keywords show <job_id>` prints it.
- `out/runs/<run_id>/ats_keywords.json`: this run's list of the above, the
  only list the invariant accepts tailored PDFs from.

---

## 5. Variants (optional)

If you keep several hand-written resumes for different kinds of role, list
them in `resume_tailoring.variants` (each `tex_dir/resume-<name>.tex`, first
line `% Machine learning roles` or similar). `jobbot.tailor.tailor_batch`
asks a cheap model which one fits each top-ranked full-time job, compiles it
to `out/resumes/resume-<name>.pdf` (one page or it is refused), and the row
uploads that, keyword-tailored from the same variant source. The default
choice is the full-time profile's own `resume_pdf`, which is never compiled.
Internship rows always use the internship resume. With no variants listed,
this step does nothing.

---

## 6. Anti-fabrication invariant

No build may write any application profile's `resume_pdf`
(`tailor._protected_bases()` refuses the install). After every orchestrator
phase, `invariants.check()` also verifies:

- every slice row whose `resume_pdf` is under `out/resumes/tailored/` is in
  this run's `ats_keywords.json` with status `tailored`, and the file's
  sha256 and size on disk match it;
- the tailored PDF was built from the base of the row's own application
  profile;
- every PDF anywhere under `out/resumes/tailored/` is named by the
  `manifest.json` beside it with a matching sha256.

Workers cannot write under `out/resumes/`: the Write/Edit scope hook refuses
it, and a Bash hook refuses `cp`/`mv`/`>`/`tee`/`rm`/`ln`/`touch`/latex
commands that name it. A worker's rule: **upload the row's `resume_pdf` and
check the uploaded size equals that file's size on disk.**

---

## 7. What you see

- **Notifications:** each confirmation carries one line, e.g.
  `ATS keywords: Python, AWS, PostgreSQL (+React)`. Nothing when the base
  resume was sent.
- **Run brief:** tailored / fell back / no match counts, which gates sent the
  base resume, and the posting keywords not in your pool, most frequent
  first, with the command to approve one.
- **Per job:** the manifest above.

## 8. Turning it off

`resume_tailoring.enabled: false` in `search.yml`, or `ATS_KEYWORDS_ENABLED=0`
in `.env`. Slices then carry the base resumes exactly as they are.
