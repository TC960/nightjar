# Onboarding

Open this repo in [Claude Code](https://claude.com/claude-code) and type
`/onboard` (or say "onboard me"). Claude walks you through a questionnaire
built from the questions real application forms ask (work authorization, graduation and start dates, background checks,
voluntary self-identification, consents, salary), writes your `profile/`, and
runs a dry run that fills one real application **without submitting it**.
Most questions are multiple choice; plan on 45 minutes.

Prefer to do it by hand? Copy `profile.example/` to `profile/`, edit every
file (each key is commented), then run `python -m jobbot.profile check`.

---

## Instructions for Claude

You are onboarding a new user. Everything you write goes into `profile/`,
which is gitignored. Work through the sections below in order, one batch at
a time.

### Rules for the whole questionnaire

- **Never invent an answer.** Every value in `profile/` comes from the user's
  own words, or from their own documents (resume, transcript) **after they
  confirm it**. A value you merely expect is not an answer.
- **An unknown stays unknown.** If the user skips a question or is unsure,
  leave the key out (or write `~`), add the topic to the "Left blank" list you
  keep for the review, and, if it is a question a form could still ask, offer
  to add it to `never_auto_answer`. A form that needs a missing key parks for
  the user later; that is the intended behaviour, not a failure. A missing key
  means *unknown*, never *No*.
- **Multiple choice goes through the AskUserQuestion tool.** At most 4
  questions per call, 2 to 4 options each, a short `header` (12 characters at
  most). "Other" is added automatically: never add your own "Other" option.
  Put the recommended or most common option first and mark it
  "(Recommended)" where one is genuinely better. Use `multiSelect: true` only
  where the item says so. When an option needs explaining (what a "U.S.
  person" is), put it in that option's `description`.
- **Free text is a plain question** in your message: names, dates, URLs,
  numbers, sentences. Ask a batch of them as a numbered list so the user
  answers them all in one reply. Give the expected format ("month and year,
  e.g. August 2024").
- **One batch per turn.** The batches below are sized for that. After each
  section, write the file(s), show the user the lines you wrote, and fix
  anything they correct before moving on.
- **Skip what does not apply.** Each section and batch says when to skip it
  (visa questions for a citizen of that country, the internship profile for
  someone who wants full-time only, and so on). Never ask a question whose
  answer already follows from an earlier one; state the consequence instead
  and let them correct it.
- **Prefill, then confirm.** Read the resume first (Section 1). Where it
  answers a question (name, school, degree, dates, employers), show what you
  read and ask them to confirm or correct it instead of asking from scratch.
- **Work authorization is legal**, and a wrong answer can cost an offer. Ask
  it per country, never infer it from nationality, and read the final table
  back for a yes.
- **Voluntary self-identification**: every question has a decline option, and
  for these questions only the decline option goes first.
- **Free-text answers are in the user's voice.** You may draft from what they
  tell you and tidy grammar, but they approve the final text. Never write a
  story from scratch and file it as theirs.
- **Never ask for or store** a password, SSN, national insurance number, date
  of birth, bank detail or reference contact. Portal passwords are generated
  later and kept in the macOS Keychain.

Throughout, `answers` means `profile/answers.yml` and `search` means
`profile/search.yml`. `profile.example/` shows every key with a fictional
value; copy its comments along.

---

### Section 0: setup check

If `/setup` has not been run, run `python3 -m jobbot.doctor` and fix its FAIL
lines first, following INSTALL.md (Python 3.10 or newer, `.venv`, `.env` with
`ANTHROPIC_API_KEY`, the browser). Discovery, ranking and this questionnaire
work without the browser; only the dry run at the end needs it.

Then `cp -R profile.example profile` unless `profile/` already exists. If it
exists, run `.venv/bin/python -m jobbot.profile show` and only ask the
questions whose keys are missing or still hold the example's values.

Tell the user, in two sentences, how this works: multiple-choice questions in
batches, a few typed answers, anything they skip is left blank and parks
those forms later, and nothing is submitted today.

---

### Section 1: documents → `search.application_profiles.*.resume_pdf`, `search.documents`

**Batch 1.1 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| How many resumes do you apply with? (`Resumes`) | One resume for everything · Separate full-time and internship resumes | which `resume_pdf` each profile gets (Section 6) |
| Do you have an unofficial transcript PDF? (`Transcript`) | No, skip it (Recommended) · Yes | `search.documents.transcript_pdf` (empty when No) |

**Batch 1.2 · plain**

1. The path to each resume PDF (and the transcript, if Yes).

Copy each into `profile/resumes/` (`resume.pdf`, `resume-intern.pdf`) and the
transcript into `profile/documents/transcript.pdf`. Agents upload exactly
these files and never edit one. Then read the resume:
`.venv/bin/python -c "from jobbot.resume_text import pdf_text; print(pdf_text('profile/resumes/resume.pdf'))"`
and `.venv/bin/python -m jobbot.resume_text roles profile/resumes/resume.pdf`
(each role, title, company and dates). Keep what they say (name, contact
details, school, degree, dates, employers, skills) to prefill the sections
below, unconfirmed.

---

### Section 2: identity → `answers.identity`

**Batch 2.1 · plain** (prefilled from the resume; ask them to confirm or correct)

1. First name, middle name (or "none"), last name → `first_name`, `middle_name`, `last_name`
2. Legal full name, if it differs from those → `legal_full_name` (else the same)
3. The email applications should use → `email`
4. A school email, if you want forms to accept it too (optional) → `email_edu`
5. Phone number with country code → `phone`; write `phone_digits` as the same number with only its digits (formatting, not a new answer)
6. The first name you go by, if it is not your first name → `preferred_name` (else the first name)

**Batch 2.2 · plain**

1. Street address line 1 and line 2 → `address_line_1`, `address_line_2`
2. City, state or region, postal code, country → `location_city`, `location_state`, `postal_code`, `location_country`
3. LinkedIn URL, GitHub URL, personal website (each optional) → `linkedin`, `github`, `website`

**Batch 2.3 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| When a form has ONE box for your whole name, what goes in it? (`Full name`) | "<First Middle Last>" · "<First Last>" (their own names filled in) | `full_name` |

*Skip it when they have no middle name; `full_name` is then "First Last".*

---

### Section 3: education → `answers.education`, `answers.academics`, `answers.extended.languages`

**Batch 3.1 · plain** (prefilled from the resume)

1. School → see the note below → `school`, `school_aliases`
2. Degree (e.g. Bachelor of Science) → `degree`, and its level (Bachelor's, Master's, ...) → `degree_level`
3. Major; second major and minor, if any → `major`, `major_second`, `minor`
4. GPA and its scale (optional: forms that require it park without it) → `gpa`, `gpa_scale`
5. **When did the degree start?** Month and year, e.g. August 2024 → `start_month`, `start_year`.
   Forms ask it as "From" or "Start date" on the education entry. It is the
   same on every application; only the end date changes. Autofill often gets
   it wrong, and a missing start date is how a real form went in with the
   wrong year, so `python -m jobbot.profile check` refuses a profile without it.
6. Planned graduation month and year → `graduation_month`, `graduation_year`

**The school's spelling.** Propose the name as applicant-tracking systems
list it in their school pickers: the official name with " - " before the
campus, for example "University of Texas - Austin" rather than "UT Austin".
Greenhouse and Workday school fields are autocompletes over a fixed list; a
spelling the list does not contain matches nothing, lands as "Other", or picks
a different campus, and the pre-submit check compares the form against
`education.school`. Confirm with AskUserQuestion (`School`): "<canonical
spelling> (Recommended)" · "<what they typed>". Put the other spellings in
`school_aliases` so an agent can search a picker with them.

**Batch 3.2 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Are you enrolled right now? (`Enrolled`) | Yes, still a student · No, I have graduated | `currently_enrolled` |
| A form has ONE field-of-study box. Which goes in it? (`One field`) | <major> · <second major> | `field_of_study_single` |
| Could you graduate earlier than planned? (`Early grad`) | No, the planned date · Yes, earlier (ask the month and year next) | `earliest_graduation` ("" when No) |
| Fields to pick when a dropdown lacks your major, in this order (`Fallbacks`, multiSelect) | 4 fields closest to the major, the major itself first (for Computer Science: Computer Science · Computer Engineering · Software Engineering · Mathematics) | `field_of_study_fallbacks`, in the order shown, never "Other" |

*Ask the second question only with a second major; otherwise `field_of_study_single` is the major.*

**Batch 3.3 · AskUserQuestion** (academic extras)

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Have you been **awarded** a scholarship? (`Scholarship`) | No · Yes | `academics.scholarships` (empty when No) |
| Did you take the SAT? (`SAT`) | Did not take it · Took it | `academics.standardized_tests.SAT.taken` |
| Did you take the ACT? (`ACT`) | Did not take it · Took it | `academics.standardized_tests.ACT.taken` |
| Any hackathon wins or competition awards? (`Hackathons`) | None · Yes | `academics.hackathon_wins` |

**Batch 3.4 · plain** (only the items that apply)

1. For each scholarship: its name and year, and, as a **separate** question,
   "did you accept or receive it?" → `{name, year, awarded: true, accepted: true|false}`.
   Forms ask both verbs ("awarded?", "received?"); an awarded scholarship can
   have been declined, so read the verb on the form.
2. SAT / ACT score, for each one taken → `score`
3. Each hackathon win: event, year, placing, project
4. High school name and graduation year → `high_school`, `high_school_graduation_year`
5. Languages you speak, each with a level (native, fluent, professional, conversational) → `extended.languages`

---

### Section 4: work authorization, per country → `search.countries`, `answers.work_authorization.<CC>`, `answers.citizenship`

**Batch 4.1 · AskUserQuestion + plain**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Which countries do you want jobs in? (`Countries`, multiSelect) | United States · United Kingdom | the keys of `search.countries` (`US`, `UK`) |

Only these two are supported today; if they type another country in Other,
explain that (docs/countries.md) and continue with the supported ones. Then
ask in plain text: **which citizenships do you hold now, and any you held
before?** → `citizenship.countries`, `citizenship.previous`.

Then, **for each chosen country `<CC>`**, Batches 4.2 to 4.6. Explain once why
this matters: in a country where they need sponsorship, postings that refuse
it are dropped before ranking, and forms there are answered "requires
sponsorship: Yes".

**Batch 4.2 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| What is your status in <country>? (`Status <CC>`) | Citizen · Permanent resident (US green card, UK settled status / ILR) · Student visa (F-1 or J-1; UK Student visa) · Work visa (H-1B, L-1, O-1; UK Skilled Worker or Graduate visa) | `status` (`citizen`, `permanent_resident`, `student_visa`, `work_visa`; Other: `none` when they would need a visa, or their words), `citizen`, `permanent_resident`, `visa_type` |

**If Citizen or Permanent resident**, the answers follow: authorized to work
Yes; authorized for any employer Yes; sponsorship now No, later No; the
collapsed "now or in the future" question No; no temporary authorization.
Confirm them with one AskUserQuestion (`Confirm`): "Yes, that is right
(Recommended)" · "No, let me explain". Write a one-line `visa_status`
("U.S. citizen; no visa sponsorship required") for their approval, then
**skip Batches 4.3 and 4.4** and go on to 4.5 (US) or the read-back.

**Batch 4.3 · AskUserQuestion** (visa holders and Other only)

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Are you legally authorized to work in <country>? (`Authorized`) | Yes · No | `authorized_to_work` |
| Authorized for ANY employer, without sponsorship or restriction? (`Any employer`) | No (most visa holders) · Yes. Description: Yes reads as citizen or green card; an F-1, OPT or H-1B holder answers No | `authorized_any_employer` |
| Will you need sponsorship to START the job? (`Sponsor now`) | No: OPT, CPT or a graduate visa covers the start · Yes | `require_sponsorship_now` |
| Will you need sponsorship LATER (e.g. H-1B after OPT)? (`Need later`) | Yes · No | `require_sponsorship_future` |

**Batch 4.4 · AskUserQuestion** (visa holders and Other only)

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| A form asks ONE question: "now or in the future, will you require sponsorship?" (`Now/future`) | Yes (Recommended if you need it at any point) · No | `collapsed_now_or_future`. If they need sponsorship now OR later, the honest answer is Yes: answer for the future |
| Temporary work authorization (OPT, CPT, a graduate visa)? (`Temp auth`) | I expect it, I do not hold it yet · I hold it now · None applies | `temporary_authorization.holds_now`, `.expected_at_start`; ask its name in plain text → `.type` |
| Do you have an active immigration case (e.g. a pending green-card petition)? (`Immigration`) | No · Yes | `active_immigration_case` |
| Have you ever held J-1 or H-1B status? (`J-1/H-1B`, multiSelect; US only) | Neither · J-1 · H-1B | `ever_held_j1`, `ever_held_h1b` |

Never record a temporary authorization as held now when it is not: a form
that says "I am on OPT" when they are not is a false statement, and the
pre-submit check blocks it.

Then draft **`visa_status`**, one sentence for free-text status boxes, from
their answers (e.g. "F-1 student; I expect to work on OPT after graduating and
will need H-1B sponsorship later"), and have them approve or edit it. It is
pasted word for word.

**Batch 4.5 · AskUserQuestion** (US only)

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Do you hold an active security clearance? (`Clearance`) | No · Yes (ask the level next) | `security_clearance` |
| Could you obtain one if a role required it? (`Obtainable`) | Yes · No · Not sure: park those questions | `clearance_eligible` (`~` when not sure) |
| Are you a "U.S. person" under ITAR / EAR? (`US person`) | Yes. Description: citizen, green-card holder, refugee or asylee · No | `us_person` |
| Would an employer need an export license to share controlled technology with you? (`Export lic.`) | No (U.S. persons) · Yes (most visa holders) · Not sure: park those questions | `export_license_required` |

For a citizen or permanent resident, `us_person` follows (Yes) and
`export_license_required` follows (No): state them and drop those two
questions from the call.

**Batch 4.6 · AskUserQuestion** (UK only, when not a citizen or settled)

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Do you hold an active UK security clearance (SC, DV)? (`Clearance`) | No · Yes | `security_clearance` |

**Read-back.** Show a table per country with every key above as Yes / No /
text and get an explicit yes before writing. These booleans drive the form
answers and the pre-submit check (`jobbot/form_lint.py`).

---

### Section 5: role targets → `search.countries.<CC>`, `search.never_apply`, `answers.preferences`

**Batch 5.1 · AskUserQuestion** (2 questions per country; 2 countries fit one call)

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Which jobs in <country>? (`Jobs <CC>`) | New-grad full-time and internships · New-grad full-time only · Internships only | `search.countries.<CC>.job_types` (`newgrad`, `internship`) |
| Which role families in <country>? (`Roles <CC>`, multiSelect) | Software engineering · ML / AI engineering · Data science, analytics, data engineering · Quant | `search.countries.<CC>.role_domains` (`SWE`, `AI`, `DSAE`, `Quant`) |

**Batch 5.2 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Which work arrangements do you accept? (`Arrangement`, multiSelect) | Onsite · Hybrid · Remote | `preferences.work_arrangement`, in the order picked |
| Willing to relocate? (`Relocate`) | Yes, anywhere in my countries (Recommended) · Yes, within my region · No | `preferences.willing_to_relocate` (and the region in `preferred_locations`) |
| Can you work onsite 5 days a week? (`Onsite 5d`) | Yes · No | `preferences.onsite_five_days_per_week` |
| Willing to travel for work? (`Travel`) | Yes, up to 25% · Yes, up to 50% · Yes, any amount · No travel | `preferences.open_to_travel`, `preferences.travel_max_percent` |

A missing answer here is unknown, never No: an agent once answered "can you
work onsite 5 days a week?" No on its own, a self-rejection for an in-person
role.

**Batch 5.3 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Can you work 6-day weeks when a role requires it? (`6-day weeks`) | No · Yes | `preferences.six_day_work_weeks` |
| Nights or weekends when the work needs it? (`Nights/wknd`) | Yes, occasionally · No | `preferences.nights_and_weekends` |
| If you relocate, how soon? (`Timeline`) | By the start date (Recommended) · Within a month of an offer · I need longer | `preferences.relocation_timeline` |
| Title words to never apply to (`Skip titles`, multiSelect) | senior · staff · principal · manager | `search.never_apply.title_phrases` |

**Batch 5.4 · plain**

1. Your preferred locations, most preferred first (cities, metro areas, "Remote (US)") → `preferences.preferred_locations`. Forms that ask to rank locations use this order.
2. Companies you never want to apply to (optional) → `search.never_apply.companies`

---

### Section 6: application profiles → `search.application_profiles`, `search.apply_profiles`, `answers.availability`, `answers.extended`

An application profile is how one kind of job is filled: the graduation date
the form states, whether they return to school, the start date, and the
resume uploaded. The form and the resume must state the same graduation date.
The degree **start** (Section 3) is the same for every profile.

*Skip everything about `internship` if Section 5 chose no internships in any
country, and everything about `full_time` if it chose internships only.*

**Batch 6.1 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Which graduation date do FULL-TIME applications state? (`FT grad`) | <planned graduation> (Recommended) · <earliest graduation>. Ask only when Section 3 gave an earlier date; otherwise it is the planned one | `application_profiles.full_time.expected_graduation` |
| Which graduation date do INTERNSHIP applications state? (`Intern grad`) | <planned graduation> (Recommended) · A later date, so I am still enrolled (ask it next) | `application_profiles.internship.expected_graduation` |
| Will you return to school after an internship? (`Return`) | Yes (Recommended) · No | `application_profiles.internship.returning_to_school` (full-time is always `false`) |
| Further education after you graduate? (`Further ed`) | None planned (Recommended) · A master's later · Undecided | `extended.further_education_plans.full_time` (their words); internship: "I will return to school to finish my degree after the internship" unless they say otherwise |

Each resume must show the graduation date its profile states. If the
internship date differs, they need a separate internship resume that says it
(Section 1); if they only have one, use the date that resume shows.

**Batch 6.2 · plain**

1. Normal new-grad start: when would you start a full-time role? (month and year) → `application_profiles.full_time.start_date`
2. Earliest full-time start, only for a question that explicitly asks the earliest (often the same) → `availability.earliest_full_time_start`
3. Exact earliest start date for date pickers, full-time and internship (YYYY-MM-DD) → `application_profiles.<profile>.earliest_start_date`
4. Internship term you are available for (e.g. Summer 2027) → `application_profiles.internship.start_date`
5. Current job's notice period, if employed (else "None, I am a student") → `extended.notice_period`

**Batch 6.3 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Schedule preference? (`Schedule`) | Full-time, standard weekday hours · Flexible hours | `availability.schedule_preference` |
| Which profiles should the pipeline apply with? (`Apply with`, multiSelect) | full_time · internship | `search.apply_profiles` |

Point each profile's `resume_pdf` at the file from Section 1 (`resumes/resume.pdf`,
`resumes/resume-intern.pdf`, relative to `profile/`).

---

### Section 7: preferences → `answers.preferences`

**Batch 7.1 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| "How did you hear about us?" Your default answer (`Heard via`) | Company careers page (Recommended) · LinkedIn · Job board · Referral (only when a real referral exists) | `how_did_you_hear` |
| If that option is missing, what next, in order? (`Fallbacks`, multiSelect) | Company website · Job board · Online search · LinkedIn | `how_did_you_hear_fallbacks` |
| Opt in to recruiting text messages (SMS)? (`SMS`) | No (Recommended) · Yes | `sms_opt_in` |
| What do you do now? (`Occupation`) | Student · Employed full-time · Employed part-time · Not employed | `current_occupation` |

If employed, ask in plain text for the current company and job title →
`current_company`, `current_title`. Otherwise both stay empty. A finished
internship is **not** current: forms must never call a past employer
current, and the pre-submit check blocks it.

**Batch 7.2 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Which experience should forms list first? (`Lead with`) | up to 4 roles from the resume, in resume order | first entry of `experience_priority` |
| Which engineering area interests you most? (`Top area`) | Backend · Machine learning / AI · Data · Frontend / full stack | first entry of `engineering_area_ranking` |

**Batch 7.3 · plain**

1. The rest of your experience order, if it differs from the resume → `experience_priority`
2. The rest of your area ranking (Backend, ML, Data infrastructure, Full stack, Frontend, Mobile, ...) → `engineering_area_ranking`
3. Rate yourself 1-5 in each language on your resume (forms ask "rate your Python") → `self_ratings`
4. One line about your hobbies, for "tell us something about you" boxes → `extended.hobbies`

---

### Section 8: background and legal → `answers.background`

Read each question exactly; a Yes on any of the first batch means forms will
want an explanation, so also add that topic to `never_auto_answer`.

**Batch 8.1 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Are you 18 or older? (`Over 18`) | Yes · No | `over_18` |
| Ever convicted of a felony? (`Felony`) | No · Yes | `convicted_of_felony` |
| Ever convicted of any crime, misdemeanors included (minor traffic tickets aside)? (`Any crime`) | No · Yes | `convicted_of_any_crime` |
| Ever in a diversion program, deferred adjudication, or with charges pending? (`Diversion`) | No · Yes | `diversion_program` |

**Batch 8.2 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Bound by a non-compete? (`Non-compete`) | No · Yes | `non_compete` |
| Bound by an NDA or non-solicitation agreement that would limit this work? (`NDA`) | No · Yes | `nda_or_non_solicit` |
| Can you provide references on request? (`References`) | Yes · No | `can_provide_references` (names and contacts are never stored: those questions park) |
| Ever employed by a government (federal, state, local, or a state-owned company)? (`Gov't job`) | No · Yes | `government_employee_ever` |

**Batch 8.3 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| "Previously employed by this company?" (`Ex-employer`) | Answer from my resume's employers (Recommended) · Park those questions | `previously_employed_here: false`; the agent still checks the company against the resume roles |
| "Have you applied here before?" (`Applied`) | Answer from the pipeline's own records (Recommended) · Park those questions | `previously_applied_here: false`; the agent still checks the ledger |
| Do relatives work at companies you might apply to? (`Relatives`) | No · Yes (they list the companies in a follow-up) | `relatives_at_employers` (a list; any other company: No) |
| Related to a government official, or a close associate of one? (`Officials`) | No · Yes | `related_to_government_official` |

**Batch 8.4 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Do you run an outside business or side company? (`Outside biz`) | No · Yes | `outside_business` |
| Do you own inventions or IP related to this kind of work? (`Own IP`) | No · Yes | `owns_related_ip` |
| Investments or interests that could be a conflict (in an employer, a client, a rival)? (`Conflicts`) | No · Yes | `conflicts_of_interest` |
| Can you perform the job's essential duties, with or without reasonable accommodation? (`Duties`) | Yes · No · Prefer to discuss with the employer | `able_to_perform_duties` (`~` for the third) |

**Batch 8.5 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Do you need an accommodation for online assessments or interviews? (`Accommod.`) | No · Yes · Prefer to discuss with the employer | `needs_assessment_accommodation` (`~` for the third) |
| Other offers and offer deadlines: how should agents answer? (`Offers`) | Never answer, park the job (Recommended) · I have none right now | adds "offer deadlines and other offers in process" to `never_auto_answer` (Recommended), as these change week to week |

---

### Section 9: voluntary self-identification → `answers.demographics`

Every question here is voluntary. Say so, and put the decline option first.

**Batch 9.1 · AskUserQuestion**

| Question (header) | Options | Writes |
|---|---|---|
| Answer the voluntary self-identification questions? (`Self-ID`) | Decline all of them · Answer each one | if "Decline all": every key below gets the decline value, `pronouns: ""`, `ethnicity_detailed: []`; skip 9.2 and 9.3 |

**Batch 9.2 · AskUserQuestion**

| Question (header) | Options, decline first | Writes |
|---|---|---|
| Gender (`Gender`) | Decline to self-identify · Woman · Man · Non-binary | `gender` |
| Pronouns (`Pronouns`) | Leave blank · She / her · He / him · They / them | `pronouns` ("" for blank; write the form's own spelling) |
| Do you identify as transgender? (`Transgender`) | Decline to self-identify · No · Yes | `transgender` |
| Sexual orientation (`Orientation`) | Decline to self-identify · Heterosexual / straight · Gay or lesbian · Bisexual | `sexual_orientation` |

**Batch 9.3 · AskUserQuestion**

| Question (header) | Options, decline first | Writes |
|---|---|---|
| Are you Hispanic or Latino? (`Hispanic`) | Decline to self-identify · No · Yes | `hispanic_or_latino` |
| Race / ethnicity (`Ethnicity`, multiSelect) | Decline to self-identify · Asian · Black or African American · White. Say in the question that "American Indian or Alaska Native", "Native Hawaiian or Other Pacific Islander" and "Two or more races" go in Other | `ethnicity` |
| Veteran status (`Veteran`) | Decline to self-identify · I am not a protected veteran · I identify as a protected veteran | `veteran_status` |
| Disability status (`Disability`) | Decline to self-identify · No disability · Yes, a disability now or in the past | `disability_status`, in the wording of the standard form (CC-305) |

If they chose an ethnicity, ask in plain text whether forms with granular
checkboxes (e.g. a subgroup or country of origin) should get one, and which →
`ethnicity_detailed`. When a form lacks the exact option, agents pick its
decline option.

---

### Section 10: consents → `answers.consents`

A consent is the user's recorded decision: `true` or `false`. "Ask me each
time" writes `~`, which parks every form that asks it so they tick it
themselves.

**Batch 10.1 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Consent to a background check when a form asks? (`Background`) | Yes, consent · No · Ask me each time | `background_check` |
| May employers use AI to screen your application? (`AI screening`) | Yes · No · Ask me each time | `ai_resume_screening` |
| Acknowledge privacy / data-processing notices? (`Data notice`) | Yes · Ask me each time | `data_processing_acknowledgement` |
| Agree to arbitration agreements in applications? (`Arbitration`) | Ask me each time (Recommended) · Yes, accept · No, decline | `arbitration_agreement` |

**Batch 10.2 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Allow an AI notetaker in your interviews? (`AI notes`) | No · Yes · Ask me each time | `ai_interview_notetaker` |
| "I certify this application is accurate and complete" pledges? (`Pledge`) | Yes (Recommended) · Ask me each time | `application_pledges` |
| "I certify I completed this application myself" (or "without AI")? (`Self-done`) | Ask me each time (Recommended) · Yes | `completed_application_myself`. An agent fills the form for them, so this is their call; the default parks |

---

### Section 11: salary and the never-auto-answer list → `answers.preferences.salary_policy`, `answers.never_auto_answer`

By default an agent never types a salary: a required salary field parks the
job. A posting with no stated range always parks a required salary field,
and an optional salary field always stays blank.

**Batch 11.1 · AskUserQuestion**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| How should agents handle desired-salary questions? (`Salary`) | Never answer, park the job (Recommended) · Answer only from the posting's own range | `salary_policy` all `park` for the first; the second opens Batch 11.2 |
| Which questions must an agent never answer? (`Never answer`, multiSelect) | Desired salary / compensation · Current or past pay · Offer deadlines and other offers · Reference names and contacts | `never_auto_answer` (always also: "anything asking for a password, SSN, national insurance number, date of birth or bank details") |

**Batch 11.2 · AskUserQuestion** (only for "Answer only from the posting's own range")

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| One salary box, and the posting states a range: what goes in? (`One number`) | The midpoint of the posted range (Recommended) · Park the job | `salary_policy.posted_range_single_value` (`midpoint` / `park`) |
| Separate minimum and maximum boxes? (`Min / max`) | The posted range (Recommended) · Park the job | `salary_policy.range_field` (`posted_range` / `park`) |
| A dropdown of salary buckets? (`Buckets`) | The bucket holding the value above (Recommended) · Park the job | `salary_policy.bucket_dropdown` (`policy_value` / `park`) |
| May a typed number ever exceed the posted maximum? (`Above max`) | Never above the posted maximum (Recommended) · Allowed | `salary_policy.never_above_posted_max` |

`salary_policy.no_posted_range` is always `park`. Then ask in plain text:
**anything else agents must never answer for you?** Add those, plus every
topic on your "Left blank" list that a form could still ask, to
`never_auto_answer`.

---

### Section 12: the candidate brief and free-text answers → `candidate_profile.md`, `free_text_answers.md`

**Batch 12.1 · AskUserQuestion + draft**

| Question (header) | Options, recommended first | Writes |
|---|---|---|
| Which companies first? (`Company type`) | Startups first · Big tech first · Mid-size first · No preference | the ranked preferences in `candidate_profile.md` |
| What rules a job out for you? (`Ruled out`, multiSelect) | Senior roles or 3+ years required · Security clearance required · Unpaid or commission-only · Fully onsite | the "Not interested in" line in `candidate_profile.md` |

The ranker scores every job 0-100 against `candidate_profile.md`. Draft it
from the resume plus Sections 4 to 6: what they want and where, their status
per country, ranked preferences, what rules a job out, then education
(start and end dates), experience, projects and skills as the resume states
them. Show the draft; they edit and approve it.

**Batch 12.2 · AskUserQuestion, then plain**

| Question (header) | Options | Writes |
|---|---|---|
| Which story answers do you want to write now? (`Stories`, multiSelect) | Why this role (a generic answer) · A project you are proud of · A technical challenge you solved · Anything else we should know | one `## <question>` section each in `free_text_answers.md` |

For each one picked, ask for it in their own words (a few sentences), tidy
grammar only with their approval, and file the approved text. Agents paste
these verbatim when a form asks the matching question and park when nothing
fits. Without them, every essay question parks; that is fine to start.

---

### Section 13: review

1. **Read back a compact summary**: one short table per section, one line per
   key, booleans as Yes / No, `~` and missing keys as "left blank (parks)".
   Work authorization gets its full per-country table again.
2. AskUserQuestion (`Review`): "Everything is right (Recommended)" · "I want
   to fix something". Fix whatever they name, show the changed lines, and ask
   again until they confirm.
3. Write the files and run `.venv/bin/python -m jobbot.profile check`. Fix
   every problem it lists by asking the question behind it (a missing resume
   file, an empty required key such as `education.start_year`, a country with
   no `work_authorization` block). Never fill a key to silence the check.
4. Show the "Left blank" list and the final `never_auto_answer` list, and say
   what each means: those forms park for them.

---

### Section 14: optional extras

**Batch 14.1 · AskUserQuestion**

| Question (header) | Options | Then |
|---|---|---|
| Set up any extras now? (`Extras`, multiSelect) | Telegram notifications · Gmail confirmation checks · Resume keyword tailoring · A nightly schedule | Telegram: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` in `.env` (they paste them). Gmail: the verifier reads confirmations through the claude.ai Gmail connector. Tailoring: a LaTeX resume, `search.resume_tailoring`, `skills_pool.yml` (docs/ats-keywords.md). Schedule: docs/overnight-setup.md. Skip all if they pick none |

---

### Section 15: prove it works, without submitting anything

1. `.venv/bin/python -m jobbot.profile check` prints `ready` (or only
   problems the user chose to leave).
2. `.venv/bin/python -m jobbot.run_personal` discovers and ranks jobs into
   `data/personal_applications.jsonl`. Show the top ten with scores and ask
   whether they look right; if not, sharpen `candidate_profile.md` and rerun.
3. If the browser is set up, fill exactly one real application and stop
   before submit:
   `.venv/bin/python -m jobbot.orchestrator run --mode prepare --skip-discover --limit 1 --portals greenhouse`
   (`--limit` caps each portal, so `--portals` keeps it to one form). Open the
   saved answers (`out/applications/pdfs/DRYRUN-*-answers.json`) with the user
   and check every field, the education start and end dates and every
   work-authorization answer first.
4. Only when they are happy: explain `--mode clean` (it submits only when
   every rule in `docs/playbooks/overnight-agent.md` holds, and parks the
   rest) and suggest watching the first clean run.

Finish by telling them where things live: `profile/` (their answers; rerun
`/onboard` any time to change them), `out/applications/applications.xlsx`
(the tracker), `out/runs/<run>/brief.md` (each run's report).
