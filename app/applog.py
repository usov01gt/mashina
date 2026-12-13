"""Логи приложения: JSONL в /data/logs, без IP, ретенция 24 ч (§11)."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path


class AppLogger:
    def __init__(self, log_dir: str, retention_hours: int = 24, prefix: str = "app") -> None:
        self.log_dir = Path(log_dir)
        self.retention_hours = retention_hours
        self.prefix = prefix
        self.log_dir.mkdir(parents=True, exist_ok=True)

    def _path(self) -> Path:
        day = datetime.now(timezone.utc).strftime("%Y%m%d")
        return self.log_dir / f"{self.prefix}-{day}.jsonl"

    def write(self, **fields) -> None:
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **fields}
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with open(self._path(), "a", encoding="utf-8") as handle:
            handle.write(line)

    def cleanup(self, now: float | None = None) -> int:
        """Удаляет файлы старше retention. Возвращает число удалённых."""
        current = now if now is not None else time.time()
        threshold = current - self.retention_hours * 3600
        removed = 0
        for pattern in ("app-*.jsonl", "mcp-*.jsonl"):
            for path in self.log_dir.glob(pattern):
                try:
                    if path.stat().st_mtime < threshold:
                        path.unlink()
                        removed += 1
                except FileNotFoundError:
                    continue
        return removed

    def read_lines(self) -> list[dict]:
        path = self._path()
        if not path.exists():
            return []
        result = []
        with open(path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    result.append(json.loads(line))
        return result


def ensure_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)
