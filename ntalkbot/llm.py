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
        self.history.append({"role": "user", "content": text})
        try:
            reply = self._complete()
        except LLMError:
            # Keep history consistent: drop the unanswered message.
            self.history.pop()
            raise
        self.history.append({"role": "assistant", "content": reply})
        self._trim()
        return reply

    def _messages(self) -> List[Message]:
        return [{"role": "system", "content": self.system_prompt}, *self.history]

    def _trim(self) -> None:
        excess = len(self.history) - self.max_history_messages
        if excess > 0:
            # Drop whole user/assistant pairs from the front.
            excess += excess % 2
            del self.history[:excess]

    def _complete(self) -> str:
        url = f"{self.base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        payload = {"model": self.model, "messages": self._messages()}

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
