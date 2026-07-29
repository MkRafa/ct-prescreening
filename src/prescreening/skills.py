"""Skill loading.

Skills are markdown files under `skills/`. They hold the domain rules -- what a
criterion means, how to score silence, which sections to skip -- so those rules
live in reviewable prose rather than buried in f-strings.
"""

from __future__ import annotations

from functools import lru_cache

from . import config


@lru_cache(maxsize=None)
def load(name: str) -> str:
    path = config.SKILLS_DIR / f"{name}.md"
    if not path.exists():
        available = sorted(p.stem for p in config.SKILLS_DIR.glob("*.md"))
        raise FileNotFoundError(f"No skill {name!r}; available: {available}")
    return path.read_text()
