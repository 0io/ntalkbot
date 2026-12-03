"""Shared test doubles."""

import queue
import threading
from typing import Optional

from ntalkbot.typist import apply_keys


class FakeConnection:
    def __init__(self, peer="alice@host"):
        self.peer = peer
        self.peer_edit_chars = b"\x7f\x15\x17"
        self.inbox: "queue.Queue[bytes | None]" = queue.Queue()
        self.keys: list[str] = []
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
        self.keys.append(text)
        return True

    def close(self):
        self._closed.set()

    @property
    def output(self):
        """The screen as the peer sees it (erases applied)."""
        return apply_keys("".join(self.keys))


class FakeBrain:
    """Scripted LLM: ``replies`` is a function(user_text, history) -> str."""

    def __init__(self, replies=None):
        self.history: list[dict] = []
        self.replies = replies or (lambda text, history: f"echo: {text}")
        self.lock = threading.Lock()

    def add_system(self, text):
        with self.lock:
            self.history.append({"role": "system", "content": text})

    def add_assistant(self, text):
        with self.lock:
            self.history.append({"role": "assistant", "content": text})

    def reply(self, user_text: Optional[str] = None):
        with self.lock:
            if user_text is not None:
                self.history.append({"role": "user", "content": user_text})
            answer = self.replies(user_text, list(self.history))
            self.history.append({"role": "assistant", "content": answer})
            return answer

    def system_notes(self):
        with self.lock:
            return [m["content"] for m in self.history if m["role"] == "system"]
