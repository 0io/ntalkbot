"""End-to-end over loopback: real UDP daemon, real TCP talk sessions, fake LLM."""

import socket
import threading
import time
import unittest

from ntalkbot.bot import Bot
from ntalkbot.client import TalkError, call
from ntalkbot.config import Config
from ntalkbot.connection import TalkConnection
from ntalkbot.daemon import TalkDaemon
from ntalkbot.protocol import CtlMessage, RequestType

FAST = dict(
    typing_speed_chars_per_sec=10000.0,
    flush_interval_seconds=0.05,
    partial_line_timeout_seconds=0.5,
    idle_timeout_seconds=30.0,
    call_timeout_seconds=5.0,
)


def free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def read_until(conn: TalkConnection, needle: str, timeout=5.0) -> str:
    buf = ""
    deadline = time.monotonic() + timeout
    while needle not in buf and time.monotonic() < deadline:
        data = conn.recv(timeout=0.1)
        if data is None:
            break
        buf += data.decode()
    return buf


def echo_factory(prompts):
    def factory(peer):
        def reply(text):
            prompts.append((peer, text))
            return f"you said: {text}"

        return reply

    return factory


class ServeModeTests(unittest.TestCase):
    """A human runs `talk ntalkbot@host`; the bot's daemon answers."""

    def setUp(self):
        self.port = free_udp_port()
        self.prompts = []
        config = Config(talk_port=self.port, max_sessions=1, **FAST)
        bot = Bot(
            config=config,
            system_prompt="sys",
            greeting_prompt="greet",
            reply_factory=echo_factory(self.prompts),
        )
        self.server = bot.make_daemon()
        self.server.bind("127.0.0.1", self.port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.stop()
        self.thread.join(2)

    def human_calls_bot(self, name="alice"):
        return call("ntalkbot", "127.0.0.1", my_name=name, port=self.port, timeout_s=5)

    def test_human_calls_bot(self):
        conn = self.human_calls_bot()
        try:
            self.assertIn("you said: greet", read_until(conn, "greet"))
            conn.send("hello bot\n")
            self.assertIn("you said: hello bot", read_until(conn, "hello bot"))
            self.assertEqual(self.prompts[0], ("alice@127.0.0.1", "greet"))
        finally:
            conn.close()

    def test_busy_when_max_sessions_reached(self):
        first = self.human_calls_bot()
        try:
            read_until(first, "greet")
            with self.assertRaisesRegex(TalkError, "confused"):
                self.human_calls_bot("carol")
        finally:
            first.close()

    def test_calls_for_other_users_are_not_here(self):
        with self.assertRaisesRegex(TalkError, "not logged on"):
            call("bob", "127.0.0.1", my_name="alice", port=self.port, timeout_s=5)


class CallModeTests(unittest.TestCase):
    """`ntalkbot call alice@host` against a talkd on loopback."""

    def setUp(self):
        self.port = free_udp_port()
        self.human_conn = None
        self.human_ready = threading.Event()

        def human_answers(incoming):
            # Stand-in for alice's terminal: answer the announcement at once.
            def answer():
                sock = socket.create_connection(incoming.addr, timeout=5)
                conn = TalkConnection(sock, incoming.label)
                conn.handshake()
                self.human_conn = conn
                self.human_ready.set()

            threading.Thread(target=answer, daemon=True).start()
            return True

        self.daemon = TalkDaemon(bot_names=["alice"], accept_call=human_answers, allow_from=["127.0.0.0/8"])
        self.daemon.bind("127.0.0.1", self.port)
        self.thread = threading.Thread(target=self.daemon.serve_forever, daemon=True)
        self.thread.start()
        self.prompts = []
        self.bot = Bot(
            config=Config(talk_port=self.port, **FAST),
            system_prompt="sys",
            reply_factory=echo_factory(self.prompts),
        )

    def tearDown(self):
        self.daemon.stop()
        self.thread.join(2)

    def run_bot_call(self):
        t = threading.Thread(target=self.bot.call, args=("alice", "127.0.0.1"), daemon=True)
        t.start()
        return t

    def test_bot_rings_and_human_answers(self):
        t = self.run_bot_call()
        self.assertTrue(self.human_ready.wait(5))
        self.human_conn.send("ping\n")
        self.assertIn("you said: ping", read_until(self.human_conn, "ping"))
        self.human_conn.close()
        t.join(5)
        self.assertFalse(t.is_alive(), "bot should exit when the peer hangs up")

    def test_bot_connects_to_existing_invitation(self):
        # alice ran `talk ntalkbot@...` first and is waiting on her socket.
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        ctl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ctl.bind(("127.0.0.1", 0))
        invite = CtlMessage(
            RequestType.LEAVE_INVITE, "alice", "ntalkbot", addr=listener.getsockname(), ctl_addr=ctl.getsockname()
        )
        ctl.sendto(invite.pack(), ("127.0.0.1", self.port))
        ctl.settimeout(2)
        ctl.recv(64)

        t = self.run_bot_call()
        listener.settimeout(5)
        sock, _ = listener.accept()
        conn = TalkConnection(sock, "bot")
        conn.handshake()
        conn.send("hi\n")
        self.assertIn("you said: hi", read_until(conn, "you said: hi\n"))
        self.assertFalse(self.human_ready.is_set(), "should not have announced")
        conn.close()
        t.join(5)
        listener.close()
        ctl.close()
