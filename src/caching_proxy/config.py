"""Configuration dataclass and environment loader for the caching proxy server."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal

BackendType = Literal["memory", "redis"]


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(slots=True)
class ProxyConfig:
    """Runtime configuration for :class:`caching_proxy.server.CachingProxyServer`."""

    host: str = "127.0.0.1"
    port: int = 8080
    origin: str | None = None
    backend: BackendType = "memory"
    ttl: int = 60
    max_entries: int = 500
    redis_url: str = "redis://localhost:6379/0"
    redis_prefix: str = "proxy_cache:"
    respect_cache_control: bool = True
    request_timeout: float = 15.0
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        if not (0 <= self.port <= 65535):
            raise ValueError(f"Port must be between 0 and 65535, got {self.port}.")
        if self.ttl < 0:
            raise ValueError(f"TTL must be non-negative, got {self.ttl}.")
        if self.max_entries < 1:
            raise ValueError(f"max_entries must be at least 1, got {self.max_entries}.")
        if self.backend not in ("memory", "redis"):
            raise ValueError(f"Unsupported backend '{self.backend}'. Choose 'memory' or 'redis'.")
        if self.request_timeout <= 0:
            raise ValueError("request_timeout must be greater than 0.")
        if self.origin:
            normalized = self.origin.strip().rstrip("/")
            if not normalized.startswith(("http://", "https://")):
                raise ValueError(
                    f"Origin URL must start with http:// or https://, got '{self.origin}'."
                )
            self.origin = normalized
        else:
            self.origin = None
        self.log_level = self.log_level.upper()

    @classmethod
    def from_env(cls) -> ProxyConfig:
        """Build a :class:`ProxyConfig` populated from environment variables."""
        backend_raw = os.getenv("CACHE_BACKEND", "memory").strip().lower()
        backend: BackendType = "redis" if backend_raw == "redis" else "memory"
        return cls(
            host=os.getenv("PROXY_HOST", "127.0.0.1"),
            port=int(os.getenv("PROXY_PORT", "8080")),
            origin=os.getenv("PROXY_ORIGIN") or None,
            backend=backend,
            ttl=int(os.getenv("CACHE_TTL", "60")),
            max_entries=int(os.getenv("CACHE_MAX_ENTRIES", "500")),
            redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            redis_prefix=os.getenv("REDIS_PREFIX", "proxy_cache:"),
            respect_cache_control=_parse_bool(os.getenv("RESPECT_CACHE_CONTROL"), True),
            request_timeout=float(os.getenv("REQUEST_TIMEOUT", "15.0")),
            log_level=os.getenv("LOG_LEVEL", "INFO"),
        )
