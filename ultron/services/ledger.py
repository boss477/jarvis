"""Append-only inspectable session ledger."""
from __future__ import annotations
import json
import threading
import time
from pathlib import Path


class SessionLedger:
    def __init__(self, path: str | Path = "ledger.jsonl"):
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, event: str, **data):
        row = {"ts": time.time(), "event": event, **data}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

