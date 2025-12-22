"""OpenAI chat client wrapper for ntalkbot."""

from __future__ import annotations

import json
import os
import random
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import requests


@dataclass
class OpenAIChatClient:
    """Simple OpenAI chat client with conversation history."""

    system_prompt: str
    initial_user_prompt: Optional[str] = None
    model: str = "gpt-4o-mini"
    api_key: Optional[str] = None
    base_url: str = "https://api.openai.com/v1"
    timeout_s: int = 30
    max_retries: int = 5
    history: Optional[List[Dict[str, str]]] = None

    def __post_init__(self) -> None:
        if not self.system_prompt:
            raise ValueError("system_prompt is required")

        self.api_key = self.api_key or os.getenv("OPENAI_API_KEY")
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is not set and api_key was not provided")

        if self.history is None:
            self.history = [{"role": "system", "content": self.system_prompt}]
            if self.initial_user_prompt:
                self.history.append({"role": "user", "content": self.initial_user_prompt})
        else:
            # Ensure the system prompt is always first
            if not self.history or self.history[0].get("role") != "system":
                self.history.insert(0, {"role": "system", "content": self.system_prompt})

    def send_message(self, text: str) -> str:
        """Send a user message and return the assistant reply."""
        if not text:
            raise ValueError("text is required")

        self.history.append({"role": "user", "content": text})
        response = self._chat_completion(self.history)
        assistant_text = response["choices"][0]["message"]["content"]
        self.history.append({"role": "assistant", "content": assistant_text})
        return assistant_text

    def _chat_completion(self, messages: List[Dict[str, str]]) -> Dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload = {"model": self.model, "messages": messages}

        last_error: Optional[Exception] = None
        for attempt in range(1, self.max_retries + 1):
            try:
                response = requests.post(
                    url,
                    headers=headers,
                    data=json.dumps(payload),
                    timeout=self.timeout_s,
                )
                if response.status_code == 429 or response.status_code >= 500:
                    raise requests.HTTPError(
                        f"OpenAI API error {response.status_code}",
                        response=response,
                    )
                response.raise_for_status()
                return response.json()
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError) as exc:
                last_error = exc
                if attempt == self.max_retries:
                    break
                self._backoff_sleep(attempt, getattr(exc, "response", None))

        raise RuntimeError("OpenAI API request failed") from last_error

    def _backoff_sleep(self, attempt: int, response: Optional[requests.Response]) -> None:
        retry_after = None
        if response is not None:
            retry_after = response.headers.get("Retry-After")
        if retry_after:
            try:
                time.sleep(float(retry_after))
                return
            except ValueError:
                pass
        base = min(2 ** (attempt - 1), 32)
        jitter = random.uniform(0, 0.5)
        time.sleep(base + jitter)
