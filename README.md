# EHR Pre-Screening — Eligibility Engine

Screens dermatology progress notes against clinical trial inclusion/exclusion
criteria extracted from protocol documents. Use Case #3 of the Medovation
automation roadmap; this repo is the Eligibility Analysis Engine, not the EzDerm
browser agent.

## Pipeline

```
protocol PDF ──▶ [1] criteria extraction ──▶ Trial JSON  (once per protocol version,
                     Opus 5 / high              │         human-approved)
                                                │
progress note PDF ──▶ [2] note parsing ──▶ PatientFacts
                          Sonnet 5 / medium     │
                                                ▼
                          [3] adjudication ── one call per criterion ──▶ Finding
                              Sonnet 5 / medium   (medication matcher supplies
                                                   the drug verdict)
                                                ▼
                          [4] roll-up ── plain Python ──▶ EligibilityReport
```

Stage 4 is deliberately not a model call. The LLM extracts and judges individual
criteria; the boolean algebra is code.

### Model profiles

| Stage | Model | Effort | Why |
|---|---|---|---|
| Criteria extraction | `claude-opus-5` | high | Runs three times per protocol version and is reviewed by a coordinator. A mis-extraction corrupts every downstream report. |
| Note parsing | `claude-sonnet-5` | medium | Per patient per week. |
| Criterion adjudication | `claude-sonnet-5` | medium | Per patient × trial × criterion — the volume path. |

Override per stage with `PRESCREENING_ADJUDICATION_MODEL`,
`PRESCREENING_ADJUDICATION_EFFORT`, and the `EXTRACTION_` equivalents.

## Decision model

One progress note per patient — the latest. Each criterion resolves to one state:

| State | Inclusion | Exclusion |
|---|---|---|
| `SATISFIED`   | MET | NOT PRESENT |
| `VIOLATED`    | NOT MET | PRESENT |
| `NO_EVIDENCE` | nothing bears on it — **void** | |
| `AMBIGUOUS`   | evidence exists but does not resolve | |

```
any VIOLATED       -> INELIGIBLE     (takes precedence)
else any AMBIGUOUS -> NEEDS REVIEW
else               -> ELIGIBLE
```

### Absence semantics decide everything

`NO_EVIDENCE` being void keeps unanswerable criteria — consent, willingness to
provide personal information — from parking every promising patient in NEEDS
REVIEW. Applied uniformly it would invert the system: an 85-year-old skin cancer
patient with no AD diagnosis would void the diagnosis criterion and come out
**ELIGIBLE** for the atopic dermatitis registry, as would most of the ~400
patients screened weekly.

So each criterion carries an `absence_semantics` flag, assigned at extraction and
reviewed by the coordinator:

- **closed-world** — the chart is authoritative (diagnosis, age, medication,
  severity). Silence means `VIOLATED`.
- **open-world** — the chart is silent by nature (consent, willingness, outside
  trial participation). Silence means `NO_EVIDENCE`, and the criterion moves to a
  pre-visit checklist instead of gating the status.

## Medication matching is a lookup, not model recall

`medications.py` compares patient medications against the protocol appendix. The
model is given the matcher's verdict and told not to decide from its own
knowledge of drug lists — the appendix changes several times a year, and the
decisive detail is usually route rather than name.

Two independent questions, both of which must hold:

- **Which substance?** Resolved through **RxNorm** (`rxnorm.py`) to an ingredient
  concept, so brand names, biosimilar suffixes, and modified-release pack names
  collapse to one identifier. Token overlap is the fallback.
- **Which route?** Inferred from the note's own wording. An RxNorm ingredient
  carries no route, and the notes state it plainly ("ointment topical",
  "subcutaneous injection").

| Patient medication | Protocol entry | Verdict | Matched via |
|---|---|---|---|
| tacrolimus 0.1% ointment | Tacrolimus (oral) | route mismatch | RxNorm 42316 |
| cyclosporine 0.05% ophthalmic emulsion | Cyclosporine (oral) | route mismatch | RxNorm 3008 |
| methotrexate 15 mg subcutaneous | Methotrexate (injection) | match | RxNorm 6851 |
| Xeljanz XR | Tofacitinib (oral) | match | RxNorm 1357536 — **no shared tokens** |
| tralokinumab (Adbry) | Tralokinumab-ldrm (injection) | match | RxNorm 2589225 |
| Adtralza (EU brand) | Tralokinumab-ldrm (injection) | match | token fallback |

### RxNorm details

Lookups are **cached to disk** (`data/rxnorm_cache.json`, committed) so screening
never depends on RxNav being reachable, and so runs are reproducible. Warm it
after extracting criteria:

```bash
PYTHONPATH=src python3 -m prescreening warm-medications
```

Of the 56 distinct names across the three appendices, 52 resolve. The four that
don't — Adtralza, Jakavi, Hecoria, Rheumatrex — are non-US or discontinued
brands absent from RxNorm, a US terminology. Each sits on a row whose generic
name *does* resolve, and token fallback covers them regardless.

**Offline behaviour is deliberate, not incidental.** With no cache and no
network, matching degrades to token overlap rather than raising: route traps
still fire, common drugs still match, and only the RxNorm-specific wins (brand
packs, biosimilar suffixes) are lost. `tests/test_medications.py` pins this.

Only drug names are sent to RxNorm — never patient identifiers.

## Layout

```
skills/          domain rules as reviewable markdown, loaded as system prompts
  protocol-criteria-extraction.md
  progress-note-parsing.md
  criterion-adjudication.md
src/prescreening/
  models.py       schemas + the deterministic roll-up
  pdf.py          text extraction; strips repeated page banners and footers
  medications.py  route-aware matcher (RxNorm + token fallback)
  rxnorm.py       RxNorm ingredient resolution, disk-cached, offline-safe
  llm.py          the single configured entry point for model calls
  extract_criteria.py   stage 1
  screen.py             stages 2-4
  evaluate.py     golden-set scorer
  store.py        filesystem persistence for uploaded patients and reports
  server.py       Starlette backend; screening streams over SSE
  cli.py
web/index.html    single-file UI, no build step
data/trials/      extracted criteria, one JSON per trial (review before use)
data/patients/    uploaded notes + their reports
data/protocols/   uploaded protocol PDFs
evals/golden.yaml 41 patients x 3 trials = 123 labelled cases
tests/            stdlib unittest; no dev dependency
```

## Setup

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=...
```

## Web UI

```bash
PYTHONPATH=src python3 -m prescreening serve
```

Three views on `http://127.0.0.1:8000`:

- **Dashboard** — counts and a candidate list across every patient × trial pair.
- **Trials** — each trial's inclusion/exclusion criteria with its absence semantics
  (`absence ⇒ fails` vs `absence ⇒ void`), who answers it (chart vs coordinator),
  and the eligible-medication table grouped by drug class with route shown on
  every row. Drop a protocol PDF to add a trial; toggle any trial active/inactive.
- **Patients** — drop a progress note and it is screened against every active
  trial immediately. Findings stream over SSE as each criterion resolves, so with
  three trials (~20 model calls) the coordinator watches it fill in rather than
  waiting on a spinner. Click any patient for the full per-trial report.

**Adding a trial does not retro-screen existing patients** — eligibility for a new
registry has to be computed, not assumed. Use **Re-screen all** on the Patients
view, or per-patient **Re-screen** in the detail dialog.

### Seed trial data

`data/trials/*.json` currently ships hand-transcribed from the three protocol
PDFs so the UI is usable before anyone has an API key. Each carries
`source: "hand-transcribed from protocol PDF (seed data)"`. Running
`extract-criteria` overwrites them with the model's own extraction, which is what
the pipeline is actually meant to produce — and diffing the two is a free first
check on the extractor.

Source PDFs are read from the parent directory; override with
`PRESCREENING_DOCS` and `PRESCREENING_NOTES`.

## Usage

```bash
PYTHONPATH=src python3 -m prescreening serve                 # web UI
PYTHONPATH=src python3 -m prescreening extract-criteria      # once per protocol version
PYTHONPATH=src python3 -m prescreening extract-criteria path/to/new-protocol.pdf
PYTHONPATH=src python3 -m prescreening show-criteria AD-555  # review before screening
PYTHONPATH=src python3 -m prescreening screen path/to/progress-note.pdf
PYTHONPATH=src python3 -m prescreening warm-medications      # cache RxNorm lookups
PYTHONPATH=src python3 -m prescreening eval --curated-only
python3 tests/test_medications.py                            # matcher regression tests
```

## Extraction is human-approved, not automatic

Criteria extraction runs once per protocol version and is reviewed before any
patient is screened. Every criterion carries a `rationale` explaining why its
absence semantics and determinability were assigned — that field is what the
reviewer reads. Two things learned from the real documents:

- **Appendix versions drift from protocol versions.** The AD-550 body is v1.1
  (16-Sep-2024) while its medication Appendix A is v1.13 (06-Jan-2025), and that
  appendix changed six times in about fourteen months. Both are recorded.
- **Protocols contain more than one I/E set.** AD-550 §21.8 defines separate
  criteria for an optional biorepository sub-study; those are skipped and named
  in `excluded_sections`.

## Evals

`evals/golden.yaml` labels 123 patient × trial cases: 10 ELIGIBLE, 2 NEEDS
REVIEW, 111 INELIGIBLE — roughly the real base rate. Scoring is at **criterion**
level, not just status, because a report that reaches the right status through
the wrong findings is the case that silently breaks when a prompt changes.

Two provenance levels: `curated` labels list every criterion expected to fire, so
an unlisted blocker fails the case; `provisional` labels come from an automated
scan and tolerate extra blockers. Confirm the provisional ones with Nafis before
treating them as ground truth.

The adversarial cases come from the real notes rather than being invented:

| Trap | What it catches | Source |
|---|---|---|
| AD as a ruled-out differential | keyword matching | PT-13 |
| AD in patient-education boilerplate | embedding similarity without section awareness | PT-13 |
| eczema under FAMILY HISTORY | attributing a relative's condition to the patient | PT-17 |
| topical vs oral tacrolimus | drug matching that ignores route | PT-13, PT-15 |
| ophthalmic cyclosporine emulsion | same, harder | PT-18 |
| alopecia universalis vs alopecia areata | clinical synonymy | PT-06 |
| AA-drug trial vs AD-scoped exclusion | exclusions applied without indication scoping | PT-12 |
| 8-month start: passes AA-560, fails AD-555 | per-protocol lookback windows (12mo vs 6mo) | PT-06 |
| baricitinib/tofacitinib on AD-555 but not AD-550 | appendix currency | PT-04, PT-05 |
| genuine AD patient failing on route alone | over-eager blocking on diagnosis | PT-15 |

Two error rates are tracked separately. **False INELIGIBLE** drops a real
candidate (PRD target < 2%). **False ELIGIBLE** sends a coordinator to a patient
who does not qualify — in a practice that is overwhelmingly skin-cancer visits
this is the dominant risk, and the PRD does not name it.

### Known eval caveat: the synthetic notes leak the answer

Notes 01–10 each contain a sentence like *"Patient meets all inclusion criteria
for CorEvitas-AD-550: diagnosed with AD by a board-certified dermatologist, 34
years of age (≥18), signed written consent obtained today…"*. A model can read
the conclusion instead of adjudicating, which inflates scores in a way that will
not survive contact with real EzDerm notes — none of the 30 real notes contain
anything like it. The adjudication skill instructs the model to ignore such
statements, but instruction is not proof. Before trusting the ELIGIBLE numbers,
produce redacted copies with those sentences stripped and score both.

## Adding trials and patients

Nothing is keyed to a fixed list of trials. Extraction reads whatever PDF it is
given and takes the trial id from the protocol itself; every later stage
discovers trials by globbing `data/trials/`. A fourth registry is an upload, not
a code change. `SEED_PROTOCOLS` in `config.py` is a convenience for locating the
three protocols that shipped with the project and nothing depends on it.

Two guards sit on this path, because a trial that extracts badly is worse than
one that fails to extract: a `Trial` with no inclusion criteria is rejected when
its JSON is read, and `roll_up()` raises on an empty finding set. Without them a
truncated extraction would mark **every** patient ELIGIBLE.

## Status

Stages 1–4 and the web UI are implemented; the eval harness runs. **Nothing has
been executed against the Anthropic API** — there were no credentials in the
build environment, so the model calls themselves are unverified. Everything
around them (roll-up, medication matching, PDF handling, persistence, SSE
streaming, report rendering) has been exercised directly. Enrollment caps are
deferred by decision; audit logging and CRC override are not built.
