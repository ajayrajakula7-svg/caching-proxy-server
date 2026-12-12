"""Thread-safe in-memory LRU cache backend with TTL expiration."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any

from caching_proxy.cache.base import CacheBackend, CachedResponse


class InMemoryCache(CacheBackend):
    """Thread-safe LRU in-memory cache supporting per-entry TTL expiration."""

    def __init__(self, max_entries: int = 500) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1.")
        self._max_entries = max_entries
        self._store: OrderedDict[str, CachedResponse] = OrderedDict()
        self._lock = threading.RLock()
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._expirations = 0

    @property
    def name(self) -> str:
        return "memory"

    def get(self, key: str) -> CachedResponse | None:
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self._misses += 1
                return None

            if entry.is_expired():
                del self._store[key]
                self._expirations += 1
                self._misses += 1
                return None

            self._store.move_to_end(key)
            self._hits += 1
            return entry

    def set(self, key: str, response: CachedResponse, ttl: int | None = None) -> None:
        effective_ttl = response.ttl if ttl is None else ttl
        if effective_ttl <= 0:
            return

        stored = CachedResponse(
            status_code=response.status_code,
            headers=dict(response.headers),
            body=response.body,
            ttl=effective_ttl,
            created_at=response.created_at,
        )

        with self._lock:
            self._purge_expired_locked()
            if key in self._store:
                self._store.move_to_end(key)
            elif len(self._store) >= self._max_entries:
                self._store.popitem(last=False)
                self._evictions += 1
            self._store[key] = stored

    def delete(self, key: str) -> bool:
        with self._lock:
            return self._store.pop(key, None) is not None

    def clear(self) -> int:
        with self._lock:
            count = len(self._store)
            self._store.clear()
            return count

    def stats(self) -> dict[str, Any]:
        with self._lock:
            self._purge_expired_locked()
            return {
                "backend": self.name,
                "entries": len(self._store),
                "max_entries": self._max_entries,
                "hits": self._hits,
                "misses": self._misses,
                "evictions": self._evictions,
                "expirations": self._expirations,
            }

    def health_check(self) -> bool:
        return True

    def _purge_expired_locked(self) -> None:
        now = time.time()
        expired_keys = [k for k, entry in self._store.items() if entry.is_expired(now)]
        for k in expired_keys:
            del self._store[k]
            self._expirations += 1
