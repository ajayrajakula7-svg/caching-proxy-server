"""HTTP Caching Proxy Server package."""

from caching_proxy.cache import (
    CacheBackend,
    CachedResponse,
    InMemoryCache,
    RedisCache,
    create_cache_backend,
)
from caching_proxy.config import ProxyConfig
from caching_proxy.server import CachingProxyServer

__version__ = "1.0.0"

__all__ = [
    "__version__",
    "CacheBackend",
    "CachedResponse",
    "CachingProxyServer",
    "InMemoryCache",
    "ProxyConfig",
    "RedisCache",
    "create_cache_backend",
]
