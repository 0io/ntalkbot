"""End-to-end over loopback: real UDP daemon, real TCP talk sessions, fake LLM."""

import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from ntalkbot.bot import Bot
from ntalkbot.character import Character, SessionLimits, TypingStyle
from ntalkbot.client import TalkError, call
from ntalkbot.config import Config
from ntalkbot.connection import TalkConnection
from ntalkbot.control import ControlServer, request, stream
from ntalkbot.daemon import TalkDaemon
from ntalkbot.protocol import CtlMessage, RequestType

from tests.fakes import FakeBrain

FAST = dict(
    flush_interval_seconds=0.05,
    partial_line_timeout_seconds=0.5,
    call_timeout_seconds=5.0,
)


def character(name, **kw):
    return Character(
        name=name,
        display_name=name.title(),
        persona=f"You are {name}.",
        opener_incoming=kw.pop("opener_incoming", "greet"),
        opener_outgoing=kw.pop("opener_outgoing", "accuse"),
        typing=TypingStyle(chars_per_sec=100000, jitter=0),
        limits=SessionLimits(idle_seconds=30),
        **kw,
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


class Recorder:
    """brain_factory that tags replies with the character and records prompts."""

    def __init__(self):
        self.prompts = []
        self.brains = []

    def __call__(self, char, system_prompt):
        self.prompts.append((char.name, system_prompt))
        brain = FakeBrain(lambda text, h, n=char.name: f"{n} says: {text}")
        self.brains.append(brain)
        return brain


class ServeModeTests(unittest.TestCase):
    """Players run `talk <character>@host`; the bot's daemon answers."""

    def setUp(self):
        self.port = free_udp_port()
        self.recorder = Recorder()
        config = Config(talk_port=self.port, max_sessions=2, player_cooldown_seconds=0.5, **FAST)
        chars = {c.name: c for c in (character("greybeard"), character("santa"))}
        self.bot = Bot(config, chars, brain_factory=self.recorder)
        self.server = self.bot.make_server()
        self.server.bind("127.0.0.1", self.port)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.stop()
        self.thread.join(2)

    def player_calls(self, character_name, player="alice"):
        return call(character_name, "127.0.0.1", my_name=player, port=self.port, timeout_s=5)

    def test_each_character_answers_its_own_name(self):
        a = self.player_calls("greybeard")
        b = self.player_calls("santa", player="bob")
        try:
            self.assertIn("greybeard says: None", read_until(a, "None"))
            self.assertIn("santa says: None", read_until(b, "None"))
            a.send("hello\n")
            self.assertIn("greybeard says: hello", read_until(a, "hello"))
            names = sorted(n for n, _ in self.recorder.prompts)
            self.assertEqual(names, ["greybeard", "santa"])
            self.assertTrue(all("just called you on talk" in p for _, p in self.recorder.prompts))
        finally:
            a.close()
            b.close()

    def test_busy_and_unknown_names(self):
        a = self.player_calls("greybeard")
        b = self.player_calls("santa", player="bob")
        try:
            read_until(a, "None")
            read_until(b, "None")
            with self.assertRaisesRegex(TalkError, "confused"):
                self.player_calls("greybeard", player="carol")
        finally:
            a.close()
            b.close()
        with self.assertRaisesRegex(TalkError, "not logged on"):
            self.player_calls("nobody")

    def test_player_cooldown(self):
        a = self.player_calls("greybeard")
        read_until(a, "None")
        a.close()
        time.sleep(0.2)  # session notices the hangup
        with self.assertRaisesRegex(TalkError, "confused"):
            self.player_calls("greybeard")
        time.sleep(0.6)
        b = self.player_calls("greybeard")
        self.assertIn("None", read_until(b, "None"))
        b.close()


class CallAndControlTests(unittest.TestCase):
    """The DM has a character call a player, then steers the live call."""

    def setUp(self):
        self.port = free_udp_port()
        self.player_conn = None
        self.player_ready = threading.Event()

        def player_answers(incoming):
            # Stand-in for the CTF box's talkd + the player answering at once.
            def answer():
                sock = socket.create_connection(incoming.addr, timeout=5)
                conn = TalkConnection(sock, incoming.label)
                conn.handshake()
                self.player_conn = conn
                self.player_ready.set()

            threading.Thread(target=answer, daemon=True).start()
            return True

        self.ctfbox = TalkDaemon(bot_names=["alice"], accept_call=player_answers, allow_from=["127.0.0.0/8"])
        self.ctfbox.bind("127.0.0.1", self.port)
        threading.Thread(target=self.ctfbox.serve_forever, daemon=True).start()

        self.tmp = tempfile.TemporaryDirectory()
        self.recorder = Recorder()
        self.bot = Bot(
            Config(talk_port=self.port, **FAST),
            {"greybeard": character("greybeard")},
            brain_factory=self.recorder,
            transcripts_dir=Path(self.tmp.name) / "transcripts",
        )
        self.socket_path = Path(self.tmp.name) / "control.sock"
        self.control = ControlServer(self.bot, self.socket_path)
        self.control.start()

    def tearDown(self):
        if self.player_conn is not None:
            self.player_conn.close()
        self.control.stop()
        self.ctfbox.stop()
        self.tmp.cleanup()

    def ctl(self, **payload):
        response = request(self.socket_path, payload)
        self.assertTrue(response["ok"], response)
        return response

    def test_dm_call_with_instruction_whisper_and_hangup(self):
        placed = self.ctl(cmd="call", peer="alice@127.0.0.1", instruction="challenge their identity")
        call_id = placed["call"]["id"]
        self.assertTrue(self.player_ready.wait(5))
        conn = self.player_conn
        self.assertIn("greybeard says: None", read_until(conn, "None"))

        _, prompt = self.recorder.prompts[0]
        self.assertIn("You called alice@127.0.0.1 on talk", prompt)
        self.assertIn("[DM] Instruction for this call: challenge their identity", prompt)

        listed = self.ctl(cmd="list")["calls"]
        self.assertEqual([(c["id"], c["state"], c["direction"]) for c in listed], [(call_id, "live", "outgoing")])

        self.ctl(cmd="whisper", id=call_id[:4], text="ask about the cookies", now=True)
        read_until(conn, "None")  # second unprompted line
        self.assertIn("[DM] ask about the cookies", self.recorder.brains[0].system_notes())

        self.ctl(cmd="hangup", id=call_id, text="enough.")
        self.assertIn("enough.", read_until(conn, "enough."))
        deadline = time.monotonic() + 3
        while conn.recv(timeout=0.1) is not None and time.monotonic() < deadline:
            pass
        self.assertTrue(conn.closed, "bot should have closed the connection")
        deadline = time.monotonic() + 3
        while self.ctl(cmd="list")["calls"][0]["state"] != "ended" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.ctl(cmd="list")["calls"][0]["state"], "ended")
        transcripts = list((Path(self.tmp.name) / "transcripts").glob("*.jsonl"))
        self.assertEqual(len(transcripts), 1)
        self.assertIn('"dm_whisper"', transcripts[0].read_text())

    def test_dm_watches_a_call_live(self):
        everything = stream(self.socket_path, {"cmd": "watch"})
        hello = next(everything)
        self.assertEqual((hello["ok"], hello["watching"], hello["calls"]), (True, "all", []))
        seen = []
        collector = threading.Thread(target=lambda: seen.extend(everything), daemon=True)
        collector.start()

        call_id = self.ctl(cmd="call", peer="alice@127.0.0.1")["call"]["id"]
        self.assertTrue(self.player_ready.wait(5))
        conn = self.player_conn
        read_until(conn, "None")

        # The player types slowly, fixes a typo, then sends the line.
        for chunk in ("hel", "p", "\x7f", "lo there"):
            conn.send(chunk)
            time.sleep(0.05)
        conn.send("\n")
        read_until(conn, "hello there")

        # Attaching to one call mid-way gets the history first.
        one = stream(self.socket_path, {"cmd": "watch", "id": call_id[:3]})
        hello = next(one)
        self.assertEqual(hello["watching"]["id"], call_id)
        self.assertIn(["PLAYER", "hello there"], hello["history"])

        self.ctl(cmd="hangup", id=call_id)
        rest = list(one)  # ends by itself once the call closes
        self.assertEqual(rest[-1]["event"], "closed")

        deadline = time.monotonic() + 3
        while not any(e["event"] == "closed" for e in seen) and time.monotonic() < deadline:
            time.sleep(0.05)
        kinds = [e["event"] for e in seen]
        for kind in ("start", "character", "typing", "player", "hangup", "end", "closed"):
            self.assertIn(kind, kinds)
        typed = [e["text"] for e in seen if e["event"] == "typing"]
        self.assertIn("help", typed)
        self.assertIn("hel", typed)  # the typo was seen being erased
        self.assertTrue(all(e["id"] == call_id for e in seen))

    def test_watch_unknown_call(self):
        reply = next(stream(self.socket_path, {"cmd": "watch", "id": "zzz"}))
        self.assertFalse(reply["ok"])

    def test_ctl_errors(self):
        bad = request(self.socket_path, {"cmd": "whisper", "id": "zzz", "text": "x"})
        self.assertFalse(bad["ok"])
        self.assertIn("no unique call", bad["error"])
        bad = request(self.socket_path, {"cmd": "call", "peer": "alice@127.0.0.1", "character": "santa"})
        self.assertFalse(bad["ok"])
        self.assertIn("no character named", bad["error"])
        self.assertFalse(request(self.socket_path, {"cmd": "nope"})["ok"])

    def test_bot_connects_to_existing_invitation(self):
        # alice ran `talk greybeard@...` first and is waiting on her socket.
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        ctl = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ctl.bind(("127.0.0.1", 0))
        invite = CtlMessage(
            RequestType.LEAVE_INVITE, "alice", "greybeard", addr=listener.getsockname(), ctl_addr=ctl.getsockname()
        )
        ctl.sendto(invite.pack(), ("127.0.0.1", self.port))
        ctl.settimeout(2)
        ctl.recv(64)

        t = threading.Thread(target=self.bot.call, args=("greybeard", "alice", "127.0.0.1"), daemon=True)
        t.start()
        listener.settimeout(5)
        sock, _ = listener.accept()
        conn = TalkConnection(sock, "bot")
        conn.handshake()
        conn.send("hi\n")
        self.assertIn("greybeard says: hi", read_until(conn, "says: hi\n"))
        self.assertFalse(self.player_ready.is_set(), "should not have announced")
        conn.close()
        t.join(5)
        listener.close()
        ctl.close()
