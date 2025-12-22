"""Runtime loop for coordinating ntalk input and LLM responses."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

from ntalkbot.ntalk import ReceivedText


class SessionProtocol(Protocol):
    def receive_text(self, timeout: Optional[float] = None) -> Optional[ReceivedText]:
        ...

    def send_raw(self, text: str) -> None:
        ...


LLMCallable = Callable[[str], str]


@dataclass
class RuntimeConfig:
    flush_interval_seconds: float
    typing_speed_chars_per_sec: float


class RuntimeLoop:
    def __init__(
        self,
        session: SessionProtocol,
        llm_callable: LLMCallable,
        config: RuntimeConfig,
        *,
        stop_event: Optional[threading.Event] = None,
    ) -> None:
        self._session = session
        self._llm_callable = llm_callable
        self._config = config
        self._stop_event = stop_event or threading.Event()

    @property
    def stop_event(self) -> threading.Event:
        return self._stop_event

    def request_stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        buffer: list[str] = []
        last_flush = time.monotonic()
        while True:
            timeout = self._compute_timeout(last_flush)
            received = self._session.receive_text(timeout=timeout)
            if received is not None:
                buffer.append(received.text)

            now = time.monotonic()
            if buffer and (now - last_flush) >= self._config.flush_interval_seconds:
                self._flush(buffer)
                buffer.clear()
                last_flush = now

            if self._stop_event.is_set():
                self._drain_queue(buffer)
                if buffer:
                    self._flush(buffer)
                break

    def _compute_timeout(self, last_flush: float) -> float:
        remaining = self._config.flush_interval_seconds - (time.monotonic() - last_flush)
        return max(0.0, remaining)

    def _drain_queue(self, buffer: list[str]) -> None:
        while True:
            received = self._session.receive_text(timeout=0)
            if received is None:
                break
            buffer.append(received.text)

    def _flush(self, buffer: list[str]) -> None:
        prompt = "\n".join(buffer)
        response = self._llm_callable(prompt)
        if response:
            self._type_response(response)

    def _type_response(self, response: str) -> None:
        delay = 1 / self._config.typing_speed_chars_per_sec
        for character in response:
            self._session.send_raw(character)
            time.sleep(delay)
