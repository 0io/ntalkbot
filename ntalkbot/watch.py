"""`ntalkbot ctl watch`: the game master's live view of calls.

Prints each call's lines as they happen; on a terminal, also shows what the
player is typing before they press Enter, on a status line at the bottom.
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from typing import Any, Iterable, Optional, TextIO

RED, YELLOW, CYAN, GREEN, DIM, BOLD, RESET = (
    "\033[31m", "\033[33m", "\033[36m", "\033[32m", "\033[2m", "\033[1m", "\033[0m",
)


class WatchView:
    def __init__(self, out: TextIO = sys.stdout, *, color: Optional[bool] = None, show_typing: Optional[bool] = None,
                 show_id: bool = True) -> None:
        tty = out.isatty()
        self.out = out
        self.color = tty if color is None else color
        self.show_typing = tty if show_typing is None else show_typing
        self.show_id = show_id
        self._typing: dict[str, str] = {}  # call id -> "alice: partial line"
        self._status_shown = False

    # -- output helpers ----------------------------------------------------

    def _c(self, code: str, text: str) -> str:
        return f"{code}{text}{RESET}" if self.color else text

    def _clear_status(self) -> None:
        if self._status_shown:
            self.out.write("\r\033[K")
            self._status_shown = False

    def _draw_status(self) -> None:
        if not self.show_typing or not self._typing:
            return
        text = "  |  ".join(f"{v}_" for v in self._typing.values())
        self.out.write(self._c(DIM, f"typing: {text}"[:200]))
        self._status_shown = True

    def _print(self, line: str) -> None:
        self._clear_status()
        self.out.write(line + "\n")
        self._draw_status()
        self.out.flush()

    def _prefix(self, event: dict[str, Any]) -> str:
        stamp = _clock(event.get("ts"))
        call = f"{event.get('id', '?')} " if self.show_id else ""
        return self._c(DIM, f"{stamp} {call}")

    # -- events ------------------------------------------------------------

    def hello(self, response: dict[str, Any]) -> None:
        watching = response.get("watching")
        if watching == "all":
            calls = response.get("calls", [])
            self._print(self._c(BOLD, f"watching all calls ({len(calls)} active); Ctrl-C to stop"))
            for c in calls:
                self._print(f"  {c['id']}  {c['state']:<8} {c['character']} {c['direction']} {c['peer']}")
            return
        c = watching
        self._print(self._c(BOLD, f"watching {c['id']}: {c['character']} {c['direction']} {c['peer']} ({c['state']})"))
        player = c["peer"].split("@")[0]
        for speaker, text in response.get("history", []):
            who = player if speaker == "PLAYER" else (c["character"] if speaker.startswith("YOU") else "DM")
            self._print(self._c(DIM, f"  (earlier) {who}: {text}"))

    def event(self, event: dict[str, Any]) -> None:
        kind = event.get("event")
        call_id = event.get("id", "?")
        character = event.get("character", "?")
        player = str(event.get("peer", "?")).split("@")[0]
        p = self._prefix(event)
        if kind == "typing":
            text = event.get("text", "")
            if text:
                self._typing[call_id] = f"{player}: {text}"
            else:
                self._typing.pop(call_id, None)
            if self.show_typing:
                self._clear_status()
                self._draw_status()
                self.out.flush()
            return
        if kind == "ping":
            return
        if kind == "player":
            self._typing.pop(call_id, None)
            self._print(p + self._c(CYAN, f"{player}> ") + _indent(event.get("text", "")))
        elif kind == "character":
            erased = event.get("retracted")
            tail = self._c(DIM, f"   [typed then erased: {' | '.join(erased)}]") if erased else ""
            self._print(p + self._c(GREEN, f"{character}< ") + _indent(event.get("text", "")) + tail)
        elif kind == "start":
            extra = f" -- DM instruction: {event['instruction']}" if event.get("instruction") else ""
            self._print(p + self._c(BOLD, f"call started: {character} {event.get('direction', '')} {event.get('peer')}{extra}"))
        elif kind == "ringing":
            self._print(p + self._c(DIM, f"{character} ringing {event.get('peer')} ({event.get('count')})"))
        elif kind == "dm_whisper":
            now = " (act now)" if event.get("act") else ""
            self._print(p + self._c(YELLOW, f"DM whisper{now}: {event.get('text')}"))
        elif kind == "dm_say":
            self._print(p + self._c(YELLOW, f"DM typed as {character}: {event.get('text')}"))
        elif kind == "flag_revealed":
            self._print(p + self._c(RED + BOLD, f"*** FLAG REVEALED by {character} to {event.get('peer')} ***"))
        elif kind == "limit":
            self._print(p + self._c(DIM, f"limit reached: {event.get('reason', '')}, wrapping up"))
        elif kind == "hangup":
            why = f" ({event['reason']})" if event.get("reason") else ""
            self._print(p + self._c(DIM, f"hung up by {event.get('by', '?')}{why}"))
        elif kind == "memory_updated":
            notes = " / ".join(event.get("player_notes", []))
            self._print(p + self._c(DIM, f"{character} now remembers {event.get('player')}: {notes}"))
        elif kind == "error":
            self._print(p + self._c(RED, f"error: {event.get('error')}"))
        elif kind == "failed":
            self._typing.pop(call_id, None)
            self._print(p + self._c(RED, f"call failed: {event.get('error')}"))
        elif kind == "end":
            self._typing.pop(call_id, None)
            self._print(p + self._c(BOLD, f"call ended after {event.get('turns', '?')} player turns"))
        elif kind == "closed":
            self._typing.pop(call_id, None)
        else:
            self._print(p + json.dumps(event))

    def finish(self) -> None:
        self._clear_status()
        self.out.flush()


def run(events: Iterable[dict[str, Any]], view: WatchView) -> int:
    first = True
    try:
        for message in events:
            if first:
                first = False
                if not message.get("ok"):
                    view.finish()
                    print(f"ntalkbot ctl: {message.get('error')}", file=sys.stderr)
                    return 1
                view.hello(message)
                continue
            view.event(message)
    except KeyboardInterrupt:
        pass
    finally:
        view.finish()
    return 0


def _indent(text: str) -> str:
    return text.replace("\n", "\n" + " " * 12)


def _clock(ts: Optional[str]) -> str:
    if not ts:
        return datetime.now().strftime("%H:%M:%S")
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return ts
