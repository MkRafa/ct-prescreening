"""Route-aware medication matching against a trial's eligible-medication table.

Deliberately deterministic. Whether a drug qualifies is a lookup against the
protocol appendix, not something the model should recall -- the appendix changes
several times a year, and the decisive detail is usually route rather than name.

Substance identity comes from RxNorm ingredient resolution (see `rxnorm.py`), so
brand names, biosimilar suffixes, and modified-release pack names all collapse to
the same concept. Route stays text-derived, because an RxNorm ingredient carries
no route and the notes state it plainly.

Real cases from the sample notes that a name-only matcher gets wrong:

    tacrolimus 0.1% ointment topical   vs  Tacrolimus (oral)      -> route mismatch
    cyclosporine 0.05% ophthalmic emul vs  Cyclosporine (oral)    -> route mismatch
    methotrexate 15 mg subcutaneous    vs  Methotrexate injection -> match
    Xeljanz XR                         vs  Tofacitinib (oral)     -> match via RxNorm
    tralokinumab (Adbry)               vs  Tralokinumab-ldrm      -> match via RxNorm
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import rxnorm
from .models import MedicationEntry, PatientMedication, Route

# Substrings that identify a route when a medication string does not state one
# outright. Ordered most specific first.
_ROUTE_MARKERS: list[tuple[Route, tuple[str, ...]]] = [
    (
        Route.TOPICAL,
        (
            "topical", "ointment", "cream", "gel", "lotion", "foam", "emollient",
            "ophthalmic", "eye drop", "emul", "nasal", "shampoo", "solution top",
        ),
    ),
    (
        Route.INJECTION,
        (
            "injection", "subcutaneous", "subcut", " sc ", " iv ", "intravenous",
            "intralesional", "syringe", "pen", "mg/ml", "mg/2 ml", "infusion",
        ),
    ),
    (Route.ORAL, ("oral", "tablet", "tabs", "capsule", " po ", "by mouth", "caps")),
]


def infer_route(text: str) -> Route:
    """Best-effort route from a free-text medication string."""
    lowered = f" {text.lower()} "
    for route, markers in _ROUTE_MARKERS:
        if any(marker in lowered for marker in markers):
            return route
    return Route.OTHER


# Tokens that appear in many unrelated drug names and so cannot, on their own,
# establish that two medications are the same substance. Without this, 'azelaic
# acid' matches 'mycophenolic acid' on the shared word 'acid' and the coordinator
# is shown a spurious route mismatch.
_STOP_TOKENS = frozenset(
    {
        "acid", "salt", "base", "free", "hydrate", "anhydrous", "extended",
        "release", "delayed", "topical", "oral", "injection", "injectable",
        "solution", "suspension", "tablet", "tablets", "capsule", "capsules",
        "cream", "ointment", "emulsion", "ophthalmic", "sodium", "potassium",
        "calcium", "chloride", "phosphate", "citrate", "succinate", "maleate",
        "fumarate", "acetate",
    }
)


def _normalize(name: str) -> str:
    """Strip salt/biosimilar suffixes and punctuation for comparison.

    Protocols write 'Tralokinumab-ldrm' and 'Nemolizumab-ilto'; notes may write
    either form. Dose and unit text is dropped.
    """
    name = name.lower()
    name = re.sub(r"\([^)]*\)", " ", name)  # drop bracketed brand names
    name = re.sub(r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml|%)\b", " ", name)
    name = re.sub(r"-(ldrm|lbkz|ilto|abcd|aacf)\b", "", name)
    name = re.sub(r"\b(sodium|potassium|besylate|acetonide|furoate|propionate|"
                  r"tartrate|hydrochloride|sulfate|dipropionate|mofetil)\b", " ", name)
    return re.sub(r"[^a-z ]+", " ", name).strip()


def _tokens(name: str) -> set[str]:
    """Discriminating tokens only -- see `_STOP_TOKENS`."""
    return {
        t
        for t in _normalize(name).split()
        if len(t) > 3 and t not in _STOP_TOKENS
    }


@dataclass(frozen=True)
class MedicationMatch:
    patient_medication: PatientMedication
    entry: MedicationEntry
    matched_on: str

    def describe(self) -> str:
        return (
            f"{self.patient_medication.name} ({self.patient_medication.route.value}) "
            f"matches {self.entry.non_proprietary_name} ({self.entry.route.value}) "
            f"on {self.matched_on}"
        )


@dataclass(frozen=True)
class RouteMismatch:
    """Right drug, wrong route -- the case worth surfacing to the coordinator."""

    patient_medication: PatientMedication
    entry: MedicationEntry

    def describe(self) -> str:
        return (
            f"{self.patient_medication.name} is {self.patient_medication.route.value}; "
            f"the protocol lists {self.entry.non_proprietary_name} as "
            f"{self.entry.route.value} only"
        )


def _entry_texts(entry: MedicationEntry) -> list[str]:
    return [entry.non_proprietary_name, *entry.brand_names]


def _same_substance(med: PatientMedication, entry: MedicationEntry) -> str | None:
    """Decide whether these are the same drug. Returns how it matched, or None.

    RxNorm ingredient identity is tried first: it resolves brand to generic and
    survives biosimilar suffixes and modified-release pack names, none of which
    share tokens with the protocol's spelling. Token overlap remains the fallback
    for anything RxNorm cannot resolve, and for when RxNav is unreachable -- the
    matcher degrades rather than failing.
    """
    patient_ingredient = rxnorm.ingredient(med.name)
    if patient_ingredient is not None:
        for text in _entry_texts(entry):
            entry_ingredient = rxnorm.ingredient(text)
            if entry_ingredient and entry_ingredient.rxcui == patient_ingredient.rxcui:
                return (
                    f"RxNorm ingredient {patient_ingredient.rxcui} "
                    f"({patient_ingredient.name})"
                )

    med_tokens = _tokens(med.name)
    if med_tokens:
        for text in _entry_texts(entry):
            if _tokens(text) & med_tokens:
                return f"name {text!r}"
    return None


def match(
    medications: list[PatientMedication], table: list[MedicationEntry]
) -> tuple[list[MedicationMatch], list[RouteMismatch]]:
    """Return (matches, route_mismatches) against one trial's medication table.

    Substance identity and route are decided separately and both must hold: a drug
    that is the right substance by the wrong route is reported as a RouteMismatch,
    not silently dropped, because that is the case a coordinator needs to see.
    """
    matches: list[MedicationMatch] = []
    mismatches: list[RouteMismatch] = []

    for med in medications:
        for entry in table:
            how = _same_substance(med, entry)
            if how is None:
                continue
            if med.route is entry.route:
                matches.append(MedicationMatch(med, entry, f"{how} + route"))
            else:
                mismatches.append(RouteMismatch(med, entry))

    return matches, mismatches


def summarize(
    medications: list[PatientMedication], table: list[MedicationEntry]
) -> str:
    """Render the matcher's verdict for the adjudicator prompt."""
    matches, mismatches = match(medications, table)
    lines: list[str] = []
    if matches:
        lines.append("Enrollment-eligible medications found:")
        lines += [f"  - {m.describe()}" for m in matches]
    else:
        lines.append("No enrollment-eligible medication matched this trial's table.")
    if mismatches:
        lines.append("Name matched but route did not (these do NOT qualify):")
        lines += [f"  - {m.describe()}" for m in mismatches]
    return "\n".join(lines)
