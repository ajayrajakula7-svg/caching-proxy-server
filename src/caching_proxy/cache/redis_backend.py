"""Redis-backed cache storage implementation."""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

from caching_proxy.cache.base import CacheBackend, CachedResponse

logger = logging.getLogger(__name__)


class RedisClientProtocol(Protocol):
    """Minimal subset of ``redis.Redis`` methods used by :class:`RedisCache`."""

    def get(self, name: str) -> bytes | str | None: ...
    def setex(self, name: str, time: int, value: str | bytes) -> Any: ...
    def delete(self, *names: str) -> int: ...
    def scan_iter(self, match: str | None = None, count: int | None = None) -> Any: ...
    def ping(self) -> bool: ...


class RedisCache(CacheBackend):
    """Distributed cache backend backed by Redis with native key TTL expiration."""

    def __init__(
        self,
        redis_url: str = "redis://localhost:6379/0",
        prefix: str = "proxy_cache:",
        client: RedisClientProtocol | None = None,
    ) -> None:
        self._redis_url = redis_url
        self._prefix = prefix
        self._hits = 0
        self._misses = 0

        if client is not None:
            self._client: RedisClientProtocol = client
        else:
            self._client = self._create_client(redis_url)

    @staticmethod
    def _create_client(redis_url: str) -> RedisClientProtocol:
        try:
            import redis
        except ImportError as exc:
            raise RuntimeError(
                "The 'redis' package is required for the Redis backend. "
                "Install it with: pip install redis"
            ) from exc

        return redis.Redis.from_url(redis_url, decode_responses=True)

    @property
    def name(self) -> str:
        return "redis"

    def _prefixed(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def get(self, key: str) -> CachedResponse | None:
        raw = self._client.get(self._prefixed(key))
        if raw is None:
            self._misses += 1
            return None

        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        try:
            data = json.loads(text)
            entry = CachedResponse.from_dict(data)
        except (json.JSONDecodeError, KeyError, ValueError) as exc:
            logger.warning("Corrupted cache entry for key %s: %s", key, exc)
            self._misses += 1
            return None

        if entry.is_expired():
            self.delete(key)
            self._misses += 1
            return None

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
        payload = json.dumps(stored.to_dict())
        self._client.setex(self._prefixed(key), effective_ttl, payload)

    def delete(self, key: str) -> bool:
        deleted = self._client.delete(self._prefixed(key))
        return int(deleted) > 0

    def clear(self) -> int:
        pattern = f"{self._prefix}*"
        batch: list[str] = []
        total_deleted = 0

        for full_key in self._client.scan_iter(match=pattern, count=200):
            key_str = full_key.decode("utf-8") if isinstance(full_key, bytes) else str(full_key)
            batch.append(key_str)
            if len(batch) >= 200:
                total_deleted += int(self._client.delete(*batch))
                batch.clear()

        if batch:
            total_deleted += int(self._client.delete(*batch))

        return total_deleted

    def stats(self) -> dict[str, Any]:
        key_count = sum(1 for _ in self._client.scan_iter(match=f"{self._prefix}*", count=200))
        return {
            "backend": self.name,
            "entries": key_count,
            "prefix": self._prefix,
            "hits": self._hits,
            "misses": self._misses,
        }

    def health_check(self) -> bool:
        try:
            return bool(self._client.ping())
        except Exception as exc:
            logger.error("Redis health check failed: %s", exc)
            return False
