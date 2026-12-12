"""Unit tests for the thread-safe InMemoryCache LRU backend."""

from __future__ import annotations

import threading
import time

from caching_proxy.cache import CachedResponse, InMemoryCache


def _make_response(body: bytes = b"ok", ttl: int = 60, created_at: float | None = None) -> CachedResponse:
    return CachedResponse(
        status_code=200,
        headers={"Content-Type": "text/plain"},
        body=body,
        ttl=ttl,
        created_at=time.time() if created_at is None else created_at,
    )


def test_memory_cache_set_and_get_hit_miss() -> None:
    cache = InMemoryCache(max_entries=10)
    assert cache.get("missing") is None

    cache.set("k1", _make_response(b"hello"))
    hit = cache.get("k1")
    assert hit is not None
    assert hit.body == b"hello"

    stats = cache.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1
    assert stats["entries"] == 1


def test_memory_cache_lru_eviction_order() -> None:
    cache = InMemoryCache(max_entries=2)
    cache.set("k1", _make_response(b"1"))
    cache.set("k2", _make_response(b"2"))

    # Access k1 so k2 becomes the least-recently-used key
    assert cache.get("k1") is not None

    cache.set("k3", _make_response(b"3"))
    assert cache.get("k2") is None
    assert cache.get("k1") is not None
    assert cache.get("k3") is not None
    assert cache.stats()["evictions"] == 1


def test_memory_cache_ttl_expiration() -> None:
    cache = InMemoryCache(max_entries=5)
    expired = _make_response(b"stale", ttl=1, created_at=time.time() - 5.0)
    cache.set("stale_key", expired, ttl=1)

    assert cache.get("stale_key") is None
    stats = cache.stats()
    assert stats["expirations"] >= 1
    assert stats["entries"] == 0


def test_memory_cache_delete_and_clear() -> None:
    cache = InMemoryCache(max_entries=5)
    cache.set("a", _make_response(b"a"))
    cache.set("b", _make_response(b"b"))

    assert cache.delete("a") is True
    assert cache.delete("a") is False
    assert cache.clear() == 1
    assert cache.get("b") is None


def test_memory_cache_thread_safety() -> None:
    cache = InMemoryCache(max_entries=100)
    errors: list[Exception] = []

    def worker(worker_id: int) -> None:
        try:
            for i in range(50):
                key = f"w{worker_id}-{i % 10}"
                cache.set(key, _make_response(f"{worker_id}:{i}".encode()))
                cache.get(key)
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert cache.stats()["entries"] <= 100
