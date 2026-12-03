"""Per-session transcripts as JSON lines, one file per call."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


class Transcript:
    """Append-only event log for one session. A ``None`` directory disables it."""

    def __init__(self, directory: Optional[Path], session_id: str, **meta: Any) -> None:
        self.path: Optional[Path] = None
        self._lock = threading.Lock()
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path = directory / f"{stamp}-{session_id}.jsonl"
        self.event("start", **meta)

    def event(self, kind: str, **fields: Any) -> None:
        if self.path is None:
            return
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "event": kind, **fields}
        line = json.dumps(record, ensure_ascii=False)
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
