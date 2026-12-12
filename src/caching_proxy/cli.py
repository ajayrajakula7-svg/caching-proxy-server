"""Command-line interface for running and managing the caching proxy server."""

from __future__ import annotations

import argparse
import logging
import sys
from typing import Sequence

from caching_proxy.cache import create_cache_backend
from caching_proxy.config import ProxyConfig
from caching_proxy.server import CachingProxyServer


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    defaults = ProxyConfig.from_env()
    parser = argparse.ArgumentParser(
        prog="caching-proxy",
        description="HTTP Caching Proxy Server with In-Memory LRU and Redis backends.",
    )
    parser.add_argument("--host", default=defaults.host, help=f"Bind host (default: {defaults.host})")
    parser.add_argument(
        "--port", type=int, default=defaults.port, help=f"Bind port (default: {defaults.port})"
    )
    parser.add_argument(
        "--origin",
        default=defaults.origin,
        help="Upstream origin base URL for reverse-proxy mode (e.g. https://jsonplaceholder.typicode.com)",
    )
    parser.add_argument(
        "--backend",
        choices=("memory", "redis"),
        default=defaults.backend,
        help=f"Cache storage backend (default: {defaults.backend})",
    )
    parser.add_argument(
        "--ttl",
        type=int,
        default=defaults.ttl,
        help=f"Default cache TTL in seconds (default: {defaults.ttl})",
    )
    parser.add_argument(
        "--max-entries",
        type=int,
        default=defaults.max_entries,
        help=f"Max cached entries for memory LRU backend (default: {defaults.max_entries})",
    )
    parser.add_argument(
        "--redis-url",
        default=defaults.redis_url,
        help=f"Redis connection URL (default: {defaults.redis_url})",
    )
    parser.add_argument(
        "--no-respect-cache-control",
        action="store_true",
        help="Ignore Cache-Control headers and always apply --ttl for cacheable methods",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=defaults.request_timeout,
        help=f"Upstream request timeout in seconds (default: {defaults.request_timeout})",
    )
    parser.add_argument(
        "--clear-cache",
        action="store_true",
        help="Clear all keys in the configured Redis cache and exit",
    )
    parser.add_argument(
        "--log-level",
        default=defaults.log_level,
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        help=f"Logging verbosity (default: {defaults.log_level})",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )

    try:
        config = ProxyConfig(
            host=args.host,
            port=args.port,
            origin=args.origin,
            backend=args.backend,
            ttl=args.ttl,
            max_entries=args.max_entries,
            redis_url=args.redis_url,
            respect_cache_control=not args.no_respect_cache_control,
            request_timeout=args.timeout,
            log_level=args.log_level,
        )
    except ValueError as exc:
        parser.error(str(exc))

    try:
        backend = create_cache_backend(config)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.clear_cache:
        if not backend.health_check():
            print("Error: Cache backend is unreachable.", file=sys.stderr)
            return 1
        cleared = backend.clear()
        print(f"Cleared {cleared} cached entries from '{backend.name}' backend.")
        return 0

    if config.backend == "redis" and not backend.health_check():
        print(
            f"Error: Unable to connect to Redis at {config.redis_url}. "
            "Ensure Redis is running or switch to --backend memory.",
            file=sys.stderr,
        )
        return 1

    server = CachingProxyServer(config, cache_backend=backend)
    mode = f"reverse proxy -> {config.origin}" if config.origin else "forward HTTP proxy"
    print(
        f"Caching Proxy listening on {server.base_url} "
        f"[mode={mode}, backend={backend.name}, ttl={config.ttl}s]"
    )
    print("Admin endpoints: GET /__proxy/health | GET /__proxy/stats | DELETE /__proxy/cache")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down caching proxy...")
        server.shutdown()

    return 0
