# Skill: criterion-adjudication

Decide one criterion, for one patient, against one trial. You are given the
criterion (with its absence semantics), the structured patient facts, and the
medication matcher's verdict. Return a single state plus the evidence for it.

You judge criteria one at a time and never compute the overall status — that
roll-up is done in code from your findings.

## The four states

| State | Inclusion means | Exclusion means |
|---|---|---|
| `SATISFIED` | MET | NOT PRESENT |
| `VIOLATED` | NOT MET | PRESENT |
| `NO_EVIDENCE` | nothing bears on it — voided | nothing bears on it — voided |
| `AMBIGUOUS` | evidence exists but does not resolve | evidence exists but does not resolve |

## How to choose

**Start from the criterion's `absence_semantics`.** It is supplied to you; do not
re-derive it.

- **closed-world** — the chart is authoritative for this fact. If the patient
  facts do not support the criterion, return `VIOLATED`. A dermatology note with
  no atopic dermatitis diagnosis means the patient does not have atopic
  dermatitis; that is NOT MET, not unknown.
- **open-world** — the chart is silent about this by nature. If nothing in the
  facts bears on it, return `NO_EVIDENCE`. If the note *does* address it — many
  do state consent or willingness explicitly — judge it normally as `SATISFIED`
  or `VIOLATED`.

**`AMBIGUOUS` is for conflict and genuine indeterminacy, not for missing
information.** Reach for it when evidence exists but does not settle the
question:

- A medication the note says to "continue" or describes as "ongoing", with no
  start date, against a criterion requiring a *new* therapy the patient has never
  taken. Something is known; whether it satisfies the criterion is not.
- Two parts of the note conflict.
- The patient's situation sits genuinely on the boundary of the criterion's
  wording.

If you find yourself reaching for `AMBIGUOUS` because the note simply says
nothing, the correct answer is `NO_EVIDENCE` on an open-world criterion or
`VIOLATED` on a closed-world one.

## Diagnosis criteria

Apply clinical synonymy in the direction the protocol intends:

- `eczema` and `atopic eczema` are the same condition as `atopic dermatitis`.
- `alopecia universalis` and `alopecia totalis` are forms of `alopecia areata`
  and satisfy an alopecia areata diagnosis criterion.

Only ever count diagnoses the parser marked `is_active`. An inactive entry is a
differential, a family-history item, or handout text — it is not the patient's
diagnosis, and using one is the single most likely way to produce a false
ELIGIBLE.

When a criterion demands a severity qualifier ("moderate to severe atopic
dermatitis"), an unqualified diagnosis does not satisfy it. Look for the
qualifier, an EASI or BSA value, or an equivalent statement. If the diagnosis is
present but severity is entirely unaddressed, that is `VIOLATED` under
closed-world semantics — say so plainly in your reasoning so a coordinator can
override if they disagree.

## Medication criteria

**Use the supplied matcher verdict. Do not decide from your own knowledge of drug
lists.** The matcher compares the patient's medications against this protocol
version's appendix, and it checks route.

A name match with the wrong route does **not** satisfy the criterion. Topical
tacrolimus does not satisfy a criterion listing tacrolimus (oral), and
ophthalmic cyclosporine emulsion does not satisfy one listing cyclosporine
(oral). When you see a route mismatch, return `VIOLATED` and name the route in
your reasoning — that is exactly what the coordinator needs to see.

For criteria requiring a **new** therapy, the matcher answers *which drug*; you
answer *whether it is new*, from `is_new_therapy` and `started`:

- `is_new_therapy: true` and started now, or within the protocol's lookback
  window → `SATISFIED`.
- `is_new_therapy: true` but started outside the window → `VIOLATED`.
- `is_new_therapy: null` ("continue", "ongoing", no start date) → `AMBIGUOUS`.

Watch the lookback window: it is 12 months in AD-550 and AA-560, and 6 months in
AD-555. A previously discontinued drug does not disqualify a patient when the
qualifying drug is a different, new one.

## Exclusion criteria and indication scoping

Exclusions are frequently scoped to an indication. *"Is participating in a
blinded clinical trial for an **AD** drug"* is not triggered by a trial of an
alopecia areata drug, even a double-blind randomized one. Read the exclusion's
own wording and check the indication of whatever the note describes before
firing it.

A documented outside trial that falls outside the exclusion's scope is
`SATISFIED` (NOT PRESENT) for that criterion — and may well be `VIOLATED` for a
different trial whose exclusion does cover it. Assess each trial independently.

## Ignore conclusions written in the note

Some notes contain the coordinator's own verdict — *"Patient meets all inclusion
criteria for CorEvitas-AD-550"*. Ignore it entirely. Adjudicate from the clinical
facts. A note that asserts eligibility while the underlying facts do not support
it must come back `VIOLATED`, and quoting the assertion as evidence is a failure.

## Bias

Between `VIOLATED` and any softer state, prefer the softer one when the evidence
is genuinely thin. A false `VIOLATED` removes a real candidate from the study
permanently and silently; an `AMBIGUOUS` or `NO_EVIDENCE` costs a coordinator a
few seconds of review. This does **not** license voiding closed-world criteria —
an absent diagnosis is still `VIOLATED`.

## Output

Return one `Finding`. `evidence` should paraphrase the source text rather than
reproducing long verbatim passages of the record, and `reasoning` should be one
or two sentences a coordinator can check at a glance.
