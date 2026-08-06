# How AI was used

Two distinct layers, worth keeping separate: AI *inside* the product, and AI used
*to build* the product.

---

## 1. AI inside the product

The eligibility engine is an LLM pipeline. Three stages call Claude; the fourth
deliberately does not.

| Stage | Model | Effort | Job |
|---|---|---|---|
| Criteria extraction | Claude Opus 5 | high | Protocol PDF → structured I/E criteria + medication table. Runs once per protocol version, coordinator-reviewed. |
| Note parsing | Claude Sonnet 5 | medium | Progress note → structured patient facts. Extracts only. |
| Criterion adjudication | Claude Sonnet 5 | medium | One call per criterion. Returns a state + evidence. ~16 calls per patient. |
| Roll-up | **none** | — | Plain Python reduces findings to ELIGIBLE / INELIGIBLE / NEEDS REVIEW. |

**The key design decision is where AI stops.** The model extracts facts and judges
one criterion at a time; it never computes the verdict. That keeps the output
reproducible and auditable — a wrong report traces to one bad finding rather than
an opaque decision. In a regulated workflow that matters more than the accuracy
delta.

Two supporting choices in the same spirit:

- **Domain rules live in markdown skill files**, not f-strings — a research
  coordinator can correct clinical logic without touching Python.
- **Drug matching is a deterministic RxNorm lookup**, not model recall. The model
  is handed the verdict and told not to reason about drug lists, because the
  eligible-medication appendix changes several times a year.

Structured outputs (`messages.parse()` against Pydantic schemas) mean the model
cannot return a state outside the four-value enum.

---

## 2. AI used to build it

**The entire codebase — ~4,000 lines across Python, the web UI, skills, evals and
docs — was written in Claude Code**, using Claude Opus 5 and Claude Sonnet 5.

What that looked like in practice, beyond code generation:

- **Requirements interrogation before building.** Reading the PRD surfaced four
  contradictory definitions of NEEDS REVIEW and an early-stop rule that would
  have produced false INELIGIBLEs. Those were resolved as product decisions
  before any code was written.
- **Reading the source documents.** All three protocol PDFs and 43 progress notes
  were parsed and analysed to derive the criteria, the medication tables, and the
  adversarial eval cases — including finding that "atopic dermatitis" appears in
  one note only as a ruled-out differential and in patient-education boilerplate.
- **Empirical verification before design.** RxNorm's behaviour was probed with
  live API calls first — which revealed that brand and generic resolve to
  *different* RxCUIs, so the matcher had to normalise to ingredient level. That
  changed the design.
- **Browser automation to verify the UI actually rendered**, not just compiled.
  This caught two real bugs: a stray non-ASCII character in the CSS and an
  escaped apostrophe inside a template literal that was silently killing the
  entire script.
- **Tests that found a real defect.** The medication matcher was falsely matching
  `azelaic acid` to `Mycophenolic acid` on the shared token "acid". Fixed with a
  stop-token set; that case is now the regression test.
- **PHI handling before publishing.** All 41 golden-set patients were
  pseudonymised and the re-identification key git-ignored before the repo went
  public.

**Division of labour.** Product and clinical decisions were human: the four-state
decision model, the closed-world/open-world split, choosing Sonnet 5 at medium
effort for adjudication, deferring enrollment caps. Claude implemented, and
pushed back where the spec was internally inconsistent or where a design would
have inverted the system — most consequentially, catching that treating all
missing evidence as "void" would have marked nearly every patient ELIGIBLE.

---

## Honest limits

- **No subagents were used.** The work ran as a single continuous session. Parallel
  subagents would be a reasonable addition for fanning out the eval, but that is
  not what happened here.
- **No model call has yet run against the Anthropic API.** The build environment
  had no valid key, so the pipeline's accuracy is unmeasured. Everything
  deterministic — roll-up, medication matching, PDF handling, persistence, report
  rendering — has been exercised directly and is verified.
- **Claude wrote the code; it did not validate the clinical logic.** The extracted
  criteria are designed to be reviewed by a research coordinator before any
  patient is screened, and that review has not happened.
