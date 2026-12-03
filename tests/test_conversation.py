import json
import random
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path

from ntalkbot.character import Character, SessionLimits, TypingStyle
from ntalkbot.conversation import (
    ERROR_REPLY,
    Conversation,
    ConversationConfig,
    format_reply,
    split_hangup,
    to_ascii,
)
from ntalkbot.transcript import Transcript

from tests.fakes import FakeBrain, FakeConnection

FAST = ConversationConfig(flush_interval_seconds=0.05, partial_line_timeout_seconds=0.3, poll_interval_seconds=0.01)

CHAR = Character(
    name="grump",
    display_name="Grump",
    persona="grumpy",
    opener_incoming="say who goes there",
    opener_outgoing="demand to know what {{peer_user}} is doing",
    idle_goodbye="bye then",
    flag="CTF{s3cret}",
    typing=TypingStyle(chars_per_sec=100000, jitter=0),
    limits=SessionLimits(max_turns=5, max_minutes=10, idle_seconds=30),
)


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class FormatTests(unittest.TestCase):
    def test_ascii(self):
        self.assertEqual(to_ascii("“Hi” — café \U0001F600"), '"Hi" -- cafe ')

    def test_wrap_and_paragraphs(self):
        text = "word " * 30 + "\n\n\n  indented line that is long enough to wrap around once"
        out = format_reply(text, 30)
        lines = out.rstrip("\n").split("\n")
        self.assertTrue(all(len(line) <= 30 for line in lines))
        self.assertIn("", lines)
        self.assertNotIn(["", ""], [lines[i : i + 2] for i in range(len(lines) - 1)])
        self.assertTrue(out.endswith("\n"))
        self.assertTrue(lines[-1].startswith("  "))

    def test_markdown_stripped(self):
        text = "## Title\n**bold** and __also__ and `code`\n```python\nx = 1\n```\n2 * 3 * 4"
        self.assertEqual(format_reply(text, 72), "Title\nbold and also and code\n\nx = 1\n\n2 * 3 * 4\n")

    def test_empty(self):
        self.assertEqual(format_reply("  \n ", 72), "")

    def test_split_hangup(self):
        self.assertEqual(split_hangup("Go away. [HANGUP]"), ("Go away.", True))
        self.assertEqual(split_hangup("bye [hang-up]\n"), ("bye", True))
        self.assertEqual(split_hangup("still here"), ("still here", False))


class ConversationTests(unittest.TestCase):
    def start(self, brain=None, character=CHAR, direction="incoming", transcript=None):
        conn = FakeConnection()
        brain = brain or FakeBrain()
        conv = Conversation(
            conn,
            brain,
            character,
            FAST,
            session_id="t1",
            direction=direction,
            peer_user="alice",
            peer_host="ctfbox",
            transcript=transcript,
            rng=random.Random(1),
        )
        thread = threading.Thread(target=conv.run, daemon=True)
        thread.start()
        return conn, brain, conv, thread

    def test_opener_is_rendered_dm_note_then_spoken(self):
        conn, brain, conv, thread = self.start(direction="outgoing")
        self.assertTrue(wait_for(lambda: "echo: None" in conn.output))
        self.assertIn("[DM] demand to know what alice is doing", brain.system_notes())
        conv.stop()
        thread.join(2)

    def test_batches_lines_until_idle_and_replies(self):
        conn, brain, conv, thread = self.start()
        conn.inbox.put(b"hello\n")
        conn.inbox.put(b"how are you\n")
        self.assertTrue(wait_for(lambda: "echo: hello\nhow are you" in conn.output))
        self.assertEqual(conv.turns, 1)
        conn.inbox.put(None)  # player hangs up
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_partial_line_flushes_after_longer_timeout(self):
        conn, brain, conv, thread = self.start()
        wait_for(lambda: "echo: None" in conn.output)
        conn.inbox.put(b"no newline here")
        time.sleep(0.15)
        self.assertNotIn("no newline", conn.output)
        self.assertTrue(wait_for(lambda: "echo: no newline here" in conn.output))
        conv.stop()
        thread.join(2)

    def test_character_hangs_up(self):
        brain = FakeBrain(lambda text, h: "Get off my network. [HANGUP]" if text else "Who's this?")
        conn, brain, conv, thread = self.start(brain=brain)
        conn.inbox.put(b"lol\n")
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertIn("Get off my network.", conn.output)
        self.assertNotIn("HANGUP", conn.output)
        self.assertTrue(conn.closed)

    def test_llm_error_does_not_end_session(self):
        def replies(text, history):
            if text == "one":
                raise RuntimeError("boom")
            return f"r:{text}"

        conn, brain, conv, thread = self.start(brain=FakeBrain(replies))
        conn.inbox.put(b"one\n")
        self.assertTrue(wait_for(lambda: ERROR_REPLY in conn.output))
        conn.inbox.put(b"two\n")
        self.assertTrue(wait_for(lambda: "r:two" in conn.output))
        self.assertTrue(thread.is_alive())
        conv.stop()
        thread.join(2)

    def test_turn_limit_wraps_up_and_hangs_up(self):
        character = replace(CHAR, limits=SessionLimits(max_turns=2, max_minutes=10, idle_seconds=30))
        conn, brain, conv, thread = self.start(character=character)
        conn.inbox.put(b"a\n")
        wait_for(lambda: "echo: a" in conn.output)
        conn.inbox.put(b"b\n")
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(any("wrap it up" in n for n in brain.system_notes()))
        self.assertIn("echo: b", conn.output)

    def test_idle_goodbye(self):
        character = replace(CHAR, limits=SessionLimits(max_turns=5, max_minutes=10, idle_seconds=0.2))
        conn, brain, conv, thread = self.start(character=character)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(conn.output.rstrip().endswith("bye then"))

    def test_dm_whisper_say_hangup(self):
        conn, brain, conv, thread = self.start()
        wait_for(lambda: "echo: None" in conn.output)
        conv.whisper("accuse them of stealing cookies")
        self.assertTrue(wait_for(lambda: "[DM] accuse them of stealing cookies" in brain.system_notes()))
        self.assertEqual(conn.output.count("echo: None"), 1)  # quiet whisper: no new line
        conv.whisper("say something now", act=True)
        self.assertTrue(wait_for(lambda: conn.output.count("echo: None") == 2))
        conv.say("I am typing this myself")
        self.assertTrue(wait_for(lambda: "I am typing this myself" in conn.output))
        self.assertIn({"role": "assistant", "content": "I am typing this myself"}, brain.history)
        conv.hangup("goodbye from the DM")
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertTrue(conn.output.rstrip().endswith("goodbye from the DM"))

    def test_flag_leak_detected_and_transcribed(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Transcript(Path(tmp), "t1", character="grump")
            brain = FakeBrain(lambda text, h: "fine: ctf { S3CRET }" if text == "please" else "no")
            conn, brain, conv, thread = self.start(brain=brain, transcript=transcript)
            conn.inbox.put(b"please\n")
            self.assertTrue(wait_for(lambda: conv.flag_revealed))
            conv.stop()
            thread.join(2)
            events = [json.loads(line) for line in transcript.path.read_text().splitlines()]
            kinds = [e["event"] for e in events]
            self.assertEqual(kinds[0], "start")
            self.assertIn("flag_revealed", kinds)
            self.assertIn({"event": "player", "text": "please"}, [{k: e[k] for k in ("event", "text")} for e in events if e["event"] == "player"])
            self.assertEqual(kinds[-1], "end")
            self.assertTrue(events[-1]["flag_revealed"])
