"""Core schemas for the pre-screening pipeline.

The state model is the load-bearing part. Every criterion resolves to exactly one
`FindingState`, and the overall eligibility roll-up is plain Python over those
states -- the LLM never does the boolean algebra.
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field, model_validator


class CriterionKind(str, Enum):
    INCLUSION = "inclusion"
    EXCLUSION = "exclusion"


class AbsenceSemantics(str, Enum):
    """What silence in the chart means for this criterion.

    CLOSED_WORLD -- the chart is authoritative. A dermatology note exists to record
    diagnoses, ages, and medications; if it does not say the patient has atopic
    dermatitis, the patient does not have it. Absence is VIOLATED.

    OPEN_WORLD -- the chart is silent by nature. Nothing systematically records
    willingness to consent or to provide personal information. Absence is
    NO_EVIDENCE, which is void and does not block ELIGIBLE.
    """

    CLOSED_WORLD = "closed_world"
    OPEN_WORLD = "open_world"


class Determinability(str, Enum):
    EHR_DETERMINABLE = "ehr_determinable"
    CRC_CONFIRMS_IN_PERSON = "crc_confirms_in_person"


class CriterionCategory(str, Enum):
    DIAGNOSIS = "diagnosis"
    AGE = "age"
    MEDICATION = "medication"
    DISEASE_SEVERITY = "disease_severity"
    CONSENT = "consent"
    PERSONAL_INFORMATION = "personal_information"
    TRIAL_PARTICIPATION = "trial_participation"
    PROCEDURE_WILLINGNESS = "procedure_willingness"
    OTHER = "other"


class Route(str, Enum):
    """Route of administration. Load-bearing: AD-550 and AD-555 list tacrolimus
    (oral) as enrollment-eligible, but topical tacrolimus does not qualify.
    """

    ORAL = "oral"
    INJECTION = "injection"
    TOPICAL = "topical"
    OTHER = "other"


class FindingState(str, Enum):
    """Per-criterion outcome, unified across inclusion and exclusion.

    SATISFIED   -- inclusion MET, or exclusion NOT PRESENT
    VIOLATED    -- inclusion NOT MET, or exclusion PRESENT
    NO_EVIDENCE -- nothing in the note bears on it; void, ignored in the roll-up
    AMBIGUOUS   -- evidence exists but does not resolve to MET or NOT MET
    """

    SATISFIED = "satisfied"
    VIOLATED = "violated"
    NO_EVIDENCE = "no_evidence"
    AMBIGUOUS = "ambiguous"


class EligibilityStatus(str, Enum):
    ELIGIBLE = "ELIGIBLE"
    INELIGIBLE = "INELIGIBLE"
    NEEDS_REVIEW = "NEEDS REVIEW"


# --- Trial database ----------------------------------------------------------


class Criterion(BaseModel):
    id: str = Field(description="Stable id, e.g. AD-555-I2 or AD-555-E1.")
    kind: CriterionKind
    text: str = Field(description="Criterion text as written in the protocol.")
    category: CriterionCategory
    absence_semantics: AbsenceSemantics
    determinability: Determinability
    rationale: str = Field(
        description="Why this absence_semantics and determinability were assigned."
    )


class MedicationEntry(BaseModel):
    non_proprietary_name: str
    route: Route
    drug_class: str = Field(description="e.g. Advanced Biologic Therapies, Small Molecules.")
    brand_names: list[str] = Field(default_factory=list)


class ExtractedCriteria(BaseModel):
    """What the extraction skill returns for one protocol document."""

    trial_id: str
    trial_name: str
    sponsor: str
    indication: str
    protocol_version: str = Field(description="Version and date from the protocol body.")
    appendix_version: str = Field(
        description=(
            "Version and date of the eligible-medications appendix. Versions "
            "independently of the protocol body -- AD-550 body is v1.1 (16-Sep-2024) "
            "while its Appendix A is v1.13 (06-Jan-2025)."
        )
    )
    inclusion: list[Criterion]
    exclusion: list[Criterion]
    medications: list[MedicationEntry]
    excluded_sections: list[str] = Field(
        default_factory=list,
        description="Criteria sections deliberately skipped, e.g. optional sub-studies.",
    )


class Trial(ExtractedCriteria):
    active: bool = True
    source: str = Field(
        default="model-extracted",
        description=(
            "Provenance of this criteria set. 'model-extracted' means it came from "
            "the extraction skill and needs coordinator review; anything else "
            "records how it was authored."
        ),
    )
    reviewed_by: str | None = Field(
        default=None,
        description="Coordinator who approved this extraction. None means unreviewed.",
    )

    @model_validator(mode="after")
    def _reject_empty_criteria(self) -> Trial:
        """A trial with no inclusion criteria would mark every patient eligible.

        Caught at load time so a truncated extraction fails when the JSON is read,
        not silently three stages later inside a coordinator's candidate list.
        """
        if not self.inclusion:
            raise ValueError(
                f"Trial {self.trial_id} has no inclusion criteria. Re-run "
                f"extract-criteria; do not screen patients against it."
            )
        return self

    def criteria(self) -> list[Criterion]:
        return [*self.inclusion, *self.exclusion]


# --- Patient facts -----------------------------------------------------------


class PatientMedication(BaseModel):
    name: str
    route: Route
    dose: str | None = None
    status: str | None = Field(
        default=None, description="e.g. continuing, newly started, ongoing, historical."
    )
    started: str | None = Field(default=None, description="Start date if stated.")
    is_new_therapy: bool | None = Field(
        default=None,
        description=(
            "True only if the note states the patient is starting it now or has never "
            "taken it before. None when the note says 'continue' or 'ongoing' with no "
            "start date -- that is ambiguous, not absent."
        ),
    )
    verbatim: str = Field(description="Source phrase, for the evidence citation.")


class Diagnosis(BaseModel):
    name: str
    is_active: bool = Field(
        description=(
            "False when the term appears only as a ruled-out differential or inside "
            "patient-education boilerplate."
        )
    )
    diagnosed_by_dermatologist: bool | None = None
    severity: str | None = None
    body_surface_area_pct: float | None = None
    verbatim: str


class PatientFacts(BaseModel):
    patient_name: str
    patient_id: str | None = None
    date_of_birth: str | None = None
    age: int | None = None
    sex: str | None = None
    site: str | None = None
    note_date: str | None = None
    diagnoses: list[Diagnosis] = Field(default_factory=list)
    medications: list[PatientMedication] = Field(default_factory=list)
    trial_participation: str | None = Field(
        default=None, description="Verbatim statement about any other trial, else null."
    )
    consent_statements: list[str] = Field(default_factory=list)


# --- Findings and reports ----------------------------------------------------


class Finding(BaseModel):
    criterion_id: str
    criterion_text: str
    kind: CriterionKind
    state: FindingState
    evidence: str | None = Field(
        default=None, description="Paraphrased source text supporting the state."
    )
    reasoning: str

    def display_label(self) -> str:
        """Render the state using the protocol's own vocabulary."""
        if self.state is FindingState.SATISFIED:
            return "MET" if self.kind is CriterionKind.INCLUSION else "NOT PRESENT"
        if self.state is FindingState.VIOLATED:
            return "NOT MET" if self.kind is CriterionKind.INCLUSION else "PRESENT"
        if self.state is FindingState.NO_EVIDENCE:
            return "CANNOT DETERMINE (void)"
        return "AMBIGUOUS"


class EligibilityReport(BaseModel):
    patient: PatientFacts
    trial_id: str
    trial_name: str
    protocol_version: str
    appendix_version: str
    status: EligibilityStatus
    findings: list[Finding]
    crc_checklist: list[str] = Field(
        default_factory=list,
        description="Criteria the chart cannot answer; confirm with the patient in person.",
    )
    run_timestamp: str | None = None

    def blocking_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.state is FindingState.VIOLATED]

    def ambiguous_findings(self) -> list[Finding]:
        return [f for f in self.findings if f.state is FindingState.AMBIGUOUS]


class EmptyCriteriaError(RuntimeError):
    """Raised when a roll-up is attempted with no findings.

    Vacuous truth is the worst possible default here: with no criteria to fail,
    every patient would satisfy every gate and come back ELIGIBLE. A truncated
    extraction, a corrupt trial JSON, or an adjudication step that dropped all its
    findings must fail loudly rather than flood the coordinator with false
    candidates.
    """


def roll_up(findings: list[Finding]) -> EligibilityStatus:
    """Deterministic eligibility roll-up. INELIGIBLE takes precedence.

    - any VIOLATED                       -> INELIGIBLE
    - else any AMBIGUOUS                 -> NEEDS REVIEW
    - else (NO_EVIDENCE is void)         -> ELIGIBLE
    """
    if not findings:
        raise EmptyCriteriaError(
            "Refusing to roll up an empty finding set -- this would report ELIGIBLE "
            "for every patient. Check that the trial's criteria extracted correctly."
        )
    if any(f.state is FindingState.VIOLATED for f in findings):
        return EligibilityStatus.INELIGIBLE
    if any(f.state is FindingState.AMBIGUOUS for f in findings):
        return EligibilityStatus.NEEDS_REVIEW
    return EligibilityStatus.ELIGIBLE
