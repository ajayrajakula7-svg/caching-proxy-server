"""Unit tests for RedisCache using an in-memory fake Redis client."""

from __future__ import annotations

import fnmatch
import time
from typing import Iterator

from caching_proxy.cache import CachedResponse, RedisCache


class FakeRedisClient:
    """Minimal in-memory stand-in matching RedisClientProtocol for deterministic tests."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[str, float]] = {}

    def get(self, name: str) -> str | None:
        record = self._data.get(name)
        if record is None:
            return None
        value, expires_at = record
        if time.time() >= expires_at:
            del self._data[name]
            return None
        return value

    def setex(self, name: str, time: int, value: str | bytes) -> bool:
        raw = value.decode("utf-8") if isinstance(value, bytes) else value
        self._data[name] = (raw, __import__("time").time() + time)
        return True

    def delete(self, *names: str) -> int:
        removed = 0
        for name in names:
            if name in self._data:
                del self._data[name]
                removed += 1
        return removed

    def scan_iter(self, match: str | None = None, count: int | None = None) -> Iterator[str]:
        keys = list(self._data.keys())
        for key in keys:
            if match is None or fnmatch.fnmatch(key, match):
                yield key

    def ping(self) -> bool:
        return True


def test_redis_cache_roundtrip_preserves_binary_payloads() -> None:
    fake = FakeRedisClient()
    cache = RedisCache(prefix="test_proxy:", client=fake)

    binary_body = bytes(range(256))
    entry = CachedResponse(
        status_code=200,
        headers={"Content-Type": "application/octet-stream"},
        body=binary_body,
        ttl=30,
    )
    cache.set("bin-key", entry)

    loaded = cache.get("bin-key")
    assert loaded is not None
    assert loaded.status_code == 200
    assert loaded.body == binary_body
    assert loaded.headers == {"Content-Type": "application/octet-stream"}


def test_redis_cache_clear_only_deletes_matching_prefix() -> None:
    fake = FakeRedisClient()
    fake.setex("unrelated:key", 60, "keep-me")

    cache = RedisCache(prefix="proxy_cache:", client=fake)
    cache.set("k1", CachedResponse(200, {}, b"one", ttl=60))
    cache.set("k2", CachedResponse(200, {}, b"two", ttl=60))

    assert cache.stats()["entries"] == 2
    cleared = cache.clear()
    assert cleared == 2
    assert cache.stats()["entries"] == 0
    assert fake.get("unrelated:key") == "keep-me"


def test_redis_cache_handles_corrupted_json_gracefully() -> None:
    fake = FakeRedisClient()
    fake.setex("proxy_cache:bad", 60, "{not-valid-json")

    cache = RedisCache(prefix="proxy_cache:", client=fake)
    assert cache.get("bad") is None
    assert cache.stats()["misses"] == 1
    assert cache.health_check() is True
