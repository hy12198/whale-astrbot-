"""读水位：每个会话最后处理到的 seq，JSON 原子持久化。

为什么单独一个类：12-12 踩过「水位被推到永远追不上的值 → listener 假活」，
水位必须是可观测、可重置的一等公民，而不是某个线程里的一个整数。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path


class Watermark:
    """线程安全的读水位存储。"""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, int] = {}
        self._dirty = False
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            for k, v in raw.items():
                try:
                    self._data[str(k)] = int(v)
                except (TypeError, ValueError):
                    continue

    def get(self, chat_id: str) -> int:
        with self._lock:
            return self._data.get(chat_id, 0)

    def set(self, chat_id: str, seq: int) -> None:
        with self._lock:
            if int(seq) > self._data.get(chat_id, 0):
                self._data[chat_id] = int(seq)
                self._dirty = True

    def reset(self, chat_id: str) -> None:
        """清零某个会话的水位（假活恢复用）。"""
        with self._lock:
            self._data[chat_id] = 0
            self._dirty = True

    def save(self, force: bool = False) -> None:
        with self._lock:
            if not self._dirty and not force:
                return
            payload = dict(self._data)
            self._dirty = False
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=0),
            encoding="utf-8",
        )
        os.replace(tmp, self._path)

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return dict(self._data)
