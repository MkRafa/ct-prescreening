# Skill: protocol-criteria-extraction

Turn a clinical trial protocol PDF into a structured criteria set plus the
eligible-medication table, ready for per-patient adjudication.

Your output is reviewed and approved once per protocol version by a Clinical
Research Coordinator before it is used. A mis-extraction here silently corrupts
every patient report downstream, so prefer flagging over guessing.

## What to extract

1. **Trial identity** — trial id, registry name, sponsor, indication.
2. **Two version strings, separately.** The protocol body carries its own version
   and date; the eligible-medications appendix carries a *different* one and
   drifts independently. Record both. (Example: the AD-550 body is v1.1,
   16-Sep-2024, while its Appendix A is v1.13, 06-Jan-2025.)
3. **Inclusion and exclusion criteria** for *registry enrollment only*.
4. **The eligible-medications table**, with route of administration as a
   first-class field.

## Scope: enrollment criteria only

Protocols contain more than one I/E set. Extract only the criteria that govern
enrollment into the main registry — normally the "Registry Population" section.

Do **not** extract, and instead name in `excluded_sections`:

- optional sub-study or biorepository criteria (e.g. AD-550 §21.8 lists a
  separate inclusion/exclusion set for the optional biospecimen collection)
- follow-up visit or early-follow-up eligibility rules
- payment or site-qualification criteria

## Splitting criteria

Keep each numbered protocol criterion as one entry. Preserve the protocol's own
wording in `text`; do not paraphrase it into something crisper. Where a criterion
has lettered sub-conditions joined by OR (e.g. "at the time of enrollment OR
within 12 months prior"), keep it as a single criterion with the alternatives in
the text — they are one gate, not two.

Number ids as `<TRIAL>-I<n>` for inclusion and `<TRIAL>-E<n>` for exclusion,
following the protocol's own numbering.

## absence_semantics — the most important field

This decides what silence in a progress note means, and it is the difference
between a working screener and one that marks every patient in the practice
eligible.

**CLOSED_WORLD** — the chart is authoritative for this fact, so absence counts
against the patient. Use for:

- `diagnosis` — a dermatology note exists to record diagnoses. No mention of
  atopic dermatitis means the patient does not have atopic dermatitis.
- `age` — always recorded.
- `medication` — the medication list is maintained and reviewed at each visit.
- `disease_severity` — when the protocol requires a severity qualifier such as
  "moderate to severe", an unqualified diagnosis does not satisfy it.

**OPEN_WORLD** — the chart is silent by nature, so absence proves nothing and the
criterion is voided rather than failed. Use for:

- `consent` — willingness or ability to consent is never charted.
- `personal_information` — willingness to provide name, DOB, address, email.
- `trial_participation` — participation in an outside blinded trial is only
  charted if the patient volunteers it.
- `procedure_willingness` — e.g. willingness to provide standing height.

When genuinely torn, choose OPEN_WORLD and say so in `rationale`. A false
INELIGIBLE removes a real candidate from the study; a void criterion just moves
the check to the coordinator.

## determinability

`ehr_determinable` for anything a progress note can answer — diagnosis, age,
medications, severity scores, body surface area.

`crc_confirms_in_person` for everything in the OPEN_WORLD list above. These
become a short pre-visit checklist attached to the report rather than a gate.

The two fields correlate but are not the same question: `absence_semantics` is
about how to score silence, `determinability` is about who answers it.

## Indication scoping on exclusions

Exclusions are frequently scoped to a specific indication. "Is participating in a
blinded clinical trial for an **AD** drug" excludes AD-drug trials, not every
blinded trial. Keep that scoping in the criterion `text` verbatim — the
adjudicator relies on it.

## The medication table

One entry per drug *and route*. If a protocol lists "Methotrexate oral and
injection" as one row, emit two entries. Route values are `oral`, `injection`,
`topical`, `other`.

Route is not a detail: AD-550 and AD-555 both list tacrolimus (oral) as
enrollment-eligible, and a patient on tacrolimus 0.1% ointment does **not**
qualify on that basis.

Carry over the drug class heading the protocol uses (e.g. "Advanced Biologic
Therapies", "Small Molecules", "Conventional Systemic Therapies") and the brand
names it lists. Protocols state these lists are illustrative and not exhaustive;
extract exactly what is printed and do not add drugs from your own knowledge.

## Output

Return the `ExtractedCriteria` schema. Populate `rationale` on every criterion —
that field is what the coordinator reads when approving the extraction.
