"""Bounded JSONL journal. Credentials and HTTP headers are never stored."""
import json
import threading
from pathlib import Path


class EventJournal:
    def __init__(self, path: Path, max_bytes: int = 5_000_000):
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.lock = threading.Lock()

    def __call__(self, event):
        line = json.dumps(event, ensure_ascii=False, allow_nan=False) + "\n"
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size >= self.max_bytes:
                self.path.replace(self.path.with_suffix(".previous.jsonl"))
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
