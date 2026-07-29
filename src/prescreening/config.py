"""Paths and model configuration."""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Loads ANTHROPIC_API_KEY (and any other override in this file) from a .env file
# at the project root. .env is git-ignored -- the key never gets committed. A
# real shell-exported env var still wins if both are set.
load_dotenv(PROJECT_ROOT / ".env")
SOURCE_DOCS = Path(os.environ.get("PRESCREENING_DOCS", PROJECT_ROOT.parent))

SKILLS_DIR = PROJECT_ROOT / "skills"
WEB_DIR = PROJECT_ROOT / "web"
EVALS_DIR = PROJECT_ROOT / "evals"

DATA_DIR = PROJECT_ROOT / "data"
TRIALS_DIR = DATA_DIR / "trials"          # extracted criteria, one JSON per trial
REPORTS_DIR = DATA_DIR / "reports"        # one JSON per patient-trial pair
PROTOCOLS_DIR = DATA_DIR / "protocols"    # uploaded protocol PDFs
PATIENTS_DIR = DATA_DIR / "patients"      # uploaded progress note PDFs

NOTES_DIR = Path(os.environ.get("PRESCREENING_NOTES", SOURCE_DOCS / "progress notes"))

MAX_TOKENS = 32000
REQUEST_TIMEOUT = 900.0  # seconds


class ModelProfile(NamedTuple):
    model: str
    effort: str


# Criteria extraction runs once per protocol version and is human-approved, so it
# is worth the strongest model. Adjudication runs per patient per trial per
# criterion -- thousands of calls a week -- and is deliberately cheaper.
PROFILES: dict[str, ModelProfile] = {
    "extraction": ModelProfile(
        os.environ.get("PRESCREENING_EXTRACTION_MODEL", "claude-opus-5"),
        os.environ.get("PRESCREENING_EXTRACTION_EFFORT", "high"),
    ),
    "adjudication": ModelProfile(
        os.environ.get("PRESCREENING_ADJUDICATION_MODEL", "claude-sonnet-5"),
        os.environ.get("PRESCREENING_ADJUDICATION_EFFORT", "medium"),
    ),
}

# Convenience only: lets `extract-criteria AA-560` find the seed protocols that
# shipped with the project. Nothing else depends on this -- trials are discovered
# by globbing TRIALS_DIR, so a protocol uploaded through the UI or passed by path
# needs no entry here.
SEED_PROTOCOLS: dict[str, str] = {
    "AA-560": "CorEvitas AA-560 Registry Protocol V1.0 Mar 2023 (1).1.pdf",
    "AD-550": "CorEvitas AD-550 Registry Protocol (V1.1 Clean) (16-Sep-2024) (16) (2).1.pdf",
    "AD-555": "CorEvitas AD-555 Adolescent Registry 22Feb2024.1.pdf",
}


def seed_protocol_path(trial_id: str) -> Path:
    """Locate a seed protocol PDF, checking the trials folder then the docs root."""
    try:
        filename = SEED_PROTOCOLS[trial_id]
    except KeyError:
        raise KeyError(
            f"No seed protocol for {trial_id!r}; known: {sorted(SEED_PROTOCOLS)}. "
            f"For any other trial, pass the PDF path directly."
        ) from None

    for folder in (SOURCE_DOCS / "trials", SOURCE_DOCS, PROTOCOLS_DIR):
        candidate = folder / filename
        if candidate.exists():
            return candidate
    return SOURCE_DOCS / filename


def trial_json_path(trial_id: str) -> Path:
    return TRIALS_DIR / f"{safe_stem(trial_id)}.json"


def safe_stem(value: str) -> str:
    """Filesystem-safe identifier. Trial ids and patient names come from model
    output and uploaded filenames, so neither is trusted as a path component."""
    cleaned = "".join(c if c.isalnum() or c in "-_" else "_" for c in value).strip("_")
    return cleaned or "unnamed"


def ensure_dirs() -> None:
    for folder in (TRIALS_DIR, REPORTS_DIR, PROTOCOLS_DIR, PATIENTS_DIR):
        folder.mkdir(parents=True, exist_ok=True)
