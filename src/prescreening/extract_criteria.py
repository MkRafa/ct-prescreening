"""Protocol PDF -> structured criteria + eligible-medication table.

Nothing downstream is keyed to a fixed list of trials: extraction reads whatever
PDF it is given and takes the trial id from the protocol itself, and the rest of
the pipeline discovers trials by globbing the trials folder. Adding a fourth
registry is an upload, not a code change.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import config, llm, pdf, skills
from .models import ExtractedCriteria, Trial


def extract_from_pdf(protocol_pdf: Path, trial_id: str | None = None) -> ExtractedCriteria:
    """Extract criteria from any protocol PDF.

    `trial_id` is a hint only. When omitted, the model reads the registry id out
    of the protocol, which is what makes uploading an unknown trial work.
    """
    document = pdf.read_document(protocol_pdf)
    target = (
        f"trial {trial_id}"
        if trial_id
        else "the trial described in the protocol (read its registry id from the document)"
    )

    return llm.parse(
        profile="extraction",
        system=skills.load("protocol-criteria-extraction"),
        user=(
            f"Extract the enrollment criteria and eligible-medication table for "
            f"{target} from the protocol below.\n\n"
            f"<protocol filename={protocol_pdf.name!r}>\n{document}\n</protocol>"
        ),
        schema=ExtractedCriteria,
    )


def extract(trial_id: str, protocol_pdf: Path | None = None) -> ExtractedCriteria:
    """Extract one of the seed protocols by trial id."""
    return extract_from_pdf(protocol_pdf or config.seed_protocol_path(trial_id), trial_id)


def save(criteria: ExtractedCriteria, *, active: bool = True) -> Path:
    trial = Trial(**criteria.model_dump(), active=active)
    out = config.trial_json_path(trial.trial_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(trial.model_dump(mode="json"), indent=2) + "\n")
    return out


def load_trial(trial_id: str) -> Trial:
    return Trial.model_validate_json(config.trial_json_path(trial_id).read_text())


def load_all_trials() -> list[Trial]:
    """Every trial on disk, active or not. Invalid JSON is skipped loudly."""
    trials: list[Trial] = []
    for path in sorted(config.TRIALS_DIR.glob("*.json")):
        try:
            trials.append(Trial.model_validate_json(path.read_text()))
        except Exception as exc:  # a truncated extraction must not screen patients
            print(f"Skipping unusable trial file {path.name}: {exc}")
    return trials


def load_active_trials() -> list[Trial]:
    return [t for t in load_all_trials() if t.active]


def set_active(trial_id: str, active: bool) -> Trial:
    trial = load_trial(trial_id)
    updated = trial.model_copy(update={"active": active})
    config.trial_json_path(trial_id).write_text(
        json.dumps(updated.model_dump(mode="json"), indent=2) + "\n"
    )
    return updated
