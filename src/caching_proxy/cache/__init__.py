"""Cache backend factory and exports."""

from __future__ import annotations

from caching_proxy.cache.base import CacheBackend, CachedResponse
from caching_proxy.cache.memory import InMemoryCache
from caching_proxy.cache.redis_backend import RedisCache
from caching_proxy.config import ProxyConfig


def create_cache_backend(config: ProxyConfig) -> CacheBackend:
    """Instantiate the configured cache backend."""
    if config.backend == "memory":
        return InMemoryCache(max_entries=config.max_entries)
    if config.backend == "redis":
        return RedisCache(redis_url=config.redis_url, prefix=config.redis_prefix)
    raise ValueError(f"Unknown cache backend: {config.backend}")


__all__ = [
    "CacheBackend",
    "CachedResponse",
    "InMemoryCache",
    "RedisCache",
    "create_cache_backend",
]
