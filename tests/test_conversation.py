import queue
import threading
import time
import unittest

from ntalkbot.conversation import ERROR_REPLY, Conversation, ConversationConfig, format_reply, to_ascii


class FakeConnection:
    def __init__(self):
        self.peer = "alice@host"
        self.peer_edit_chars = b"\x7f\x15\x17"
        self.inbox: "queue.Queue[bytes | None]" = queue.Queue()
        self.sent: list[str] = []
        self._closed = threading.Event()

    @property
    def closed(self):
        return self._closed.is_set()

    def recv(self, timeout=None):
        if self.closed:
            return None
        try:
            item = self.inbox.get(timeout=timeout)
        except queue.Empty:
            return b""
        if item is None:
            self._closed.set()
        return item

    def send(self, text):
        if self.closed:
            return False
        self.sent.append(text)
        return True

    def type_text(self, text, chars_per_sec):
        return self.send(text)

    def close(self):
        self._closed.set()

    @property
    def output(self):
        return "".join(self.sent)


FAST = ConversationConfig(
    flush_interval_seconds=0.05,
    partial_line_timeout_seconds=0.3,
    typing_speed_chars_per_sec=10000,
    idle_timeout_seconds=30,
    poll_interval_seconds=0.01,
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
        self.assertIn("", lines)  # single blank line kept between paragraphs
        self.assertNotIn(["", ""], [lines[i : i + 2] for i in range(len(lines) - 1)])
        self.assertTrue(out.endswith("\n"))
        self.assertTrue(lines[-1].startswith("  "))

    def test_markdown_stripped(self):
        text = "## Title\n**bold** and __also__ and `code`\n```python\nx = 1\n```\n2 * 3 * 4"
        self.assertEqual(format_reply(text, 72), "Title\nbold and also and code\n\nx = 1\n\n2 * 3 * 4\n")

    def test_empty(self):
        self.assertEqual(format_reply("  \n ", 72), "")


class ConversationTests(unittest.TestCase):
    def start(self, reply, **kw):
        conn = FakeConnection()
        conv = Conversation(conn, reply, kw.pop("config", FAST), **kw)
        thread = threading.Thread(target=conv.run, daemon=True)
        thread.start()
        return conn, conv, thread

    def test_batches_lines_until_idle_and_replies(self):
        prompts = []
        conn, conv, thread = self.start(lambda p: prompts.append(p) or f"got {len(prompts)}")
        conn.inbox.put(b"hello\n")
        conn.inbox.put(b"how are you\n")
        self.assertTrue(wait_for(lambda: "got 1" in conn.output))
        self.assertEqual(prompts, ["hello\nhow are you"])
        conn.inbox.put(None)  # peer hangs up
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_partial_line_flushes_after_longer_timeout(self):
        prompts = []
        conn, conv, thread = self.start(lambda p: prompts.append(p) or "ok")
        conn.inbox.put(b"no newline here")
        time.sleep(0.15)
        self.assertEqual(prompts, [])  # past flush_interval but not partial timeout
        self.assertTrue(wait_for(lambda: prompts == ["no newline here"]))
        conv.stop()
        thread.join(2)

    def test_greeting_and_llm_error_does_not_end_session(self):
        calls = []

        def reply(p):
            calls.append(p)
            if len(calls) == 2:
                raise RuntimeError("boom")
            return f"r{len(calls)}"

        conn, conv, thread = self.start(reply, greeting_prompt="say hi")
        self.assertTrue(wait_for(lambda: "r1" in conn.output))
        self.assertEqual(calls[0], "say hi")
        conn.inbox.put(b"one\n")
        self.assertTrue(wait_for(lambda: ERROR_REPLY in conn.output))
        conn.inbox.put(b"two\n")
        self.assertTrue(wait_for(lambda: "r3" in conn.output))
        self.assertTrue(thread.is_alive())
        conv.stop()
        thread.join(2)
        self.assertTrue(conn.closed)

    def test_idle_timeout_hangs_up(self):
        config = ConversationConfig(
            flush_interval_seconds=0.05,
            typing_speed_chars_per_sec=10000,
            idle_timeout_seconds=0.2,
            poll_interval_seconds=0.01,
        )
        conn, conv, thread = self.start(lambda p: "x", config=config)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertIn("hanging up", conn.output)
        self.assertTrue(conn.closed)
