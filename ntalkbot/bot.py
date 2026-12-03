"""Glue: build LLM-backed conversations and run them in call or serve mode."""

from __future__ import annotations

import logging
import socket
import threading
from dataclasses import dataclass
from typing import Callable, Optional

from ntalkbot.client import call
from ntalkbot.config import Config
from ntalkbot.connection import TalkConnection
from ntalkbot.conversation import Conversation, ConversationConfig
from ntalkbot.daemon import IncomingCall, TalkDaemon
from ntalkbot.llm import OpenAIChatClient
from ntalkbot.prompts import session_system_prompt

logger = logging.getLogger(__name__)

ReplyFactory = Callable[[str], Callable[[str], str]]


@dataclass
class Bot:
    config: Config
    system_prompt: str
    greeting_prompt: Optional[str] = None
    reply_factory: Optional[ReplyFactory] = None

    def _new_reply(self, peer: str) -> Callable[[str], str]:
        if self.reply_factory is not None:
            return self.reply_factory(peer)
        client = OpenAIChatClient(
            system_prompt=session_system_prompt(self.system_prompt, peer),
            model=self.config.model,
            api_key=self.config.openai_api_key,
            base_url=self.config.base_url,
            max_history_messages=self.config.max_history_messages,
        )
        return client.send_message

    def conversation_config(self) -> ConversationConfig:
        c = self.config
        return ConversationConfig(
            flush_interval_seconds=c.flush_interval_seconds,
            partial_line_timeout_seconds=c.partial_line_timeout_seconds,
            typing_speed_chars_per_sec=c.typing_speed_chars_per_sec,
            line_width=c.line_width,
            idle_timeout_seconds=c.idle_timeout_seconds,
        )

    def converse(self, connection: TalkConnection) -> None:
        logger.info("connected to %s", connection.peer)
        try:
            reply = self._new_reply(connection.peer)
        except Exception:
            connection.close()
            raise
        Conversation(
            connection, reply, self.conversation_config(), greeting_prompt=self.greeting_prompt
        ).run()

    # -- call mode --------------------------------------------------------

    def call(self, user: str, host: str, tty: str = "") -> None:
        def on_ring(count: int) -> None:
            logger.info("ringing %s@%s (%d)", user, host, count)

        connection = call(
            user,
            host,
            my_name=self.config.bot_name,
            peer_tty=tty,
            port=self.config.talk_port,
            local_daemon=self.config.local_daemon_host,
            timeout_s=self.config.call_timeout_seconds,
            on_ring=on_ring,
        )
        self.converse(connection)

    # -- serve mode -------------------------------------------------------

    def make_daemon(self) -> "BotServer":
        return BotServer(self)


class BotServer:
    """A TalkDaemon whose bot-addressed calls are answered by a Bot."""

    def __init__(self, bot: Bot) -> None:
        self.bot = bot
        self._slots = threading.BoundedSemaphore(bot.config.max_sessions)
        self._active: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self.daemon = TalkDaemon(
            bot_names=[bot.config.bot_name],
            accept_call=self._accept_call,
            allow_from=bot.config.allow_from,
        )

    def _accept_call(self, incoming: IncomingCall) -> bool:
        key = (incoming.caller, incoming.caller_ip)
        with self._lock:
            if key in self._active:
                return True  # already talking; this is a re-ring
            if not self._slots.acquire(blocking=False):
                logger.warning("busy: refusing %s (max_sessions reached)", incoming.label)
                return False
            self._active.add(key)
        threading.Thread(target=self._session, args=(incoming, key), name=f"session-{incoming.label}", daemon=True).start()
        return True

    def _session(self, incoming: IncomingCall, key: tuple[str, str]) -> None:
        try:
            logger.info("answering %s", incoming.label)
            sock = socket.create_connection(incoming.addr, timeout=10)
            connection = TalkConnection(sock, incoming.label)
            connection.handshake()
            self.bot.converse(connection)
        except Exception as exc:  # noqa: BLE001 - keep serving other callers
            logger.error("session with %s failed: %s", incoming.label, exc)
        finally:
            with self._lock:
                self._active.discard(key)
            self._slots.release()

    def bind(self, host: str, port: int):
        return self.daemon.bind(host, port)

    def serve_forever(self) -> None:
        self.daemon.serve_forever()

    def stop(self) -> None:
        self.daemon.stop()
