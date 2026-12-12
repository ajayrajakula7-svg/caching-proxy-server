"""End-to-end integration tests for CachingProxyServer against a live local upstream API."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Iterator

import pytest
import requests

from caching_proxy.config import ProxyConfig
from caching_proxy.server import CachingProxyServer


class _UpstreamState:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.next_cache_control: str = "public, max-age=60"
        self.next_status: int = 200


def _start_upstream() -> tuple[ThreadingHTTPServer, _UpstreamState]:
    state = _UpstreamState()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _respond(self, method: str) -> None:
            state.calls.append((method, self.path))
            content_len = int(self.headers.get("Content-Length", "0") or 0)
            req_body = self.rfile.read(content_len) if content_len > 0 else b""

            payload = json.dumps(
                {
                    "method": method,
                    "path": self.path,
                    "call_count": len(state.calls),
                    "echo": req_body.decode("utf-8", errors="replace"),
                }
            ).encode("utf-8")

            self.send_response(state.next_status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", state.next_cache_control)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(payload)

        def do_GET(self) -> None:
            self._respond("GET")

        def do_HEAD(self) -> None:
            self._respond("HEAD")

        def do_POST(self) -> None:
            self._respond("POST")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, state


@pytest.fixture()
def proxy_env() -> Iterator[tuple[CachingProxyServer, _UpstreamState, str]]:
    upstream, state = _start_upstream()
    origin = f"http://127.0.0.1:{upstream.server_address[1]}"
    config = ProxyConfig(host="127.0.0.1", port=0, origin=origin, backend="memory", ttl=60)
    with CachingProxyServer(config) as proxy:
        yield proxy, state, origin
    upstream.shutdown()
    upstream.server_close()


def test_reverse_proxy_caches_get_and_serves_hit(proxy_env: tuple[CachingProxyServer, _UpstreamState, str]) -> None:
    proxy, state, _ = proxy_env

    first = requests.get(f"{proxy.base_url}/users?b=2&a=1")
    second = requests.get(f"{proxy.base_url}/users?a=1&b=2")

    assert first.status_code == 200
    assert first.headers["X-Cache"] == "MISS"
    assert second.status_code == 200
    assert second.headers["X-Cache"] == "HIT"
    assert first.json()["call_count"] == 1
    assert second.json()["call_count"] == 1
    assert len(state.calls) == 1


def test_post_requests_bypass_cache(proxy_env: tuple[CachingProxyServer, _UpstreamState, str]) -> None:
    proxy, state, _ = proxy_env

    r1 = requests.post(f"{proxy.base_url}/orders", data="item=1")
    r2 = requests.post(f"{proxy.base_url}/orders", data="item=1")

    assert r1.headers["X-Cache"] == "BYPASS"
    assert r2.headers["X-Cache"] == "BYPASS"
    assert len(state.calls) == 2
    assert r2.json()["echo"] == "item=1"


def test_respects_cache_control_no_store(proxy_env: tuple[CachingProxyServer, _UpstreamState, str]) -> None:
    proxy, state, _ = proxy_env
    state.next_cache_control = "no-store"

    r1 = requests.get(f"{proxy.base_url}/secret")
    r2 = requests.get(f"{proxy.base_url}/secret")

    assert r1.headers["X-Cache"] == "BYPASS"
    assert r2.headers["X-Cache"] == "BYPASS"
    assert len(state.calls) == 2


def test_request_no_cache_forces_upstream_refresh(proxy_env: tuple[CachingProxyServer, _UpstreamState, str]) -> None:
    proxy, state, _ = proxy_env

    r1 = requests.get(f"{proxy.base_url}/items/42")
    r2 = requests.get(f"{proxy.base_url}/items/42", headers={"Cache-Control": "no-cache"})

    assert r1.headers["X-Cache"] == "MISS"
    assert r2.headers["X-Cache"] == "BYPASS"
    assert len(state.calls) == 2


def test_admin_endpoints_health_stats_and_clear(proxy_env: tuple[CachingProxyServer, _UpstreamState, str]) -> None:
    proxy, state, _ = proxy_env

    requests.get(f"{proxy.base_url}/ping")
    requests.get(f"{proxy.base_url}/ping")

    health = requests.get(f"{proxy.base_url}/__proxy/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    stats = requests.get(f"{proxy.base_url}/__proxy/stats").json()
    assert stats["proxy"]["cache_hits"] == 1
    assert stats["proxy"]["cache_misses"] == 1
    assert stats["cache"]["entries"] == 1

    cleared = requests.delete(f"{proxy.base_url}/__proxy/cache")
    assert cleared.status_code == 200
    assert cleared.json()["cleared_entries"] == 1

    after_clear = requests.get(f"{proxy.base_url}/ping")
    assert after_clear.headers["X-Cache"] == "MISS"
    assert len(state.calls) == 2


def test_forward_proxy_mode_without_origin() -> None:
    upstream, state = _start_upstream()
    origin = f"http://127.0.0.1:{upstream.server_address[1]}"
    config = ProxyConfig(host="127.0.0.1", port=0, origin=None, backend="memory", ttl=60)

    try:
        with CachingProxyServer(config) as proxy:
            proxies = {"http": proxy.base_url}
            r1 = requests.get(f"{origin}/forward-test", proxies=proxies)
            r2 = requests.get(f"{origin}/forward-test", proxies=proxies)

            assert r1.headers["X-Cache"] == "MISS"
            assert r2.headers["X-Cache"] == "HIT"
            assert len(state.calls) == 1
    finally:
        upstream.shutdown()
        upstream.server_close()


def test_upstream_connection_error_returns_502(
    proxy_env: tuple[CachingProxyServer, _UpstreamState, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxy, _, _ = proxy_env

    def _fail(*args: object, **kwargs: object) -> object:
        raise requests.ConnectionError("Simulated connection refused")

    monkeypatch.setattr(proxy._httpd.session, "request", _fail)
    resp = requests.get(f"{proxy.base_url}/unreachable")
    assert resp.status_code == 502
    assert "Upstream request failed" in resp.json()["error"]


def test_upstream_timeout_returns_504() -> None:
    import time

    class SlowHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            time.sleep(0.35)
            self.send_response(200)
            self.end_headers()

    slow_server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
    thread = threading.Thread(target=slow_server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{slow_server.server_address[1]}"

    try:
        config = ProxyConfig(host="127.0.0.1", port=0, origin=origin, backend="memory", request_timeout=0.08)
        with CachingProxyServer(config) as proxy:
            resp = requests.get(f"{proxy.base_url}/slow")
            assert resp.status_code == 504
            assert "timed out" in resp.json()["error"].lower()
    finally:
        slow_server.shutdown()
        slow_server.server_close()
