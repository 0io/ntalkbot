"""Drives one talk session: collect what the peer types, reply via the LLM."""

from __future__ import annotations

import logging
import re
import textwrap
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

from ntalkbot.connection import IncomingText

logger = logging.getLogger(__name__)

ERROR_REPLY = "[ntalkbot: sorry, I could not reach my brain just now - try again]"

# Common typographic characters LLMs emit that have obvious ASCII forms.
_ASCII_MAP = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"',
        "–": "-", "—": "--", "―": "--", "−": "-", "…": "...",
        " ": " ", "•": "*", "·": "*", "→": "->", "←": "<-",
    }
)


class Connection(Protocol):
    peer: str
    peer_edit_chars: bytes

    @property
    def closed(self) -> bool: ...

    def recv(self, timeout: Optional[float] = None) -> Optional[bytes]: ...

    def send(self, text: str) -> bool: ...

    def type_text(self, text: str, chars_per_sec: float) -> bool: ...

    def close(self) -> None: ...


@dataclass
class ConversationConfig:
    flush_interval_seconds: float = 1.5
    partial_line_timeout_seconds: float = 6.0
    typing_speed_chars_per_sec: float = 25.0
    line_width: int = 72
    idle_timeout_seconds: float = 600.0
    poll_interval_seconds: float = 0.1


def to_ascii(text: str) -> str:
    text = text.translate(_ASCII_MAP)
    text = unicodedata.normalize("NFKD", text)
    return text.encode("ascii", errors="ignore").decode("ascii")


_MD_FENCE = re.compile(r"^\s*```.*$", re.MULTILINE)
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_MD_EMPHASIS = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_MD_CODE = re.compile(r"`([^`\n]+)`")


def strip_markdown(text: str) -> str:
    """Remove the markdown LLMs use most, which a talk screen shows literally."""
    text = _MD_FENCE.sub("", text)
    text = _MD_HEADING.sub("", text)
    text = _MD_EMPHASIS.sub(r"\2", text)
    return _MD_CODE.sub(r"\1", text)


def format_reply(text: str, width: int) -> str:
    """Plain ASCII, wrapped to ``width``, one trailing newline."""
    lines: list[str] = []
    for paragraph in strip_markdown(to_ascii(text)).replace("\r", "").split("\n"):
        stripped = paragraph.rstrip()
        if not stripped:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        indent = stripped[: len(stripped) - len(stripped.lstrip())]
        lines.extend(
            textwrap.wrap(
                stripped,
                width=width,
                subsequent_indent=indent,
                break_long_words=True,
                break_on_hyphens=False,
            )
        )
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


class Conversation:
    """Runs until the peer hangs up, the idle timeout passes, or ``stop()``."""

    def __init__(
        self,
        connection: Connection,
        reply: Callable[[str], str],
        config: ConversationConfig,
        *,
        greeting_prompt: Optional[str] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._conn = connection
        self._reply = reply
        self._config = config
        self._greeting_prompt = greeting_prompt
        self._clock = clock
        self._incoming = IncomingText()
        self._incoming.set_edit_chars(connection.peer_edit_chars)
        self._lock = threading.Lock()
        self._last_input = clock()
        self._last_activity = clock()
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        reader = threading.Thread(target=self._read_loop, name=f"talk-read-{self._conn.peer}", daemon=True)
        reader.start()
        try:
            if self._greeting_prompt:
                self._respond(self._greeting_prompt)
            while not self._stop.is_set() and not self._conn.closed:
                prompt = self._take_ready_prompt()
                if prompt:
                    logger.info("%s> %s", self._conn.peer, prompt.replace("\n", " / "))
                    self._respond(prompt)
                    continue
                if self._clock() - self._last_activity >= self._config.idle_timeout_seconds:
                    logger.info("hanging up on %s after %.0fs idle", self._conn.peer, self._config.idle_timeout_seconds)
                    self._conn.type_text(
                        "\n[ntalkbot: idle too long, hanging up. bye!]\n", self._config.typing_speed_chars_per_sec
                    )
                    break
                time.sleep(self._config.poll_interval_seconds)
        finally:
            self._stop.set()
            self._conn.close()
            reader.join(timeout=1.0)
            logger.info("session with %s ended", self._conn.peer)

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            data = self._conn.recv(timeout=0.25)
            if data is None:
                return
            if data:
                with self._lock:
                    self._incoming.feed(data)
                    self._last_input = self._last_activity = self._clock()

    def _take_ready_prompt(self) -> str:
        with self._lock:
            idle = self._clock() - self._last_input
            ready = (self._incoming.has_complete_lines and idle >= self._config.flush_interval_seconds) or (
                self._incoming.has_partial_line and idle >= self._config.partial_line_timeout_seconds
            )
            return self._incoming.take() if ready else ""

    def _respond(self, prompt: str) -> None:
        try:
            answer = self._reply(prompt)
        except Exception as exc:  # noqa: BLE001 - one bad turn must not end the session
            logger.error("LLM failed for %s: %s", self._conn.peer, exc)
            answer = ERROR_REPLY
        text = format_reply(answer, self._config.line_width)
        if text:
            logger.info("%s< %s", self._conn.peer, text.strip().replace("\n", " / "))
            self._conn.type_text(text, self._config.typing_speed_chars_per_sec)
        self._last_activity = self._clock()
