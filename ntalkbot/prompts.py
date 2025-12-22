"""Helpers for loading and validating prompt text."""

from __future__ import annotations

from pathlib import Path
from typing import Optional


class PromptError(ValueError):
    """Raised when required prompt values are missing or empty."""


def _validate_non_empty(label: str, value: Optional[str]) -> str:
    if value is None:
        raise PromptError(f"{label} is required but was not provided.")
    if not value.strip():
        raise PromptError(f"{label} cannot be empty.")
    return value


def load_system_prompt(
    *,
    system_prompt: Optional[str] = None,
    system_prompt_path: Optional[str] = None,
) -> str:
    """Return the system prompt from a file or a provided string.

    File-based prompts take precedence when a path is supplied.
    """

    if system_prompt_path:
        prompt_path = Path(system_prompt_path)
        prompt_text = prompt_path.read_text(encoding="utf-8")
        return _validate_non_empty("System prompt file contents", prompt_text)

    if system_prompt is not None:
        return _validate_non_empty("System prompt", system_prompt)

    raise PromptError("System prompt must be provided as a string or file path.")


def load_initial_user_prompt(
    *,
    initial_prompt: Optional[str] = None,
    fallback_prompt: Optional[str] = None,
) -> str:
    """Return the initial user prompt from CLI or configuration fallback."""

    if initial_prompt is not None:
        return _validate_non_empty("Initial user prompt", initial_prompt)

    return _validate_non_empty("Initial user prompt", fallback_prompt)
