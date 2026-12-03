"""OpenAI chat-completions client with per-conversation history."""

from __future__ import annotations

import logging
import os
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

import requests

logger = logging.getLogger(__name__)

Message = Dict[str, str]


class LLMError(RuntimeError):
    """The LLM request failed permanently."""


@dataclass
class OpenAIChatClient:
    """Keeps one conversation's history and sends it to an OpenAI-compatible API."""

    system_prompt: str
    model: str = "gpt-4o-mini"
    api_key: Optional[str] = None
    base_url: str = "https://api.openai.com/v1"
    timeout_s: float = 60.0
    max_retries: int = 4
    max_history_messages: int = 40
    temperature: Optional[float] = None
    history: List[Message] = field(default_factory=list)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    session: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.system_prompt or not self.system_prompt.strip():
            raise ValueError("system_prompt is required")
        self.api_key = self.api_key or os.getenv("OPENAI_API_KEY")
        if not self.api_key:
            raise ValueError("no OpenAI API key: set openai_api_key in the config or OPENAI_API_KEY")
        if self.session is None:
            self.session = requests.Session()

    def send_message(self, text: str) -> str:
        """Append a user message, return the assistant reply (also recorded)."""
        if not text or not text.strip():
            raise ValueError("text is required")
        return self.reply(text)

    def add_system(self, text: str) -> None:
        """Insert a system note (e.g. a game-master instruction) into the conversation."""
        self.history.append({"role": "system", "content": text})

    def add_assistant(self, text: str) -> None:
        """Record words the character said that the model did not generate (DM puppeting)."""
        self.history.append({"role": "assistant", "content": text})

    def reply(self, user_text: Optional[str] = None) -> str:
        """Generate the next assistant line, optionally after a new user message."""
        added = 0
        if user_text is not None:
            self.history.append({"role": "user", "content": user_text})
            added = 1
        try:
            text = self._complete()
        except LLMError:
            # Keep history consistent: drop the unanswered message.
            if added:
                self.history.pop()
            raise
        self.history.append({"role": "assistant", "content": text})
        self._trim()
        return text

    def complete_once(self, system: str, user: str, *, json_mode: bool = False) -> str:
        """A standalone request that does not touch the conversation history."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        extra = {"response_format": {"type": "json_object"}} if json_mode else {}
        return self._complete(messages, extra)

    def _messages(self) -> List[Message]:
        return [{"role": "system", "content": self.system_prompt}, *self.history]

    def _trim(self) -> None:
        excess = len(self.history) - self.max_history_messages
        if excess > 0:
            del self.history[:excess]
            # Never start mid-exchange with an orphaned assistant line.
            while self.history and self.history[0]["role"] == "assistant":
                del self.history[0]

    def _complete(self, messages: Optional[List[Message]] = None, extra: Optional[Dict[str, Any]] = None) -> str:
        url = f"{self.base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        payload: Dict[str, Any] = {"model": self.model, "messages": messages or self._messages()}
        if self.temperature is not None and extra is None:
            payload["temperature"] = self.temperature
        payload.update(extra or {})

        last_error = "unknown error"
        for attempt in range(1, self.max_retries + 1):
            retry_after: Optional[str] = None
            try:
                response = self.session.post(url, headers=headers, json=payload, timeout=self.timeout_s)
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = f"network error: {exc}"
            else:
                if response.status_code == 200:
                    try:
                        content = response.json()["choices"][0]["message"]["content"]
                    except (ValueError, KeyError, IndexError, TypeError) as exc:
                        raise LLMError(f"unexpected response from {url}: {exc}") from exc
                    return (content or "").strip()
                last_error = f"HTTP {response.status_code}: {_error_text(response)}"
                if response.status_code != 429 and response.status_code < 500:
                    raise LLMError(last_error)
                retry_after = response.headers.get("Retry-After")
            if attempt < self.max_retries:
                delay = _retry_delay(attempt, retry_after)
                logger.warning("LLM request failed (%s); retrying in %.1fs", last_error, delay)
                self.sleep(delay)
        raise LLMError(last_error)


def _retry_delay(attempt: int, retry_after: Optional[str]) -> float:
    if retry_after:
        try:
            return min(float(retry_after), 60.0)
        except ValueError:
            pass
    return min(2 ** (attempt - 1), 30) + random.uniform(0, 0.5)


def _error_text(response: Any) -> str:
    try:
        return str(response.json()["error"]["message"])
    except Exception:
        return (getattr(response, "text", "") or "")[:200]
