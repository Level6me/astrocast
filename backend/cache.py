from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any


class TTLCache:
    """线程安全的 O(1) 内存 LRU + TTL 缓存，带命中率统计。"""

    def __init__(self, max_items: int = 1024, default_ttl: int = 1200) -> None:
        self._max_items = max_items
        self._default_ttl = default_ttl
        self._store: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            expires_at, value = entry
            if expires_at < now:
                self._store.pop(key, None)
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return value

    def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        expires_at = time.monotonic() + (ttl if ttl is not None else self._default_ttl)
        with self._lock:
            self._store[key] = (expires_at, value)
            self._store.move_to_end(key)
            while len(self._store) > self._max_items:
                self._store.popitem(last=False)

    def clear(self) -> int:
        with self._lock:
            count = len(self._store)
            self._store.clear()
            self.hits = 0
            self.misses = 0
            return count

    def stats(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            expired = [k for k, (exp, _) in self._store.items() if exp < now]
            for k in expired:
                self._store.pop(k, None)
            total = self.hits + self.misses
            hit_rate = round((self.hits / total) * 100, 1) if total > 0 else 0.0
            return {
                "size": len(self._store),
                "max_items": self._max_items,
                "hits": self.hits,
                "misses": self.misses,
                "hit_rate": hit_rate,
            }


def quantize_coord(lat: float, lon: float, step: float = 0.1) -> tuple[float, float]:
    """将经纬度归一化到固定网格，大幅提升邻近请求缓存命中率。"""
    q_lat = round(round(lat / step) * step, 2)
    q_lon = round(round(lon / step) * step, 2)
    q_lat = max(-90.0, min(90.0, q_lat))
    q_lon = ((q_lon + 180.0) % 360.0) - 180.0
    return q_lat, round(q_lon, 2)
