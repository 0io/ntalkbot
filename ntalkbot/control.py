"""Game-master control channel: a Unix socket served by ``ntalkbot serve``.

Protocol: one JSON object per line in each direction. Requests carry ``cmd``;
responses carry ``ok`` plus either a result or ``error``.

    {"cmd": "characters"}
    {"cmd": "list"}
    {"cmd": "call", "character": "greybeard", "peer": "alice@ctfbox",
     "tty": "", "instruction": "challenge their identity"}
    {"cmd": "whisper", "id": "a1b2c3", "text": "...", "now": true}
    {"cmd": "say", "id": "a1b2c3", "text": "..."}
    {"cmd": "hangup", "id": "a1b2c3", "text": "optional last words"}
    {"cmd": "memory", "action": "show", "character": "greybeard", "player": "alice"}
    {"cmd": "memory", "action": "forget", "character": "greybeard", "player": "alice"}
        (or "shared": true for the shared notes, "all": true for everything)
    {"cmd": "memory", "action": "add", "character": "greybeard", "player": null,
     "text": "Santa warned you about intruders from the Easter Bunny's crew"}
    {"cmd": "watch", "id": "a1b2c3"}   (id optional: omit to watch every call)
        The connection stays open: a first response line (with "history" for a
        single call), then one JSON event per line until the call closes (or
        forever when watching all). "ping" events are sent when idle.
"""

from __future__ import annotations

import grp
import json
import logging
import os
import queue
import socket
import threading
from pathlib import Path
from typing import Any, Iterator, Optional

from ntalkbot.bot import Bot
from ntalkbot.client import parse_peer

logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 64 * 1024


class ControlError(RuntimeError):
    pass


class ControlServer:
    def __init__(self, bot: Bot, path: str | Path, *, group: Optional[str] = None) -> None:
        self.bot = bot
        self.path = Path(path)
        self.group = group
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()

    def start(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() or self.path.is_symlink():
            self.path.unlink()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)  # socket is created 0600
        try:
            sock.bind(str(self.path))
        finally:
            os.umask(old_umask)
        if self.group:
            os.chown(self.path, -1, grp.getgrnam(self.group).gr_gid)
            os.chmod(self.path, 0o660)
        sock.listen(8)
        self._sock = sock
        threading.Thread(target=self._accept_loop, name="control", daemon=True).start()
        logger.info("DM control socket at %s", self.path)

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            self._sock.close()
        try:
            self.path.unlink()
        except OSError:
            pass

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve_client, args=(client,), daemon=True).start()

    def _serve_client(self, client: socket.socket) -> None:
        with client:
            client.settimeout(10)
            try:
                data = b""
                while not data.endswith(b"\n") and len(data) < MAX_REQUEST_BYTES:
                    chunk = client.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                request = json.loads(data.decode("utf-8") or "{}")
                if request.get("cmd") == "watch":
                    self._watch(client, request)
                    return
                result = self.handle(request)
                response = {"ok": True, **result}
            except (ControlError, KeyError, ValueError, RuntimeError) as exc:
                # str(KeyError) adds quotes around the message; use the message itself.
                message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
                response = {"ok": False, "error": str(message)}
            except Exception as exc:  # noqa: BLE001
                logger.exception("control request failed")
                response = {"ok": False, "error": f"internal error: {exc}"}
            try:
                client.sendall((json.dumps(response) + "\n").encode("utf-8"))
            except OSError:
                pass

    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        cmd = request.get("cmd")
        bot = self.bot
        if cmd == "characters":
            return {
                "characters": [
                    {"name": c.name, "display_name": c.display_name, "flag_configured": bool(c.flag)}
                    for c in bot.characters.values()
                ]
            }
        if cmd == "list":
            return {"calls": [r.summary() for r in bot.calls()]}
        if cmd == "call":
            peer = _text(request, "peer")
            user, host = parse_peer(peer)
            record = bot.start_call(
                request.get("character") or None,
                user,
                host,
                tty=request.get("tty") or "",
                instruction=request.get("instruction") or None,
            )
            logger.info("[%s] DM placed call: %s -> %s (%s)", record.id, record.character, peer, record.instruction)
            return {"call": record.summary()}
        if cmd == "memory":
            return self._memory(request)
        if cmd in ("whisper", "say", "hangup"):
            record = bot.get_call(_text(request, "id"))
            conversation = record.conversation
            if record.state != "live" or conversation is None:
                raise ControlError(f"call {record.id} is {record.state}, not live")
            if cmd == "whisper":
                conversation.whisper(_text(request, "text"), act=bool(request.get("now")))
            elif cmd == "say":
                conversation.say(_text(request, "text"))
            else:
                conversation.hangup(request.get("text") or "")
            return {"call": record.summary()}
        raise ControlError(f"unknown command {cmd!r}")

    def _watch(self, client: socket.socket, request: dict[str, Any]) -> None:
        """Stream live call events to the client until it disconnects."""
        record = self.bot.get_call(request["id"]) if request.get("id") else None
        events = self.bot.subscribe(record.id if record else None)
        try:
            hello: dict[str, Any] = {
                "ok": True,
                "watching": record.summary() if record else "all",
                "calls": [r.summary() for r in self.bot.calls() if r.state in ("ringing", "live")],
            }
            if record is not None and record.conversation is not None:
                hello["history"] = list(record.conversation.log)
            _send(client, hello)
            if record is not None and record.state in ("ended", "failed"):
                _send(client, {"event": "closed", "id": record.id, "state": record.state})
                return
            while not self._stop.is_set():
                try:
                    event = events.get(timeout=15)
                except queue.Empty:
                    event = {"event": "ping"}
                _send(client, event)
                if record is not None and event.get("event") in ("closed", "failed"):
                    return
        except OSError:
            return  # watcher went away
        finally:
            self.bot.unsubscribe(events)

    def _memory(self, request: dict[str, Any]) -> dict[str, Any]:
        store = self.bot.memory
        if store is None:
            raise ControlError("memory is not enabled (no memory_dir and no systemd StateDirectory)")
        character = self.bot.character(request.get("character") or None)
        player = request.get("player") or None
        action = request.get("action")
        if action == "show":
            data = store.show(character.name, player)
            return {"memory": data, "scope": self.bot.memory_scope(character)}
        if action == "forget":
            if player is None and not request.get("shared") and not request.get("all"):
                raise ControlError("say what to forget: a player, shared, or all")
            message = store.forget(character.name, player, shared=bool(request.get("shared")))
            logger.info("DM memory: %s", message)
            return {"message": message}
        if action == "add":
            message = store.add(character, _text(request, "text"), player)
            logger.info("DM memory: %s", message)
            return {"message": message}
        raise ControlError(f"unknown memory action {action!r}")


def _send(client: socket.socket, payload: dict[str, Any]) -> None:
    client.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))


def _text(request: dict[str, Any], key: str) -> str:
    value = request.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ControlError(f"{key} is required")
    return value.strip()


def request(path: str | Path, payload: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    """Send one control request and return the decoded response."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(str(path))
    except FileNotFoundError as exc:
        raise ControlError(f"no control socket at {path}: is `ntalkbot serve` running with control_socket set?") from exc
    except PermissionError as exc:
        raise ControlError(f"permission denied on {path}: run with sudo or join control_group") from exc
    with sock:
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        data = b""
        while not data.endswith(b"\n"):
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    if not data:
        raise ControlError("empty response from daemon")
    return json.loads(data.decode("utf-8"))


def stream(path: str | Path, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Send one request and yield every JSON line the daemon sends back (for watch)."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(10)
    try:
        sock.connect(str(path))
    except FileNotFoundError as exc:
        raise ControlError(f"no control socket at {path}: is `ntalkbot serve` running with control_socket set?") from exc
    except PermissionError as exc:
        raise ControlError(f"permission denied on {path}: run with sudo or join control_group") from exc
    with sock:
        sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        sock.settimeout(60)  # the daemon pings every 15s while idle
        buffer = b""
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                return
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if line.strip():
                    yield json.loads(line.decode("utf-8"))
