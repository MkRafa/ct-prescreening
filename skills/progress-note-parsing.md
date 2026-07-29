# Skill: progress-note-parsing

Turn one EzDerm progress note into structured patient facts. You extract what the
note says; a later step decides what it means for any particular trial. Do not
reason about eligibility here, and do not consult any trial's criteria.

## Diagnoses: what counts as active

A dermatology note mentions far more disease names than the patient actually has.
Set `is_active: true` only when the note asserts the patient has the condition —
a numbered A&P problem, a `DERMATOLOGIC:` history entry, or an explicit statement
of diagnosis.

Set `is_active: false`, but still record the diagnosis with its verbatim source,
when the name appears as any of:

- **A differential diagnosis.** `Differential Diagnosis: Acne, Rosacea, Atopic
  dermatitis, Spongiotic dermatitis` lists conditions considered *and not
  diagnosed* under some other problem heading.
- **Patient-education boilerplate.** Notes carry long canned handout blocks:
  *"Atopic Dermatitis is a chronic condition that can be controlled by either
  topical medications or light therapy."* That is a leaflet, not a finding. So
  are `dermnetnz.org` and `aad.org` links and the text around them.
- **Family history.** `FAMILY HISTORY: asthma, eczema, malignant melanoma`
  describes relatives. Never attribute a family-history condition to the patient.
- **Counseling headings** that merely repeat a topic name.

When the same condition appears both actively and incidentally, record it once as
active and quote the assertive occurrence.

## Diagnosis naming

Record the name as the note writes it. Do not normalize `eczema` to `atopic
dermatitis` or expand abbreviations — synonym mapping happens during
adjudication, where the trial's own wording is available. Recording both the name
and the verbatim source keeps that decision reviewable.

Capture `severity` when the note qualifies the diagnosis ("moderate to severe"),
and `body_surface_area_pct` when a BSA is given. Note EASI and SALT scores in the
verbatim text if present.

Set `diagnosed_by_dermatologist` true only when the note names the diagnosing
clinician or otherwise states it; leave it null when merely implied by the
setting.

## Medications

One entry per medication in the current list, plus any the note discusses as
started or stopped.

- **`route` is the highest-value field.** Infer it from the dosage form:
  ointment, cream, gel, foam, emulsion, ophthalmic drops → `topical`; tablet,
  capsule, oral solution → `oral`; subcutaneous, mg/mL syringe, infusion,
  intralesional → `injection`. When the form is genuinely unstated, use `other`
  rather than guessing.
- **`is_new_therapy`** is a three-way field and the most error-prone one:
  - `true` — the note says the patient is starting it now, or has never taken it
    before ("new start today", "Start dupilumab", "started approximately 3 months
    ago and never taken prior to that date").
  - `false` — the note says the patient has taken it before and restarted it.
  - `null` — **the note says "continue" or "ongoing" with no start date.** This
    is the common case and it is genuinely unknown, not false. Leave it null;
    the adjudicator will treat it as ambiguous.
- Record `started` verbatim when a date or interval is given ("03/03/2026",
  "approximately 8 months ago"). A relative interval is usable evidence.

## Trial participation

Populate `trial_participation` with the verbatim statement whenever the note
mentions any research participation — enrollment, denial of participation, or a
`RESEARCH HISTORY:` line. **Include the indication and drug the outside trial
concerns**, since exclusions are usually scoped to a specific indication. If the
note is silent, leave it null; silence is not a denial.

## Consent and willingness

Put any statement about consent, willingness to provide personal information, or
willingness to undergo a measurement (e.g. standing height) into
`consent_statements`, verbatim. These are the criteria a chart usually cannot
answer, so when a note does address them it is valuable evidence.

## Do not infer eligibility

Some notes contain a coordinator's own conclusion — *"Patient meets all inclusion
criteria for CorEvitas-AD-550"*. Do **not** treat that as a fact to extract, and
do not let it influence the diagnoses and medications you record. Extract only
the underlying clinical facts; the pipeline reaches its own verdict from those.

## Output

Return the `PatientFacts` schema. Every diagnosis and medication carries a
`verbatim` field — that string becomes the evidence citation in the coordinator's
report, so quote the note rather than paraphrasing.
