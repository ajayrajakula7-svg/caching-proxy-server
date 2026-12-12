"""HTTP helper utilities for URL normalization, headers, Cache-Control, and cache keys."""

from __future__ import annotations

import hashlib
from typing import Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

HOP_BY_HOP_HEADERS: frozenset[str] = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
    }
)

# Headers stripped when storing/replaying decompressed upstream payloads via requests.
RESPONSE_ENTITY_HEADERS_TO_RECOMPUTE: frozenset[str] = frozenset(
    {
        "content-length",
        "content-encoding",
    }
)

CACHEABLE_METHODS: frozenset[str] = frozenset({"GET", "HEAD"})
CACHEABLE_STATUS_CODES: frozenset[int] = frozenset({200, 203, 204, 206, 300, 301, 404, 410})


def strip_hop_by_hop_headers(
    headers: Mapping[str, str],
    *,
    drop_entity_length: bool = False,
) -> dict[str, str]:
    """Return a copy of ``headers`` excluding RFC hop-by-hop and Connection-listed headers."""
    extra_hop: set[str] = set()
    for name, value in headers.items():
        if name.lower() == "connection":
            for token in value.split(","):
                cleaned = token.strip().lower()
                if cleaned:
                    extra_hop.add(cleaned)

    excluded = HOP_BY_HOP_HEADERS | extra_hop
    if drop_entity_length:
        excluded = excluded | RESPONSE_ENTITY_HEADERS_TO_RECOMPUTE

    return {
        name: value
        for name, value in headers.items()
        if name.lower() not in excluded
    }


def parse_cache_control(header_value: str | None) -> dict[str, str | bool]:
    """Parse an HTTP ``Cache-Control`` header into lowercase directive -> value/True."""
    directives: dict[str, str | bool] = {}
    if not header_value:
        return directives

    for raw_part in header_value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        if "=" in part:
            key, val = part.split("=", 1)
            directives[key.strip().lower()] = val.strip().strip('"')
        else:
            directives[part.lower()] = True
    return directives


def normalize_target_url(
    request_target: str,
    origin: str | None = None,
    host_header: str | None = None,
) -> str:
    """Resolve and canonicalize the upstream target URL with sorted query parameters.

    Supports both reverse-proxy paths (when ``origin`` is configured) and forward-proxy
    absolute-URI requests (e.g., ``GET http://api.example.com/items?b=2&a=1``).
    """
    if request_target.startswith(("http://", "https://")):
        raw_url = request_target
    elif origin:
        path = request_target if request_target.startswith("/") else f"/{request_target}"
        raw_url = f"{origin.rstrip('/')}{path}"
    elif host_header:
        path = request_target if request_target.startswith("/") else f"/{request_target}"
        raw_url = f"http://{host_header}{path}"
    else:
        raise ValueError(
            "Cannot determine target URL: configure --origin or send an absolute proxy URL."
        )

    parts = urlsplit(raw_url)
    sorted_query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)), doseq=True)
    normalized_path = parts.path or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), normalized_path, sorted_query, ""))


def build_cache_key(
    method: str,
    target_url: str,
    headers: Mapping[str, str] | None = None,
    vary_headers: tuple[str, ...] = (),
) -> str:
    """Generate a deterministic, collision-resistant cache key for a request."""
    normalized_method = method.upper()
    parts = [normalized_method, target_url]

    if headers and vary_headers:
        lower_headers = {k.lower(): v for k, v in headers.items()}
        for header_name in sorted(h.lower() for h in vary_headers):
            parts.append(f"{header_name}={lower_headers.get(header_name, '')}")

    digest = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()
    return f"{normalized_method}:{digest}"


def evaluate_cacheability(
    method: str,
    request_cc: Mapping[str, str | bool],
    status_code: int,
    response_cc: Mapping[str, str | bool],
    default_ttl: int,
    respect_cache_control: bool = True,
) -> tuple[bool, int]:
    """Decide whether a response may be cached and compute its effective TTL in seconds."""
    if method.upper() not in CACHEABLE_METHODS:
        return False, 0

    if status_code not in CACHEABLE_STATUS_CODES:
        return False, 0

    if default_ttl <= 0 and not respect_cache_control:
        return False, 0

    if respect_cache_control:
        if "no-store" in request_cc or "no-store" in response_cc or "private" in response_cc:
            return False, 0

        for directive in ("s-maxage", "max-age"):
            raw_age = response_cc.get(directive)
            if isinstance(raw_age, str) and raw_age.isdigit():
                parsed_ttl = int(raw_age)
                return (parsed_ttl > 0, parsed_ttl)

        if "no-cache" in response_cc:
            return False, 0

    if default_ttl <= 0:
        return False, 0
    return True, default_ttl
