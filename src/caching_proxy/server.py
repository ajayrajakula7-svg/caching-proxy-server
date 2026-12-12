"""Threaded HTTP caching proxy server and request handler."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import requests

from caching_proxy.cache import CacheBackend, CachedResponse, create_cache_backend
from caching_proxy.config import ProxyConfig
from caching_proxy.http_utils import (
    CACHEABLE_METHODS,
    build_cache_key,
    evaluate_cacheability,
    normalize_target_url,
    parse_cache_control,
    strip_hop_by_hop_headers,
)

logger = logging.getLogger(__name__)


@dataclass
class ProxyMetrics:
    """Thread-safe aggregate metrics for proxy traffic and latency."""

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    total_requests: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    cache_bypasses: int = 0
    upstream_errors: int = 0
    hit_latency_total_ms: float = 0.0
    miss_latency_total_ms: float = 0.0

    def record_hit(self, latency_ms: float) -> None:
        with self._lock:
            self.total_requests += 1
            self.cache_hits += 1
            self.hit_latency_total_ms += latency_ms

    def record_miss(self, latency_ms: float) -> None:
        with self._lock:
            self.total_requests += 1
            self.cache_misses += 1
            self.miss_latency_total_ms += latency_ms

    def record_bypass(self) -> None:
        with self._lock:
            self.total_requests += 1
            self.cache_bypasses += 1

    def record_error(self) -> None:
        with self._lock:
            self.total_requests += 1
            self.upstream_errors += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            cacheable_total = self.cache_hits + self.cache_misses
            hit_rate = (self.cache_hits / cacheable_total * 100.0) if cacheable_total else 0.0
            avg_hit_ms = (self.hit_latency_total_ms / self.cache_hits) if self.cache_hits else 0.0
            avg_miss_ms = (
                self.miss_latency_total_ms / self.cache_misses if self.cache_misses else 0.0
            )
            return {
                "total_requests": self.total_requests,
                "cache_hits": self.cache_hits,
                "cache_misses": self.cache_misses,
                "cache_bypasses": self.cache_bypasses,
                "upstream_errors": self.upstream_errors,
                "hit_rate_percent": round(hit_rate, 2),
                "avg_hit_latency_ms": round(avg_hit_ms, 3),
                "avg_miss_latency_ms": round(avg_miss_ms, 3),
            }


class _CoreHTTPServer(ThreadingHTTPServer):
    """Internal ThreadingHTTPServer holding shared proxy state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        config: ProxyConfig,
        cache_backend: CacheBackend,
    ) -> None:
        self.config = config
        self.cache = cache_backend
        self.metrics = ProxyMetrics()
        self.session = requests.Session()
        super().__init__(server_address, ProxyRequestHandler)

    def server_close(self) -> None:
        self.session.close()
        super().server_close()


class ProxyRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler that serves cached responses or forwards requests to upstream."""

    protocol_version = "HTTP/1.1"
    server: _CoreHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        logger.debug("%s - %s", self.client_address[0], format % args)

    def do_GET(self) -> None:
        self._handle_request()

    def do_HEAD(self) -> None:
        self._handle_request()

    def do_POST(self) -> None:
        self._handle_request()

    def do_PUT(self) -> None:
        self._handle_request()

    def do_PATCH(self) -> None:
        self._handle_request()

    def do_DELETE(self) -> None:
        self._handle_request()

    def do_OPTIONS(self) -> None:
        self._handle_request()

    def _handle_request(self) -> None:
        if self.path.startswith("/__proxy/"):
            self._handle_admin_route()
            return

        start = time.perf_counter()
        method = self.command.upper()

        try:
            target_url = normalize_target_url(
                request_target=self.path,
                origin=self.server.config.origin,
                host_header=self.headers.get("Host"),
            )
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return

        request_cc = parse_cache_control(self.headers.get("Cache-Control"))
        is_cacheable_method = method in CACHEABLE_METHODS
        bypass_lookup = (
            not is_cacheable_method
            or (
                self.server.config.respect_cache_control
                and ("no-cache" in request_cc or "no-store" in request_cc)
            )
        )

        cache_key = build_cache_key(method, target_url)

        if not bypass_lookup:
            cached = self.server.cache.get(cache_key)
            if cached is not None:
                latency_ms = (time.perf_counter() - start) * 1000.0
                self.server.metrics.record_hit(latency_ms)
                logger.info("CACHE HIT  %s %s (%.2f ms)", method, target_url, latency_ms)
                self._send_cached_response(cached, latency_ms)
                return

        request_body = self._read_request_body()
        upstream_headers = strip_hop_by_hop_headers(dict(self.headers.items()))
        # Drop Host so requests sets the upstream Host header automatically.
        upstream_headers = {
            k: v for k, v in upstream_headers.items() if k.lower() != "host"
        }

        try:
            upstream_resp = self.server.session.request(
                method=method,
                url=target_url,
                headers=upstream_headers,
                data=request_body,
                timeout=self.server.config.request_timeout,
                allow_redirects=False,
            )
        except requests.Timeout:
            self.server.metrics.record_error()
            logger.warning("UPSTREAM TIMEOUT %s %s", method, target_url)
            self._send_json(504, {"error": "Upstream request timed out", "url": target_url})
            return
        except requests.RequestException as exc:
            self.server.metrics.record_error()
            logger.warning("UPSTREAM ERROR %s %s: %s", method, target_url, exc)
            self._send_json(502, {"error": f"Upstream request failed: {exc}", "url": target_url})
            return

        body = b"" if method == "HEAD" else upstream_resp.content
        clean_headers = strip_hop_by_hop_headers(
            dict(upstream_resp.headers),
            drop_entity_length=True,
        )
        response_cc = parse_cache_control(upstream_resp.headers.get("Cache-Control"))

        should_store, ttl = evaluate_cacheability(
            method=method,
            request_cc=request_cc,
            status_code=upstream_resp.status_code,
            response_cc=response_cc,
            default_ttl=self.server.config.ttl,
            respect_cache_control=self.server.config.respect_cache_control,
        )

        latency_ms = (time.perf_counter() - start) * 1000.0

        if should_store and not bypass_lookup:
            entry = CachedResponse(
                status_code=upstream_resp.status_code,
                headers=clean_headers,
                body=body,
                ttl=ttl,
            )
            self.server.cache.set(cache_key, entry, ttl=ttl)
            cache_status = "MISS"
            self.server.metrics.record_miss(latency_ms)
            logger.info("CACHE MISS %s %s -> %d (%.2f ms)", method, target_url, upstream_resp.status_code, latency_ms)
        else:
            cache_status = "BYPASS"
            self.server.metrics.record_bypass()
            logger.info("BYPASS     %s %s -> %d (%.2f ms)", method, target_url, upstream_resp.status_code, latency_ms)

        self._write_proxy_response(
            status_code=upstream_resp.status_code,
            headers=clean_headers,
            body=body,
            cache_status=cache_status,
            latency_ms=latency_ms,
            age_seconds=None,
            send_body=(method != "HEAD"),
        )

    def _handle_admin_route(self) -> None:
        if self.path == "/__proxy/health" and self.command == "GET":
            healthy = self.server.cache.health_check()
            status = 200 if healthy else 503
            self._send_json(
                status,
                {
                    "status": "ok" if healthy else "degraded",
                    "backend": self.server.cache.name,
                    "origin": self.server.config.origin,
                },
            )
            return

        if self.path == "/__proxy/stats" and self.command == "GET":
            self._send_json(
                200,
                {
                    "proxy": self.server.metrics.snapshot(),
                    "cache": self.server.cache.stats(),
                },
            )
            return

        if self.path == "/__proxy/cache" and self.command == "DELETE":
            cleared = self.server.cache.clear()
            logger.info("CACHE CLEARED (%d entries removed)", cleared)
            self._send_json(200, {"cleared_entries": cleared})
            return

        self._send_json(404, {"error": "Unknown proxy admin endpoint"})

    def _read_request_body(self) -> bytes | None:
        content_length = self.headers.get("Content-Length")
        if not content_length:
            return None
        try:
            length = int(content_length)
        except ValueError:
            return None
        if length <= 0:
            return None
        return self.rfile.read(length)

    def _send_cached_response(self, cached: CachedResponse, latency_ms: float) -> None:
        self._write_proxy_response(
            status_code=cached.status_code,
            headers=cached.headers,
            body=cached.body,
            cache_status="HIT",
            latency_ms=latency_ms,
            age_seconds=cached.age_seconds(),
            send_body=(self.command.upper() != "HEAD"),
        )

    def _write_proxy_response(
        self,
        *,
        status_code: int,
        headers: dict[str, str],
        body: bytes,
        cache_status: str,
        latency_ms: float,
        age_seconds: int | None,
        send_body: bool,
    ) -> None:
        self.send_response(status_code)
        for name, value in headers.items():
            if name.lower() in {"content-length", "x-cache", "x-cache-backend", "x-proxy-latency-ms", "age"}:
                continue
            self.send_header(name, value)

        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Cache", cache_status)
        self.send_header("X-Cache-Backend", self.server.cache.name)
        self.send_header("X-Proxy-Latency-Ms", f"{latency_ms:.3f}")
        if age_seconds is not None:
            self.send_header("Age", str(age_seconds))
        self.end_headers()

        if send_body and body:
            self.wfile.write(body)

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        if self.command.upper() != "HEAD":
            self.wfile.write(encoded)


class CachingProxyServer:
    """High-level lifecycle wrapper around the threaded HTTP caching proxy."""

    def __init__(
        self,
        config: ProxyConfig,
        cache_backend: CacheBackend | None = None,
    ) -> None:
        self.config = config
        self.cache = cache_backend or create_cache_backend(config)
        self._httpd = _CoreHTTPServer((config.host, config.port), config, self.cache)
        self._thread: threading.Thread | None = None

    @property
    def server_address(self) -> tuple[str, int]:
        host, port = self._httpd.server_address[:2]
        return str(host), int(port)

    @property
    def base_url(self) -> str:
        host, port = self.server_address
        return f"http://{host}:{port}"

    def start_in_background(self) -> None:
        """Start serving requests on a daemon background thread."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def serve_forever(self) -> None:
        """Run the server loop in the calling thread until interrupted."""
        self._httpd.serve_forever()

    def shutdown(self) -> None:
        """Gracefully stop the HTTP server and release socket resources."""
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)

    def __enter__(self) -> CachingProxyServer:
        self.start_in_background()
        return self

    def __exit__(self, *_: Any) -> None:
        self.shutdown()
