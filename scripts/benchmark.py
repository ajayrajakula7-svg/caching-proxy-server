"""Self-contained latency benchmark demonstrating MISS vs HIT speedup."""

from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import requests

# Allow running directly without editable install
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from caching_proxy.config import ProxyConfig
from caching_proxy.server import CachingProxyServer


class _SimulatedSlowAPI(BaseHTTPRequestHandler):
    """Local mock upstream API with an artificial 80 ms processing delay."""

    delay_seconds = 0.08
    request_counter = 0

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        _SimulatedSlowAPI.request_counter += 1
        time.sleep(self.delay_seconds)
        payload = json.dumps(
            {
                "endpoint": self.path,
                "upstream_call_number": _SimulatedSlowAPI.request_counter,
                "items": [{"id": i, "name": f"item-{i}"} for i in range(1, 21)],
            }
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "public, max-age=60")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def run_benchmark(iterations: int = 10) -> None:
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _SimulatedSlowAPI)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()
    origin_url = f"http://127.0.0.1:{upstream.server_address[1]}"

    config = ProxyConfig(host="127.0.0.1", port=0, origin=origin_url, backend="memory", ttl=60)

    try:
        with CachingProxyServer(config) as proxy:
            print(f"Mock Upstream : {origin_url} (~80 ms simulated latency)")
            print(f"Caching Proxy : {proxy.base_url} (backend={config.backend})\n")

            miss_latencies: list[float] = []
            hit_latencies: list[float] = []

            for i in range(1, iterations + 1):
                t0 = time.perf_counter()
                resp = requests.get(f"{proxy.base_url}/api/v1/products?category=books")
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                cache_status = resp.headers.get("X-Cache", "UNKNOWN")

                if cache_status == "MISS":
                    miss_latencies.append(elapsed_ms)
                elif cache_status == "HIT":
                    hit_latencies.append(elapsed_ms)

                print(
                    f"Call {i:02d} | HTTP {resp.status_code} | X-Cache={cache_status:<4} | "
                    f"Age={resp.headers.get('Age', '-'):<2} | Client Latency={elapsed_ms:6.2f} ms"
                )

            stats = requests.get(f"{proxy.base_url}/__proxy/stats").json()
            avg_miss = sum(miss_latencies) / len(miss_latencies)
            avg_hit = sum(hit_latencies) / len(hit_latencies)
            speedup = avg_miss / avg_hit if avg_hit > 0 else 0.0

            print("\n--- Benchmark Summary ---")
            print(f"Upstream Calls Made : {_SimulatedSlowAPI.request_counter} (out of {iterations} requests)")
            print(f"Avg MISS Latency    : {avg_miss:.2f} ms")
            print(f"Avg HIT Latency     : {avg_hit:.2f} ms")
            print(f"Speedup Factor      : {speedup:.1f}x faster on cache hits")
            print(f"Proxy Stats         : {json.dumps(stats, indent=2)}")
    finally:
        upstream.shutdown()
        upstream.server_close()


if __name__ == "__main__":
    run_benchmark()
