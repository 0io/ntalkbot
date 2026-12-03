"""Prompt loading for single-character mode (no characters_dir configured)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

DEFAULT_SYSTEM_PROMPT = "You are ntalkbot, a friendly and witty assistant living on a Unix host."


class PromptError(ValueError):
    """Raised when required prompt values are missing or empty."""


def _validate_non_empty(label: str, value: Optional[str]) -> str:
    if value is None:
        raise PromptError(f"{label} is required but was not provided.")
    if not value.strip():
        raise PromptError(f"{label} cannot be empty.")
    return value.strip()


def load_system_prompt(
    *,
    system_prompt: Optional[str] = None,
    system_prompt_path: Optional[str] = None,
) -> str:
    """Return the persona: an explicit string wins, then a file, then the default."""
    if system_prompt is not None:
        return _validate_non_empty("System prompt", system_prompt)
    if system_prompt_path:
        try:
            prompt_text = Path(system_prompt_path).read_text(encoding="utf-8")
        except OSError as exc:
            raise PromptError(f"Cannot read system prompt file {system_prompt_path}: {exc}") from exc
        return _validate_non_empty(f"System prompt file {system_prompt_path}", prompt_text)
    return DEFAULT_SYSTEM_PROMPT


def load_initial_user_prompt(*, initial_prompt: Optional[str] = None) -> Optional[str]:
    """Optional opener instruction used when a session opens, so the bot speaks first."""
    if initial_prompt is None:
        return None
    return _validate_non_empty("Initial user prompt", initial_prompt)
