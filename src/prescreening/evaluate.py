"""Eval runner.

Scores the pipeline against `evals/golden.yaml` at two levels:

- **status accuracy** -- did the report reach the labelled ELIGIBLE / INELIGIBLE /
  NEEDS REVIEW?
- **criterion accuracy** -- did it get there via the right findings? A report that
  lands on the right status through the wrong reasoning is counted as a failure,
  because that is the case that silently breaks when a prompt changes.

Two error rates are tracked separately because they are not equally bad:

- **false ELIGIBLE** -- a patient the coordinator approaches who does not qualify.
  In a practice that is overwhelmingly skin-cancer visits this is the dominant
  risk, and the PRD does not name it.
- **false INELIGIBLE** -- a real candidate silently dropped. PRD target: < 2%.
"""

from __future__ import annotations

import dataclasses
import json
from collections import Counter
from pathlib import Path

import yaml

from . import config
from .models import EligibilityReport, EligibilityStatus, FindingState


@dataclasses.dataclass
class Case:
    patient_id: str
    note_file: str
    trial_id: str
    expected_status: EligibilityStatus
    expected_blocking: list[str]
    expected_ambiguous: list[str]
    expected_void: list[str]
    provenance: str
    note: str | None = None


def _load_patient_map() -> dict[str, dict]:
    """Pseudonym -> real note filename.

    The published golden set carries only `PT-nn` identifiers; the key that maps
    them back to real notes is git-ignored and stays on the machine holding the
    charts. Without it the eval cannot resolve source files -- which is the
    intended behaviour for anyone who only has the repository.
    """
    path = config.EVALS_DIR / "patient_map.local.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def load_cases(path: Path | None = None) -> list[Case]:
    path = path or config.EVALS_DIR / "golden.yaml"
    data = yaml.safe_load(path.read_text())
    patient_map = _load_patient_map()

    cases: list[Case] = []
    for patient in data["patients"]:
        note_file = patient_map.get(patient["id"], {}).get("source_file", patient["file"])
        for trial_id, expected in patient["expected"].items():
            cases.append(
                Case(
                    patient_id=patient["id"],
                    note_file=note_file,
                    trial_id=trial_id,
                    expected_status=EligibilityStatus(expected["status"]),
                    expected_blocking=expected.get("blocking", []),
                    expected_ambiguous=expected.get("ambiguous", []),
                    expected_void=expected.get("void", []),
                    provenance=patient.get("provenance", "curated"),
                    note=expected.get("note"),
                )
            )
    return cases


@dataclasses.dataclass
class CaseResult:
    case: Case
    actual_status: EligibilityStatus
    status_ok: bool
    criteria_ok: bool
    detail: list[str]

    @property
    def passed(self) -> bool:
        return self.status_ok and self.criteria_ok


def score_case(case: Case, report: EligibilityReport) -> CaseResult:
    detail: list[str] = []
    status_ok = report.status is case.expected_status
    if not status_ok:
        detail.append(
            f"status: expected {case.expected_status.value}, got {report.status.value}"
        )

    by_state: dict[FindingState, set[str]] = {}
    for finding in report.findings:
        by_state.setdefault(finding.state, set()).add(finding.criterion_id)

    checks = (
        ("blocking", case.expected_blocking, by_state.get(FindingState.VIOLATED, set())),
        ("ambiguous", case.expected_ambiguous, by_state.get(FindingState.AMBIGUOUS, set())),
        ("void", case.expected_void, by_state.get(FindingState.NO_EVIDENCE, set())),
    )

    criteria_ok = True
    for label, expected, actual in checks:
        missing = set(expected) - actual
        if missing:
            criteria_ok = False
            detail.append(f"{label}: expected {sorted(missing)} but did not fire")

    # On curated cases the `blocking` list is exhaustive, so any unlisted VIOLATED
    # finding means the report reached its status through unexpected reasoning --
    # a real miss even when the status happens to match. Provisional labels come
    # from an automated scan and list only the criterion we are confident about,
    # so extra blockers there are tolerated.
    if case.provenance == "curated":
        unexpected = (
            by_state.get(FindingState.VIOLATED, set()) - set(case.expected_blocking)
        )
        if unexpected:
            criteria_ok = False
            detail.append(f"unexpected blocking criteria: {sorted(unexpected)}")

    return CaseResult(case, report.status, status_ok, criteria_ok, detail)


@dataclasses.dataclass
class Summary:
    results: list[CaseResult]

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def status_accuracy(self) -> float:
        return self._rate(sum(r.status_ok for r in self.results))

    @property
    def criterion_accuracy(self) -> float:
        return self._rate(sum(r.passed for r in self.results))

    @property
    def false_eligible(self) -> list[CaseResult]:
        return [
            r
            for r in self.results
            if r.actual_status is EligibilityStatus.ELIGIBLE
            and r.case.expected_status is not EligibilityStatus.ELIGIBLE
        ]

    @property
    def false_ineligible(self) -> list[CaseResult]:
        return [
            r
            for r in self.results
            if r.actual_status is EligibilityStatus.INELIGIBLE
            and r.case.expected_status is not EligibilityStatus.INELIGIBLE
        ]

    def confusion(self) -> Counter[tuple[str, str]]:
        return Counter(
            (r.case.expected_status.value, r.actual_status.value) for r in self.results
        )

    def _rate(self, hits: int) -> float:
        return hits / self.total if self.total else 0.0

    def render(self) -> str:
        lines = [
            f"cases                {self.total}",
            f"status accuracy      {self.status_accuracy:.1%}",
            f"criterion accuracy   {self.criterion_accuracy:.1%}",
            f"false ELIGIBLE       {len(self.false_eligible)} "
            f"({self._rate(len(self.false_eligible)):.1%})",
            f"false INELIGIBLE     {len(self.false_ineligible)} "
            f"({self._rate(len(self.false_ineligible)):.1%})  [PRD target < 2%]",
            "",
            "confusion (expected -> actual):",
        ]
        for (expected, actual), n in sorted(self.confusion().items()):
            marker = "  " if expected == actual else "! "
            lines.append(f"  {marker}{expected:<13} -> {actual:<13} {n}")

        failures = [r for r in self.results if not r.passed]
        if failures:
            lines += ["", "failures:"]
            for r in failures:
                lines.append(f"  {r.case.patient_id} x {r.case.trial_id}")
                lines += [f"      {d}" for d in r.detail]
        return "\n".join(lines)
