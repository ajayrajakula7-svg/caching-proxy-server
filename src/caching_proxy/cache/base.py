"""Abstract cache backend interface and shared response model."""

from __future__ import annotations

import base64
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class CachedResponse:
    """Serializable representation of a cached HTTP response."""

    status_code: int
    headers: dict[str, str]
    body: bytes
    ttl: int
    created_at: float = field(default_factory=time.time)

    def age_seconds(self, now: float | None = None) -> int:
        """Return non-negative whole seconds elapsed since the response was cached."""
        current = time.time() if now is None else now
        return max(0, int(current - self.created_at))

    def is_expired(self, now: float | None = None) -> bool:
        """Return True if the entry has exceeded its TTL."""
        if self.ttl <= 0:
            return True
        current = time.time() if now is None else now
        return current >= (self.created_at + self.ttl)

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-safe dictionary (body encoded as base64)."""
        return {
            "status_code": self.status_code,
            "headers": self.headers,
            "body_b64": base64.b64encode(self.body).decode("ascii"),
            "ttl": self.ttl,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> CachedResponse:
        """Reconstruct a :class:`CachedResponse` from a dictionary created by :meth:`to_dict`."""
        body_raw = base64.b64decode(payload["body_b64"].encode("ascii"))
        return cls(
            status_code=int(payload["status_code"]),
            headers=dict(payload["headers"]),
            body=body_raw,
            ttl=int(payload["ttl"]),
            created_at=float(payload["created_at"]),
        )


class CacheBackend(ABC):
    """Abstract contract implemented by all cache storage backends."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Short identifier for this backend (e.g. 'memory' or 'redis')."""

    @abstractmethod
    def get(self, key: str) -> CachedResponse | None:
        """Fetch a non-expired cached response for ``key``, or ``None`` on miss."""

    @abstractmethod
    def set(self, key: str, response: CachedResponse, ttl: int | None = None) -> None:
        """Store ``response`` under ``key`` with an optional TTL override (seconds)."""

    @abstractmethod
    def delete(self, key: str) -> bool:
        """Remove a single entry by key. Returns True if an entry existed."""

    @abstractmethod
    def clear(self) -> int:
        """Remove all cached entries and return the count of cleared entries."""

    @abstractmethod
    def stats(self) -> dict[str, Any]:
        """Return backend-specific operational metrics."""

    @abstractmethod
    def health_check(self) -> bool:
        """Return True if the backend is reachable and ready."""
