"""Session manager: characters, live calls, and the talk daemon that feeds them."""

from __future__ import annotations

import logging
import queue
import secrets
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from ntalkbot.character import Character
from ntalkbot.client import TalkError, call
from ntalkbot.config import Config
from ntalkbot.connection import TalkConnection
from ntalkbot.conversation import Brain, Conversation, ConversationConfig
from ntalkbot.daemon import IncomingCall, TalkDaemon
from ntalkbot.llm import OpenAIChatClient
from ntalkbot.memory import MemoryStore, Summarizer
from ntalkbot.transcript import Transcript

logger = logging.getLogger(__name__)

BrainFactory = Callable[[Character, str], Brain]
SummarizerFactory = Callable[[Character], Summarizer]


@dataclass
class CallRecord:
    """A call the DM can see: ringing, live, or finished."""

    id: str
    character: str
    peer: str
    direction: str
    instruction: Optional[str] = None
    state: str = "ringing"  # ringing | live | ended | failed
    error: Optional[str] = None
    started: float = field(default_factory=time.time)
    conversation: Optional[Conversation] = None

    def summary(self) -> dict[str, Any]:
        conv = self.conversation
        return {
            "id": self.id,
            "character": self.character,
            "peer": self.peer,
            "direction": self.direction,
            "state": self.state,
            "error": self.error,
            "instruction": self.instruction,
            "age_seconds": round(time.time() - self.started),
            "turns": conv.turns if conv else 0,
            "flag_revealed": conv.flag_revealed if conv else False,
        }


class Bot:
    def __init__(
        self,
        config: Config,
        characters: dict[str, Character],
        *,
        brain_factory: Optional[BrainFactory] = None,
        transcripts_dir: Optional[Path] = None,
        memory: Optional[MemoryStore] = None,
        summarizer_factory: Optional[SummarizerFactory] = None,
    ) -> None:
        if not characters:
            raise ValueError("at least one character is required")
        self.config = config
        self.characters = characters
        self._brain_factory = brain_factory
        self._transcripts_dir = transcripts_dir
        self.memory = memory
        self._summarizer_factory = summarizer_factory
        self._calls: dict[str, CallRecord] = {}
        self._watchers: list[tuple[Optional[str], "queue.Queue[dict[str, Any]]"]] = []
        self._watchers_lock = threading.Lock()
        self._lock = threading.Lock()

    # -- helpers -----------------------------------------------------------

    def character(self, name: Optional[str]) -> Character:
        if name is None:
            if len(self.characters) == 1:
                return next(iter(self.characters.values()))
            raise KeyError(f"several characters are loaded; choose one of {', '.join(self.characters)}")
        try:
            return self.characters[name]
        except KeyError:
            raise KeyError(f"no character named {name!r} (have: {', '.join(self.characters)})") from None

    def _new_brain(self, character: Character, system_prompt: str) -> Brain:
        if self._brain_factory is not None:
            return self._brain_factory(character, system_prompt)
        return OpenAIChatClient(
            system_prompt=system_prompt,
            model=character.model or self.config.model,
            temperature=character.temperature,
            api_key=self.config.openai_api_key,
            base_url=self.config.base_url,
            max_history_messages=self.config.max_history_messages,
        )

    def memory_scope(self, character: Character) -> str:
        return character.memory.scope or self.config.memory_scope

    def _memory_enabled(self, character: Character) -> bool:
        return self.memory is not None and character.memory.enabled

    def _new_summarizer(self, character: Character) -> Summarizer:
        if self._summarizer_factory is not None:
            return self._summarizer_factory(character)
        client = OpenAIChatClient(
            system_prompt="memory",
            model=character.model or self.config.model,
            api_key=self.config.openai_api_key,
            base_url=self.config.base_url,
        )
        return lambda system, user: client.complete_once(system, user, json_mode=True)

    def _remember(self, character: Character, conversation: Conversation, transcript: Transcript) -> None:
        """Rewrite the character's long-term notes after a call (never raises)."""
        if not self._memory_enabled(character) or conversation.turns == 0:
            return
        assert self.memory is not None
        try:
            result = self.memory.update_after_call(
                character,
                conversation.peer_user,
                conversation.peer_host,
                self.memory_scope(character),
                conversation.log,
                self._new_summarizer(character),
                max_player_notes=character.memory.max_player_notes,
                max_shared_notes=character.memory.max_shared_notes,
            )
        except Exception as exc:  # noqa: BLE001 - memory is best effort
            logger.error("[%s] could not update %s's memory: %s", conversation.id, character.name, exc)
            transcript.event("error", error=f"memory update failed: {exc}")
            return
        logger.info(
            "[%s] %s now remembers %s: %s",
            conversation.id,
            character.name,
            result["player"],
            " / ".join(result["player_notes"]),
        )
        transcript.event("memory_updated", **result)

    def conversation_config(self) -> ConversationConfig:
        c = self.config
        return ConversationConfig(
            flush_interval_seconds=c.flush_interval_seconds,
            partial_line_timeout_seconds=c.partial_line_timeout_seconds,
            line_width=c.line_width,
        )

    # -- live watching (game master) ------------------------------------------

    def subscribe(self, call_id: Optional[str] = None) -> "queue.Queue[dict[str, Any]]":
        """Live events for one call (by full id) or for all calls (None)."""
        q: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=2000)
        with self._watchers_lock:
            self._watchers.append((call_id, q))
        return q

    def unsubscribe(self, q: "queue.Queue[dict[str, Any]]") -> None:
        with self._watchers_lock:
            self._watchers = [(c, w) for c, w in self._watchers if w is not q]

    def publish(self, record: "CallRecord", event: dict[str, Any]) -> None:
        with self._watchers_lock:
            watchers = list(self._watchers)
        if not watchers:
            return
        event = {"id": record.id, "character": record.character, "peer": record.peer, **event}
        for call_id, q in watchers:
            if call_id is None or call_id == record.id:
                try:
                    q.put_nowait(event)
                except queue.Full:  # a stuck watcher loses events; the call carries on
                    pass

    def _register(self, record: CallRecord) -> None:
        with self._lock:
            self._calls[record.id] = record
            # Keep the list short: forget finished calls older than an hour.
            cutoff = time.time() - 3600
            for key in [k for k, r in self._calls.items() if r.state in ("ended", "failed") and r.started < cutoff]:
                del self._calls[key]

    def calls(self) -> list[CallRecord]:
        with self._lock:
            return sorted(self._calls.values(), key=lambda r: r.started)

    def get_call(self, call_id: str) -> CallRecord:
        with self._lock:
            matches = [r for k, r in self._calls.items() if k == call_id or k.startswith(call_id)]
        if len(matches) != 1:
            raise KeyError(f"no unique call matching {call_id!r}")
        return matches[0]

    def live_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._calls.values() if r.state in ("ringing", "live"))

    # -- running a session ---------------------------------------------------

    def converse(
        self,
        record: CallRecord,
        connection: TalkConnection,
        character: Character,
        peer_user: str,
        peer_host: str,
    ) -> None:
        memory_text = ""
        if self._memory_enabled(character):
            assert self.memory is not None
            try:
                memory_text = self.memory.prompt_section(character, peer_user, self.memory_scope(character))
            except Exception as exc:  # noqa: BLE001 - a broken memory file must not block calls
                logger.error("[%s] could not read %s's memory: %s", record.id, character.name, exc)
        system_prompt = character.system_prompt(
            peer_user=peer_user,
            peer_host=peer_host,
            direction=record.direction,
            instruction=record.instruction,
            memory=memory_text,
        )
        try:
            brain = self._new_brain(character, system_prompt)
        except Exception:
            connection.close()
            raise
        transcript = Transcript(
            self._transcripts_dir,
            record.id,
            listener=lambda event: self.publish(record, event),
            character=character.name,
            peer=f"{peer_user}@{peer_host}",
            direction=record.direction,
            instruction=record.instruction,
        )
        conversation = Conversation(
            connection,
            brain,
            character,
            self.conversation_config(),
            session_id=record.id,
            direction=record.direction,
            peer_user=peer_user,
            peer_host=peer_host,
            transcript=transcript,
        )
        record.conversation = conversation
        record.state = "live"
        logger.info("[%s] %s connected to %s (%s)", record.id, character.name, record.peer, record.direction)
        try:
            conversation.run()
            self._remember(character, conversation, transcript)
        finally:
            record.state = "ended"
            self.publish(record, {"event": "closed"})

    # -- outbound calls ------------------------------------------------------

    def call(
        self,
        character_name: Optional[str],
        user: str,
        host: str,
        *,
        tty: str = "",
        instruction: Optional[str] = None,
        record: Optional[CallRecord] = None,
    ) -> CallRecord:
        """Ring ``user@host`` as a character and hold the conversation (blocking)."""
        character = self.character(character_name)
        record = record or CallRecord(
            id=secrets.token_hex(3), character=character.name, peer=f"{user}@{host}", direction="outgoing",
            instruction=instruction,
        )
        self._register(record)

        def on_ring(count: int) -> None:
            logger.info("[%s] %s ringing %s@%s (%d)", record.id, character.name, user, host, count)
            self.publish(record, {"event": "ringing", "count": count})

        try:
            connection = call(
                user,
                host,
                my_name=character.name,
                peer_tty=tty,
                port=self.config.talk_port,
                local_daemon=self.config.local_daemon_host,
                timeout_s=self.config.call_timeout_seconds,
                on_ring=on_ring,
            )
        except (TalkError, OSError) as exc:
            record.state = "failed"
            record.error = str(exc)
            logger.warning("[%s] call to %s failed: %s", record.id, record.peer, exc)
            self.publish(record, {"event": "failed", "error": str(exc)})
            raise
        self.converse(record, connection, character, user, host)
        return record

    def start_call(
        self, character_name: Optional[str], user: str, host: str, *, tty: str = "", instruction: Optional[str] = None
    ) -> CallRecord:
        """Like ``call`` but in a background thread; returns the record immediately."""
        character = self.character(character_name)
        if self.live_count() >= self.config.max_sessions:
            raise RuntimeError("max_sessions reached; try again later")
        record = CallRecord(
            id=secrets.token_hex(3), character=character.name, peer=f"{user}@{host}", direction="outgoing",
            instruction=instruction,
        )
        self._register(record)

        def run() -> None:
            try:
                self.call(character.name, user, host, tty=tty, instruction=instruction, record=record)
            except Exception as exc:  # noqa: BLE001 - already recorded/logged
                if record.state != "failed":
                    record.state = "failed"
                    record.error = str(exc)
                    logger.error("[%s] call failed: %s", record.id, exc)

        threading.Thread(target=run, name=f"call-{record.id}", daemon=True).start()
        return record

    # -- serve mode ----------------------------------------------------------

    def make_server(self) -> "BotServer":
        return BotServer(self)


class BotServer:
    """A TalkDaemon whose calls to any loaded character are answered by that character."""

    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        self._active_players: set[tuple[str, str]] = set()
        self._last_call_end: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()
        self.daemon = TalkDaemon(
            bot_names=list(bot.characters),
            accept_call=self._accept_call,
            allow_from=bot.config.allow_from,
        )

    def _accept_call(self, incoming: IncomingCall) -> bool:
        key = (incoming.caller, incoming.caller_ip)
        cooldown = self.bot.config.player_cooldown_seconds
        with self._lock:
            if key in self._active_players:
                return True  # already talking; this is a re-ring
            since = time.monotonic() - self._last_call_end.get(key, float("-inf"))
            if since < cooldown:
                logger.info("refusing %s: cooldown (%.0fs left)", incoming.label, cooldown - since)
                return False
            if self.bot.live_count() >= self.bot.config.max_sessions:
                logger.warning("busy: refusing %s (max_sessions reached)", incoming.label)
                return False
            self._active_players.add(key)
        character = self.bot.characters[incoming.callee]
        record = CallRecord(
            id=secrets.token_hex(3), character=character.name, peer=incoming.label, direction="incoming"
        )
        self.bot._register(record)
        threading.Thread(
            target=self._session, args=(incoming, key, character, record), name=f"session-{record.id}", daemon=True
        ).start()
        return True

    def _session(self, incoming: IncomingCall, key: tuple[str, str], character: Character, record: CallRecord) -> None:
        try:
            logger.info("[%s] %s answering %s", record.id, character.name, incoming.label)
            sock = socket.create_connection(incoming.addr, timeout=10)
            connection = TalkConnection(sock, incoming.label)
            connection.handshake()
            self.bot.converse(record, connection, character, incoming.caller, _host_name(incoming.caller_ip))
        except Exception as exc:  # noqa: BLE001 - keep serving other callers
            record.state = "failed"
            record.error = str(exc)
            logger.error("[%s] session with %s failed: %s", record.id, incoming.label, exc)
            self.bot.publish(record, {"event": "failed", "error": str(exc)})
        finally:
            with self._lock:
                self._active_players.discard(key)
                self._last_call_end[key] = time.monotonic()

    def bind(self, host: str, port: int):
        return self.daemon.bind(host, port)

    def serve_forever(self) -> None:
        self.daemon.serve_forever()

    def stop(self) -> None:
        self.daemon.stop()


def _host_name(ip: str) -> str:
    """Short host name for the persona's benefit, falling back to the IP."""
    try:
        name = socket.gethostbyaddr(ip)[0]
    except OSError:
        return ip
    return name.split(".")[0] if not name.replace(".", "").isdigit() else name
