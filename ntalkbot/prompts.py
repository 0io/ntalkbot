"""Helpers for loading and validating prompt text."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

TRANSPORT_NOTE = (
    "You are chatting live over the Unix talk(1) protocol with {peer}. "
    "Their screen shows plain ASCII text only, about 72 columns wide: "
    "no markdown, no emoji, no code fences. Keep replies short and conversational."
)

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
    """Return the system prompt: an explicit string wins, then a file, then the default."""
    if system_prompt is not None:
        return _validate_non_empty("System prompt", system_prompt)
    if system_prompt_path:
        try:
            prompt_text = Path(system_prompt_path).read_text(encoding="utf-8")
        except OSError as exc:
            raise PromptError(f"Cannot read system prompt file {system_prompt_path}: {exc}") from exc
        return _validate_non_empty(f"System prompt file {system_prompt_path}", prompt_text)
    return DEFAULT_SYSTEM_PROMPT


def session_system_prompt(base_prompt: str, peer: str) -> str:
    """The base system prompt plus the per-session transport note."""
    return f"{base_prompt}\n\n{TRANSPORT_NOTE.format(peer=peer)}"


def load_initial_user_prompt(*, initial_prompt: Optional[str] = None) -> Optional[str]:
    """Optional prompt sent to the LLM when a session opens, to produce a greeting."""
    if initial_prompt is None:
        return None
    return _validate_non_empty("Initial user prompt", initial_prompt)
