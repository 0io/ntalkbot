"""Per-session transcripts as JSON lines, one file per call.

A transcript can also have a ``listener`` (the game master's live ``watch``
view), which receives every event, plus ``live`` events that are too chatty
for the file, such as what the player is typing before they press Enter.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

Listener = Callable[[dict[str, Any]], None]


class Transcript:
    """Append-only event log for one session. A ``None`` directory disables the file."""

    def __init__(
        self, directory: Optional[Path], session_id: str, *, listener: Optional[Listener] = None, **meta: Any
    ) -> None:
        self.path: Optional[Path] = None
        self._lock = threading.Lock()
        self._listener = listener
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path = directory / f"{stamp}-{session_id}.jsonl"
        self.event("start", **meta)

    def event(self, kind: str, **fields: Any) -> None:
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": kind, **fields}
        if self.path is not None:
            line = json.dumps(record, ensure_ascii=False)
            with self._lock, self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        self._notify(record)

    def live(self, kind: str, **fields: Any) -> None:
        """An event for live watchers only (not written to the file)."""
        if self._listener is not None:
            self._notify({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": kind, **fields})

    def _notify(self, record: dict[str, Any]) -> None:
        if self._listener is None:
            return
        try:
            self._listener(record)
        except Exception:  # noqa: BLE001 - a watcher must never break a call
            logger.exception("transcript listener failed")
