"""
PersistentMemory — cross-session JSONL memory with tag-based recall.
Appends entries to data/memory/memory.jsonl; no extra deps beyond stdlib.
"""
from __future__ import annotations

import json
import time
import uuid
import os
from pathlib import Path
from typing import Any


class PersistentMemory:
    def __init__(self, memory_dir: str | None = None) -> None:
        if memory_dir is None:
            memory_dir = os.environ.get("MEMORY_DIR", "data/memory")
        if not Path(memory_dir).is_absolute():
            memory_dir = str(Path(__file__).parent.parent.parent / memory_dir)
        self._dir = Path(memory_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._file = self._dir / "memory.jsonl"

    def save(self, text: str, tags: list[str] | None = None, metadata: dict | None = None) -> str:
        entry_id = str(uuid.uuid4())[:8]
        entry = {
            "id": entry_id,
            "ts": time.time(),
            "text": text,
            "tags": tags or [],
            "meta": metadata or {},
        }
        with self._file.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        return entry_id

    def recall(
        self,
        query: str = "",
        tags: list[str] | None = None,
        limit: int = 10,
    ) -> list[dict]:
        if not self._file.exists():
            return []
        results = []
        q_lower = query.lower()
        with self._file.open() as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if tags and not any(t in entry.get("tags", []) for t in tags):
                    continue
                if query and q_lower not in entry.get("text", "").lower():
                    continue
                results.append(entry)
        # newest first
        results.sort(key=lambda e: e.get("ts", 0), reverse=True)
        return results[:limit]

    def forget(self, entry_id: str) -> bool:
        if not self._file.exists():
            return False
        lines = self._file.read_text().splitlines()
        kept = []
        removed = False
        for line in lines:
            try:
                e = json.loads(line)
                if e.get("id") == entry_id:
                    removed = True
                    continue
            except json.JSONDecodeError:
                pass
            kept.append(line)
        if removed:
            self._file.write_text("\n".join(kept) + ("\n" if kept else ""))
        return removed

    def all_entries(self) -> list[dict[str, Any]]:
        return self.recall(limit=100_000)
