"""Filesystem-backed persistence for uploaded patients and their reports.

Deliberately plain JSON on disk: the POC has one coordinator and a few hundred
patients a week, and a directory that can be inspected with `cat` is easier to
audit than a database. Swapping this module out is the migration path.
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .models import EligibilityReport, EligibilityStatus, PatientFacts


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


@dataclass
class PatientRecord:
    key: str
    note_filename: str
    uploaded_at: str
    facts: PatientFacts | None = None
    reports: list[EligibilityReport] = field(default_factory=list)
    error: str | None = None

    @property
    def note_path(self) -> Path:
        return config.PATIENTS_DIR / f"{self.key}.pdf"

    def summary(self) -> dict:
        counts: dict[str, int] = {s.value: 0 for s in EligibilityStatus}
        for report in self.reports:
            counts[report.status.value] += 1
        return {
            "key": self.key,
            "note_filename": self.note_filename,
            "uploaded_at": self.uploaded_at,
            "name": self.facts.patient_name if self.facts else self.note_filename,
            "patient_id": self.facts.patient_id if self.facts else None,
            "age": self.facts.age if self.facts else None,
            "sex": self.facts.sex if self.facts else None,
            "note_date": self.facts.note_date if self.facts else None,
            "counts": counts,
            "trials_screened": len(self.reports),
            "error": self.error,
        }


def _record_path(key: str) -> Path:
    return config.PATIENTS_DIR / f"{key}.json"


def save_note(filename: str, content: bytes) -> str:
    """Persist an uploaded note PDF and return its record key."""
    config.ensure_dirs()
    key = config.safe_stem(Path(filename).stem)
    # Never overwrite a different patient's note under the same sanitized name.
    candidate, n = key, 2
    while _record_path(candidate).exists():
        candidate, n = f"{key}_{n}", n + 1

    (config.PATIENTS_DIR / f"{candidate}.pdf").write_bytes(content)
    write(PatientRecord(key=candidate, note_filename=filename, uploaded_at=_now()))
    return candidate


def save_protocol(filename: str, content: bytes) -> Path:
    config.ensure_dirs()
    path = config.PROTOCOLS_DIR / f"{config.safe_stem(Path(filename).stem)}.pdf"
    path.write_bytes(content)
    return path


def write(record: PatientRecord) -> None:
    config.ensure_dirs()
    _record_path(record.key).write_text(
        json.dumps(
            {
                "key": record.key,
                "note_filename": record.note_filename,
                "uploaded_at": record.uploaded_at,
                "facts": record.facts.model_dump(mode="json") if record.facts else None,
                "reports": [r.model_dump(mode="json") for r in record.reports],
                "error": record.error,
            },
            indent=2,
        )
        + "\n"
    )


def read(key: str) -> PatientRecord | None:
    path = _record_path(key)
    if not path.exists():
        return None
    raw = json.loads(path.read_text())
    return PatientRecord(
        key=raw["key"],
        note_filename=raw["note_filename"],
        uploaded_at=raw["uploaded_at"],
        facts=PatientFacts.model_validate(raw["facts"]) if raw.get("facts") else None,
        reports=[EligibilityReport.model_validate(r) for r in raw.get("reports", [])],
        error=raw.get("error"),
    )


def list_patients() -> list[PatientRecord]:
    config.ensure_dirs()
    records = [r for p in config.PATIENTS_DIR.glob("*.json") if (r := read(p.stem))]
    return sorted(records, key=lambda r: r.uploaded_at, reverse=True)


def delete(key: str) -> None:
    for path in (_record_path(key), config.PATIENTS_DIR / f"{key}.pdf"):
        path.unlink(missing_ok=True)
