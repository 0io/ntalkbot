"""The TCP half of a talk session: edit-character handshake and text stream."""

from __future__ import annotations

import logging
import socket
import threading
import time
from typing import Optional

logger = logging.getLogger(__name__)

# The edit characters we announce to the peer.  We never send them ourselves,
# but the handshake requires three bytes: erase, kill (line), word-erase.
OUR_EDIT_CHARS = b"\x7f\x15\x17"
HANDSHAKE_TIMEOUT_S = 10.0


class IncomingText:
    """Rebuilds what the peer has typed, applying their edit characters.

    talk sends every keystroke as-is, so the peer's erase/kill/word-erase
    characters arrive in-band and must be applied to the text locally, exactly
    as a talk client would when drawing the peer's half of the screen.
    """

    def __init__(self, erase: bytes = b"\x7f", kill: bytes = b"\x15", werase: bytes = b"\x17") -> None:
        # Both DEL and BS are treated as erase: terminals disagree on which
        # one the backspace key sends, and neither is printable anyway.
        self._erase = {erase[0], 0x7F, 0x08}
        self._kill = kill[0]
        self._werase = werase[0]
        self._lines: list[str] = []
        self._current: list[str] = []
        self._last_was_cr = False

    def set_edit_chars(self, chars: bytes) -> None:
        if len(chars) != 3:
            raise ValueError("talk edit characters must be exactly 3 bytes")
        self._erase = {chars[0], 0x7F, 0x08}
        self._kill = chars[1]
        self._werase = chars[2]

    def feed(self, data: bytes) -> None:
        for byte in data:
            if byte in (0x0A, 0x0D):
                # Treat CR, LF and CRLF as a single line break.
                if byte == 0x0A and self._last_was_cr:
                    self._last_was_cr = False
                    continue
                self._last_was_cr = byte == 0x0D
                self._lines.append("".join(self._current))
                self._current = []
                continue
            self._last_was_cr = False
            if byte in self._erase:
                if self._current:
                    self._current.pop()
            elif byte == self._kill:
                self._current = []
            elif byte == self._werase:
                while self._current and self._current[-1] == " ":
                    self._current.pop()
                while self._current and self._current[-1] != " ":
                    self._current.pop()
            elif byte == 0x09 or 0x20 <= byte < 0x7F:
                self._current.append(chr(byte))
            elif byte >= 0x80:
                # Non-ASCII bytes: keep a placeholder rather than mis-decode
                # partial multi-byte sequences.
                self._current.append("?")
            # Other control characters (bell, ^L redraw, ...) are ignored.

    @property
    def has_complete_lines(self) -> bool:
        return any(line.strip() for line in self._lines)

    @property
    def has_partial_line(self) -> bool:
        return bool("".join(self._current).strip())

    @property
    def current_line(self) -> str:
        """The unfinished line as the player currently sees it (edits applied)."""
        return "".join(self._current)

    def take(self) -> str:
        """Return everything typed so far (including a partial line) and clear it."""
        parts = list(self._lines)
        if self.has_partial_line:
            parts.append("".join(self._current))
        self._lines = []
        self._current = []
        return "\n".join(line.rstrip() for line in parts if line.strip())


class TalkConnection:
    """An established talk TCP stream to one peer."""

    def __init__(self, sock: socket.socket, peer: str) -> None:
        self.peer = peer
        self._sock = sock
        try:
            # Typed characters go out one per packet, like a real talk client.
            self._sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass  # not a TCP socket (tests use socketpairs)
        self._send_lock = threading.Lock()
        self._closed = threading.Event()
        self.peer_edit_chars = b"\x7f\x15\x17"

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def handshake(self, timeout: float = HANDSHAKE_TIMEOUT_S) -> None:
        """Exchange the three edit characters every talk session starts with.

        On failure the connection is closed before the error propagates.
        """
        try:
            self._sock.settimeout(timeout)
            self._sock.sendall(OUR_EDIT_CHARS)
            received = b""
            while len(received) < 3:
                chunk = self._sock.recv(3 - len(received))
                if not chunk:
                    raise ConnectionError("peer closed the connection during the talk handshake")
                received += chunk
        except OSError:
            self.close()
            raise
        self.peer_edit_chars = received
        self._sock.settimeout(None)

    def recv(self, timeout: Optional[float] = None) -> Optional[bytes]:
        """Return received bytes, ``b""`` on timeout, or ``None`` once closed."""
        if self.closed:
            return None
        self._sock.settimeout(timeout)
        try:
            data = self._sock.recv(4096)
        except socket.timeout:
            return b""
        except OSError:
            self._closed.set()
            return None
        if not data:
            self._closed.set()
            return None
        return data

    def send(self, text: str) -> bool:
        """Send text (ASCII). Returns False if the connection is gone."""
        if self.closed:
            return False
        try:
            with self._send_lock:
                self._sock.sendall(text.encode("ascii", errors="replace"))
            return True
        except OSError:
            self._closed.set()
            return False

    def type_text(self, text: str, chars_per_sec: float) -> bool:
        """Send text one character at a time to simulate typing."""
        delay = 1.0 / chars_per_sec
        for char in text:
            if not self.send(char):
                return False
            time.sleep(delay)
        return True

    def close(self) -> None:
        self._closed.set()
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()
