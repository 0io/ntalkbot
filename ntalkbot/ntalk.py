"""Utilities for interacting with an ntalk process via a pseudo-terminal."""

from __future__ import annotations

import atexit
import os
import queue
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Iterable, Optional, TextIO


@dataclass
class ReceivedText:
    """Represents a piece of text received from an ntalk session."""

    text: str
    timestamp: float


class AttachedSession:
    """Session wrapper around already-open read/write streams."""

    def __init__(self, reader: TextIO, writer: TextIO, *, install_signal_handlers: bool = True) -> None:
        self._reader = reader
        self._writer = writer
        self._queue: queue.Queue[ReceivedText] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._installed_handlers = False
        self._previous_handlers: dict[int, signal.Handlers] = {}
        if install_signal_handlers:
            self._install_signal_handlers()

    def start(self) -> None:
        self._thread.start()
        atexit.register(self.stop)

    def _read_loop(self) -> None:
        while not self._stop_event.is_set():
            line = self._reader.readline()
            if line == "":
                break
            self._queue.put(ReceivedText(text=line.rstrip("\n"), timestamp=time.time()))

    def send_text(self, text: str) -> None:
        if not text.endswith("\n"):
            text = f"{text}\n"
        self._writer.write(text)
        self._writer.flush()

    def send_raw(self, text: str) -> None:
        self._writer.write(text)
        self._writer.flush()

    def receive_text(self, timeout: Optional[float] = None) -> Optional[ReceivedText]:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def iter_text(self) -> Iterable[ReceivedText]:
        while True:
            item = self.receive_text(timeout=0.1)
            if item is None:
                if self._stop_event.is_set():
                    break
                continue
            yield item

    def stop(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._restore_signal_handlers()

    def _install_signal_handlers(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            self._previous_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, self._handle_signal)
        self._installed_handlers = True

    def _restore_signal_handlers(self) -> None:
        if not self._installed_handlers:
            return
        for sig, handler in self._previous_handlers.items():
            signal.signal(sig, handler)
        self._installed_handlers = False

    def _handle_signal(self, signum: int, _frame: Optional[object]) -> None:
        self.stop()
        previous = self._previous_handlers.get(signum)
        if callable(previous):
            previous(signum, None)

    def __enter__(self) -> "AttachedSession":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()


class NTalkSession:
    """Manage a subprocess-backed ntalk session.

    Args:
        command: The command used to launch ntalk. Defaults to ["ntalk"].
        stub: When True, uses a simulated session instead of a real process.
    """

    def __init__(
        self,
        command: Optional[list[str]] = None,
        *,
        stub: bool = False,
        install_signal_handlers: bool = True,
    ) -> None:
        self._command = command or ["ntalk"]
        self._stub_mode = stub
        self._master_fd: Optional[int] = None
        self._process: Optional[subprocess.Popen[str]] = None
        self._queue: queue.Queue[ReceivedText] = queue.Queue()
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._installed_handlers = False
        self._previous_handlers: dict[int, signal.Handlers] = {}
        if install_signal_handlers:
            self._install_signal_handlers()

    def start(self) -> None:
        if self._stub_mode:
            self._thread = threading.Thread(target=self._stub_loop, daemon=True)
            self._thread.start()
            atexit.register(self.stop)
            return

        master_fd, slave_fd = os.openpty()
        self._master_fd = master_fd
        self._process = subprocess.Popen(
            self._command,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
            text=False,
        )
        os.close(slave_fd)
        self._thread.start()
        atexit.register(self.stop)

    def _read_loop(self) -> None:
        if self._master_fd is None:
            return
        buffer = ""
        while not self._stop_event.is_set():
            try:
                data = os.read(self._master_fd, 1024)
            except OSError:
                break
            if not data:
                break
            chunk = data.decode("utf-8", errors="replace")
            buffer += chunk
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                self._queue.put(ReceivedText(text=line, timestamp=time.time()))
        if buffer:
            self._queue.put(ReceivedText(text=buffer, timestamp=time.time()))

    def _stub_loop(self) -> None:
        while not self._stop_event.is_set():
            time.sleep(0.05)

    def send_text(self, text: str) -> None:
        if self._stub_mode:
            self._queue.put(ReceivedText(text=f"stub: {text}", timestamp=time.time()))
            return
        if self._master_fd is None:
            raise RuntimeError("Session not started")
        if not text.endswith("\n"):
            text = f"{text}\n"
        os.write(self._master_fd, text.encode("utf-8"))

    def send_raw(self, text: str) -> None:
        if self._stub_mode:
            self._queue.put(ReceivedText(text=f"stub: {text}", timestamp=time.time()))
            return
        if self._master_fd is None:
            raise RuntimeError("Session not started")
        os.write(self._master_fd, text.encode("utf-8"))

    def receive_text(self, timeout: Optional[float] = None) -> Optional[ReceivedText]:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def iter_text(self) -> Iterable[ReceivedText]:
        while True:
            item = self.receive_text(timeout=0.1)
            if item is None:
                if self._stop_event.is_set():
                    break
                continue
            yield item

    def stop(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        if self._process and self._process.poll() is None:
            self._process.terminate()
            try:
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._process.kill()
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._restore_signal_handlers()

    def _install_signal_handlers(self) -> None:
        for sig in (signal.SIGINT, signal.SIGTERM):
            self._previous_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, self._handle_signal)
        self._installed_handlers = True

    def _restore_signal_handlers(self) -> None:
        if not self._installed_handlers:
            return
        for sig, handler in self._previous_handlers.items():
            signal.signal(sig, handler)
        self._installed_handlers = False

    def _handle_signal(self, signum: int, _frame: Optional[object]) -> None:
        self.stop()
        previous = self._previous_handlers.get(signum)
        if callable(previous):
            previous(signum, None)

    def __enter__(self) -> "NTalkSession":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
