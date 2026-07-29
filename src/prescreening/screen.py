"""Note parsing, criterion adjudication, and the per-patient-per-trial report."""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
from pathlib import Path

from . import config, llm, medications, pdf, skills
from .models import (
    Criterion,
    Determinability,
    EligibilityReport,
    Finding,
    FindingState,
    PatientFacts,
    Trial,
    roll_up,
)

MAX_PARALLEL_CRITERIA = 8


# --- Stage 1: note -> structured facts ---------------------------------------


def parse_note(note_pdf: Path) -> PatientFacts:
    text = pdf.read_document(note_pdf, strip_chrome=True)
    return llm.parse(
        profile="adjudication",
        system=skills.load("progress-note-parsing"),
        user=(
            "Extract structured patient facts from the progress note below.\n\n"
            f"<progress_note filename={note_pdf.name!r}>\n{text}\n</progress_note>"
        ),
        schema=PatientFacts,
    )


# --- Stage 2: one criterion -> one finding -----------------------------------


def _render_facts(facts: PatientFacts) -> str:
    payload = facts.model_dump(mode="json", exclude_none=True)
    return json.dumps(payload, indent=2)


def adjudicate_criterion(
    criterion: Criterion, facts: PatientFacts, trial: Trial
) -> Finding:
    matcher_verdict = medications.summarize(facts.medications, trial.medications)

    finding = llm.parse(
        profile="adjudication",
        system=skills.load("criterion-adjudication"),
        user=(
            f"Trial: {trial.trial_id} — {trial.trial_name}\n"
            f"Indication: {trial.indication}\n"
            f"Protocol version: {trial.protocol_version}; "
            f"medication appendix: {trial.appendix_version}\n\n"
            f"<criterion>\n"
            f"id: {criterion.id}\n"
            f"kind: {criterion.kind.value}\n"
            f"category: {criterion.category.value}\n"
            f"absence_semantics: {criterion.absence_semantics.value}\n"
            f"text: {criterion.text}\n"
            f"</criterion>\n\n"
            f"<medication_matcher_verdict>\n{matcher_verdict}\n"
            f"</medication_matcher_verdict>\n\n"
            f"<patient_facts>\n{_render_facts(facts)}\n</patient_facts>"
        ),
        schema=Finding,
        max_tokens=8000,
    )

    # The model chooses the state; identity fields come from the criterion so a
    # hallucinated id can never desynchronize a finding from what it decided.
    return finding.model_copy(
        update={
            "criterion_id": criterion.id,
            "criterion_text": criterion.text,
            "kind": criterion.kind,
        }
    )


# --- Stage 3: roll up into a report ------------------------------------------


def build_report(
    facts: PatientFacts, trial: Trial, findings: list[Finding]
) -> EligibilityReport:
    """Assemble a report from findings that have already been adjudicated.

    Separate from `screen()` so the web UI can stream findings as they resolve and
    still build the report through exactly the same roll-up.
    """
    criteria = trial.criteria()

    checklist = [
        c.text
        for c in criteria
        if c.determinability is Determinability.CRC_CONFIRMS_IN_PERSON
        and next(
            (f.state for f in findings if f.criterion_id == c.id), None
        )
        is FindingState.NO_EVIDENCE
    ]

    return EligibilityReport(
        patient=facts,
        trial_id=trial.trial_id,
        trial_name=trial.trial_name,
        protocol_version=trial.protocol_version,
        appendix_version=trial.appendix_version,
        status=roll_up(findings),
        findings=findings,
        crc_checklist=checklist,
        run_timestamp=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    )


def screen(facts: PatientFacts, trial: Trial) -> EligibilityReport:
    """Adjudicate every criterion for one patient-trial pair and roll up."""
    criteria = trial.criteria()
    with concurrent.futures.ThreadPoolExecutor(MAX_PARALLEL_CRITERIA) as pool:
        findings = list(
            pool.map(lambda c: adjudicate_criterion(c, facts, trial), criteria)
        )
    return build_report(facts, trial, findings)


def screen_all_trials(note_pdf: Path, trials: list[Trial]) -> list[EligibilityReport]:
    """One note, every active trial. Assessments are independent per trial."""
    facts = parse_note(note_pdf)
    return [screen(facts, trial) for trial in trials]


def save_report(report: EligibilityReport, note_name: str) -> Path:
    out = config.REPORTS_DIR / f"{Path(note_name).stem}__{report.trial_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report.model_dump(mode="json"), indent=2) + "\n")
    return out
