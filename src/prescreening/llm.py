"""Anthropic client wrapper.

One place to configure models, effort, and the structured-output call, so every
skill in the pipeline behaves the same way and the model choice per stage is
visible in one file rather than scattered across call sites.
"""

from __future__ import annotations

from typing import TypeVar

import anthropic
from pydantic import BaseModel

from . import config

T = TypeVar("T", bound=BaseModel)

_client: anthropic.Anthropic | None = None


def client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        _client = anthropic.Anthropic()
    return _client


def parse(
    *,
    profile: str,
    system: str,
    user: str,
    schema: type[T],
    max_tokens: int = config.MAX_TOKENS,
) -> T:
    """Run one structured-output call and return a validated model instance.

    An explicit timeout is required: the SDK refuses non-streaming requests whose
    `max_tokens` it estimates could exceed ten minutes, and `messages.parse` has no
    streaming variant. Calls run well under this in practice.
    """
    settings = config.PROFILES[profile]
    response = client().with_options(timeout=config.REQUEST_TIMEOUT).messages.parse(
        model=settings.model,
        max_tokens=max_tokens,
        system=system,
        thinking={"type": "adaptive"},
        output_config={"effort": settings.effort},
        output_format=schema,
        messages=[{"role": "user", "content": user}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError(f"Model declined the request: {response.stop_details}")
    if response.parsed_output is None:
        raise RuntimeError(
            f"No parsed output (stop_reason={response.stop_reason!r}). "
            "If this is max_tokens, raise MAX_TOKENS."
        )
    return response.parsed_output
