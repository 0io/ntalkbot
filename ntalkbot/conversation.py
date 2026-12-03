"""Drives one talk session: a character conversing with one player."""

from __future__ import annotations

import logging
import queue
import random
import re
import textwrap
import threading
import time
import unicodedata
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

from ntalkbot.character import Character
from ntalkbot.connection import IncomingText
from ntalkbot.transcript import Transcript
from ntalkbot.typist import RETRACTION, keystrokes

logger = logging.getLogger(__name__)

ERROR_REPLY = "...hang on, something's wrong with my terminal. Try again."

_HANGUP_RE = re.compile(r"\[\s*hang\s*-?\s*up\s*\]", re.IGNORECASE)
_RETRACT_RE = re.compile(r"\[\[(.*?)\]\]( ?)", re.DOTALL)

# Common typographic characters LLMs emit that have obvious ASCII forms.
_ASCII_MAP = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"',
        "–": "-", "—": "--", "―": "--", "−": "-", "…": "...",
        " ": " ", "•": "*", "·": "*", "→": "->", "←": "<-",
    }
)
_MD_FENCE = re.compile(r"^\s*```.*$", re.MULTILINE)
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_MD_EMPHASIS = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_MD_CODE = re.compile(r"`([^`\n]+)`")


class Connection(Protocol):
    peer: str
    peer_edit_chars: bytes

    @property
    def closed(self) -> bool: ...

    def recv(self, timeout: Optional[float] = None) -> Optional[bytes]: ...

    def send(self, text: str) -> bool: ...

    def close(self) -> None: ...


class Brain(Protocol):
    def reply(self, user_text: Optional[str] = None) -> str: ...

    def add_system(self, text: str) -> None: ...

    def add_assistant(self, text: str) -> None: ...


@dataclass
class ConversationConfig:
    flush_interval_seconds: float = 1.5
    partial_line_timeout_seconds: float = 6.0
    line_width: int = 72
    poll_interval_seconds: float = 0.1


def to_ascii(text: str) -> str:
    text = text.translate(_ASCII_MAP)
    text = unicodedata.normalize("NFKD", text)
    return text.encode("ascii", errors="ignore").decode("ascii")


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
            textwrap.wrap(stripped, width=width, subsequent_indent=indent, break_long_words=True, break_on_hyphens=False)
        )
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines) + "\n" if lines else ""


def extract_retractions(text: str, enabled: bool) -> tuple[str, list[str]]:
    """Turn ``[[words]]`` into RETRACTION placeholders.

    Returns the text with placeholders and the words to type-then-erase. When
    retractions are disabled the bracketed words are simply dropped. A space
    after the brackets is absorbed when one precedes them, so "you [[idiot]]
    kid" ends up as "you kid".
    """
    found: list[str] = []

    def replace(match: "re.Match[str]") -> str:
        words = " ".join(to_ascii(match.group(1)).split())
        preceded_by_space = match.start() == 0 or text[match.start() - 1] in " \n"
        trailing = "" if preceded_by_space else match.group(2)
        if not enabled or not words:
            return trailing
        found.append(words)
        return RETRACTION + trailing

    return _RETRACT_RE.sub(replace, text), found


def split_hangup(text: str) -> tuple[str, bool]:
    """Remove any [HANGUP] marker; report whether there was one."""
    cleaned, count = _HANGUP_RE.subn("", text)
    return cleaned.strip(), count > 0


class Conversation:
    """One call between a character and a player.

    Runs until the player hangs up, the character hangs up, a limit is
    reached, or the game master ends it. The DM methods (``whisper``, ``say``,
    ``hangup``) may be called from any thread.
    """

    def __init__(
        self,
        connection: Connection,
        brain: Brain,
        character: Character,
        config: ConversationConfig,
        *,
        session_id: str,
        direction: str,
        peer_user: str,
        peer_host: str,
        transcript: Optional[Transcript] = None,
        on_flag: Optional[Callable[["Conversation"], None]] = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        rng: Optional[random.Random] = None,
    ) -> None:
        self.id = session_id
        self.character = character
        self.direction = direction
        self.peer_user = peer_user
        self.peer_host = peer_host
        self.turns = 0
        # (speaker, text) lines of this call, for the memory summary afterwards.
        self.log: list[tuple[str, str]] = []
        self.flag_revealed = False
        self._conn = connection
        self._brain = brain
        self._config = config
        self._transcript = transcript or Transcript(None, session_id)
        self._on_flag = on_flag
        self._clock = clock
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._incoming = IncomingText()
        self._incoming.set_edit_chars(connection.peer_edit_chars)
        self._lock = threading.Lock()
        self.started = clock()
        self._last_input = self.started
        self._last_activity = self.started
        self._stop = threading.Event()
        self._commands: "queue.Queue[tuple[str, str, bool]]" = queue.Queue()
        self._ending = False

    @property
    def peer(self) -> str:
        return f"{self.peer_user}@{self.peer_host}"

    # -- game-master controls (thread-safe) --------------------------------

    def whisper(self, text: str, act: bool = False) -> None:
        """Give the character a private instruction; with ``act`` it responds at once."""
        self._commands.put(("whisper", text, act))

    def say(self, text: str) -> None:
        """Type ``text`` verbatim as the character."""
        self._commands.put(("say", text, False))

    def hangup(self, text: str = "") -> None:
        """End the call, optionally typing a last line first."""
        self._commands.put(("hangup", text, False))

    def stop(self) -> None:
        self._stop.set()

    # -- main loop -------------------------------------------------------

    def run(self) -> None:
        reader = threading.Thread(target=self._read_loop, name=f"talk-read-{self.id}", daemon=True)
        reader.start()
        limits = self.character.limits
        try:
            opener = self.character.opener(self.direction)
            if opener:
                self._brain.add_system(f"[DM] {self._render(opener)}")
                self._generate(None)
            while not self._ending and not self._stop.is_set() and not self._conn.closed:
                if self._handle_command():
                    continue
                prompt = self._take_ready_prompt()
                if prompt:
                    self.turns += 1
                    logger.info("[%s] %s> %s", self.id, self.peer, prompt.replace("\n", " / "))
                    self._transcript.event("player", text=prompt)
                    self.log.append(("PLAYER", prompt))
                    if self.turns >= limits.max_turns:
                        self._wrap_up("turn limit")
                    self._generate(prompt)
                    if self.turns >= limits.max_turns:
                        self._end("turn limit")
                    continue
                now = self._clock()
                if now - self.started >= limits.max_minutes * 60:
                    self._wrap_up("time limit")
                    self._generate(None)
                    self._end("time limit")
                    continue
                if now - self._last_activity >= limits.idle_seconds:
                    self._speak(self.character.idle_goodbye)
                    self._end("idle")
                    continue
                self._sleep(self._config.poll_interval_seconds)
        finally:
            self._stop.set()
            self._conn.close()
            reader.join(timeout=1.0)
            self._transcript.event("end", turns=self.turns, flag_revealed=self.flag_revealed)
            logger.info("[%s] session with %s ended after %d turns", self.id, self.peer, self.turns)

    def _end(self, reason: str) -> None:
        logger.info("[%s] ending call with %s: %s", self.id, self.peer, reason)
        self._transcript.event("hangup", by="character", reason=reason)
        self._ending = True

    def _wrap_up(self, reason: str) -> None:
        self._brain.add_system(
            "[DM] This call has gone on long enough. In this reply, wrap it up in character "
            "in a line or two and end with [HANGUP]."
        )
        self._transcript.event("limit", reason=reason)

    def _render(self, text: str) -> str:
        from ntalkbot.character import render

        return render(
            text,
            self.character.template_values(peer_user=self.peer_user, peer_host=self.peer_host, direction=self.direction),
        )

    def _handle_command(self) -> bool:
        try:
            kind, text, act = self._commands.get_nowait()
        except queue.Empty:
            return False
        if kind == "whisper":
            logger.info("[%s] DM whisper%s: %s", self.id, " (act)" if act else "", text)
            self._transcript.event("dm_whisper", text=text, act=act)
            self.log.append(("GAME MASTER (private note to you)", text))
            self._brain.add_system(f"[DM] {text}")
            if act:
                self._generate(None)
        elif kind == "say":
            logger.info("[%s] DM says as %s: %s", self.id, self.character.name, text)
            self._transcript.event("dm_say", text=text)
            self._brain.add_assistant(text)
            self._speak(text, dm=True)
        elif kind == "hangup":
            if text:
                self._transcript.event("dm_say", text=text)
                self._brain.add_assistant(text)
                self._speak(text, dm=True)
            logger.info("[%s] DM hung up on %s", self.id, self.peer)
            self._transcript.event("hangup", by="dm")
            self._ending = True
        return True

    def _generate(self, user_text: Optional[str]) -> None:
        try:
            answer = self._brain.reply(user_text)
        except Exception as exc:  # noqa: BLE001 - one bad turn must not end the session
            logger.error("[%s] LLM failed for %s: %s", self.id, self.peer, exc)
            self._transcript.event("error", error=str(exc))
            answer = ERROR_REPLY
        text, hang_up = split_hangup(answer)
        if text:
            self._speak(text)
        if hang_up:
            self._end("character hung up")

    def _speak(self, text: str, *, dm: bool = False) -> None:
        # The game master may always use [[...]]; the LLM only when enabled.
        marked, retracted = extract_retractions(text, enabled=dm or self.character.typing.retractions)
        formatted = format_reply(marked, self._config.line_width)
        visible = formatted.replace(RETRACTION, "")
        if not visible.strip() and not retracted:
            return
        shown = visible.strip().replace("\n", " / ")
        erased = f"  [typed then erased: {' | '.join(retracted)}]" if retracted else ""
        logger.info("[%s] %s< %s%s", self.id, self.peer, shown, erased)
        event: dict = {"text": visible.rstrip("\n")}
        if retracted:
            event["retracted"] = retracted
        self._transcript.event("character", **event)
        self.log.append(("YOU" if not dm else "YOU (typed by the game master)", f"{shown}{erased}"))
        # The player saw erased words too, so they count as a leak.
        if not self.flag_revealed and self.character.leaks_flag(visible + " " + " ".join(retracted)):
            self.flag_revealed = True
            logger.warning("[%s] FLAG REVEALED by %s to %s", self.id, self.character.name, self.peer)
            self._transcript.event("flag_revealed")
            if self._on_flag:
                self._on_flag(self)
        style = self.character.typing
        if style.think_seconds and not dm:
            self._sleep(style.think_seconds * self._rng.uniform(0.5, 1.5))
        for key, delay in keystrokes(formatted, style, self._rng, retracted, self._config.line_width):
            if key and not self._conn.send(key):
                break
            if delay:
                self._sleep(delay)
        self._last_activity = self._clock()

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            data = self._conn.recv(timeout=0.25)
            if data is None:
                return
            if data:
                with self._lock:
                    self._incoming.feed(data)
                    self._last_input = self._last_activity = self._clock()
                    current = self._incoming.current_line
                # For the game master's live view: the line being typed (edits applied).
                self._transcript.live("typing", text=current)

    def _take_ready_prompt(self) -> str:
        with self._lock:
            idle = self._clock() - self._last_input
            ready = (self._incoming.has_complete_lines and idle >= self._config.flush_interval_seconds) or (
                self._incoming.has_partial_line and idle >= self._config.partial_line_timeout_seconds
            )
            return self._incoming.take() if ready else ""
