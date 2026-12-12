# Caching Proxy Server — Complete Technical Project Report

## 1. Executive Summary

The **Caching Proxy Server** is an intermediate-level Python systems engineering project that sits between API clients and upstream HTTP services to intercept requests, cache cacheable responses in either **in-memory LRU storage** or **Redis**, and serve repeat calls directly from the cache. By eliminating redundant network round-trips and upstream computation, the proxy significantly reduces response latency and upstream API load while remaining compliant with core HTTP caching semantics (`Cache-Control`, `Age`, safe methods, and hop-by-hop header stripping).

In verified local benchmarking against a simulated 80 ms upstream API across 10 sequential requests, the proxy reduced average client-observed latency from **104.52 ms** on a cache miss to **2.43 ms** on cache hits (**43.1x speedup**), cutting upstream server calls by **90%**.

---

## 2. Problem Statement & Goals

Modern applications frequently make repetitive read requests to external REST APIs or internal microservices (product catalogs, user profiles, configuration endpoints). Without an intermediary cache:

1. **Latency increases** due to repeated TCP/TLS handshakes and upstream server processing.
2. **Upstream rate limits and costs spike** when identical `GET` requests hit origin APIs repeatedly.
3. **Resilience drops** under bursty read traffic.

### Project Objectives
- Build a clean, modular HTTP proxy in Python supporting both **reverse-proxy** (`--origin`) and **forward-proxy** (`HTTP_PROXY`) modes.
- Implement a **pluggable cache layer** supporting both zero-dependency **In-Memory LRU** and distributed **Redis** backends.
- Respect standard HTTP caching rules (`GET`/`HEAD` only, `Cache-Control` directives, canonical URL keys, hop-by-hop header removal).
- Expose diagnostic headers (`X-Cache`, `X-Cache-Backend`, `X-Proxy-Latency-Ms`, `Age`) and runtime admin endpoints (`/__proxy/health`, `/__proxy/stats`, `/__proxy/cache`).
- Deliver a GitHub-ready repository with automated unit/end-to-end tests, CI workflow, and benchmark tooling.

---

## 3. System Architecture & Design Decisions

### 3.1 High-Level Request Lifecycle

```text
+--------+         +----------------------------------+         +--------------+
| Client | ------> |       ProxyRequestHandler        | ------> | Upstream API |
+--------+         |  1. Admin route check (/__proxy) |         +--------------+
    ^              |  2. Normalize URL & cache key    |                 |
    |              |  3. Check method & Cache-Control |                 |
    |              |  4. CacheBackend.get(key)        |                 |
    |              +----------------------------------+                 |
    |                  | HIT                        | MISS / BYPASS     |
    |                  v                            v                   |
    +---------- Return cached entry      Forward via requests.Session <-+
                (X-Cache: HIT)           Evaluate cacheability & store
                                         (X-Cache: MISS or BYPASS)
```

### 3.2 Key Design Choices

| Decision | Choice Made | Rationale |
| --- | --- | --- |
| **HTTP Server** | `http.server.ThreadingHTTPServer` | Concurrently handles multiple clients via threads using Python stdlib without hiding low-level HTTP mechanics. |
| **Upstream Client** | `requests.Session` | Provides HTTP keep-alive connection pooling to the upstream origin, reducing socket churn on cache misses. |
| **Cache Abstraction** | `CacheBackend` ABC + `CachedResponse` | Decouples HTTP proxy logic from storage details, allowing seamless switching between `memory` and `redis`. |
| **Memory Eviction** | `OrderedDict` + `threading.RLock` | Gives $O(1)$ LRU promotion (`move_to_end`) and eviction (`popitem(last=False)`) with thread safety. |
| **Binary Safety in Redis** | JSON metadata + Base64 body | Safely serializes arbitrary response bytes (UTF-8 JSON, images, binary blobs) inside Redis string keys with `SETEX`. |
| **Non-Blocking Flush** | Redis `SCAN` (`scan_iter`) + batched `DELETE` | Avoids blocking the single-threaded Redis event loop, unlike `KEYS *`. |

---

## 4. Module-by-Module Implementation Walkthrough

### Step 1: Configuration (`src/caching_proxy/config.py`)
`ProxyConfig` is a validated `@dataclass(slots=True)` holding server bind settings (`host`, `port`), proxy mode (`origin`), cache settings (`backend`, `ttl`, `max_entries`, `redis_url`, `redis_prefix`), and behavior flags (`respect_cache_control`, `request_timeout`, `log_level`). It supports `.from_env()` for 12-factor environment variable loading alongside CLI overrides.

### Step 2: Cache Abstraction & Backends (`src/caching_proxy/cache/`)
- **`base.py`**: Defines `CachedResponse` (with `age_seconds()`, `is_expired()`, `to_dict()`, `from_dict()`) and the `CacheBackend` abstract base class (`get`, `set`, `delete`, `clear`, `stats`, `health_check`).
- **`memory.py`**: Implements `InMemoryCache` using `collections.OrderedDict`. Every `get()` checks TTL expiration lazily and moves active keys to the tail of the `OrderedDict`. Every `set()` purges expired items and evicts the least-recently-used key when `max_entries` is reached.
- **`redis_backend.py`**: Implements `RedisCache` with key prefixing (`proxy_cache:`), `SETEX` automatic expiration, graceful handling of corrupted JSON entries, and `RedisClientProtocol` dependency injection so tests can verify behavior cleanly without requiring a live Redis daemon.

### Step 3: HTTP Normalization & Caching Rules (`src/caching_proxy/http_utils.py`)
- **`normalize_target_url()`**: Resolves relative paths against `--origin` or passes through absolute `http(s)://` URIs, lowercasing scheme/host and sorting query parameters alphabetically so parameter reordering never causes unnecessary cache misses.
- **`build_cache_key()`**: Produces deterministic `METHOD:<sha256>` keys.
- **`strip_hop_by_hop_headers()`**: Removes RFC hop-by-hop headers (`Connection`, `Keep-Alive`, `Transfer-Encoding`, `Proxy-Connection`, etc.) plus any header names dynamically declared in `Connection`. Also strips `Content-Encoding` and stale `Content-Length` when replaying `requests`-decoded payloads so clients never see length mismatches.
- **`parse_cache_control()` & `evaluate_cacheability()`**: Enforces safe HTTP methods (`GET`, `HEAD`), cacheable status codes (`200`, `203`, `204`, `206`, `300`, `301`, `404`, `410`), `no-store` / `private` / `no-cache` exclusions, and `s-maxage` / `max-age` TTL overrides.

### Step 4: Threaded Proxy Server & Admin API (`src/caching_proxy/server.py`)
- **`ProxyMetrics`**: Thread-safe counter tracking `total_requests`, `cache_hits`, `cache_misses`, `cache_bypasses`, `upstream_errors`, hit rate percentage, and average internal hit/miss latencies.
- **`ProxyRequestHandler`**: Routes all HTTP verbs (`GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`) through one unified `_handle_request()` method. Handles upstream timeouts (`504 Gateway Timeout`) and connection failures (`502 Bad Gateway`), and exposes `/__proxy/health`, `/__proxy/stats`, and `DELETE /__proxy/cache`.

### Step 5: CLI & Packaging (`src/caching_proxy/cli.py`, `pyproject.toml`)
Provides the `caching-proxy` console script entrypoint (`python -m caching_proxy`) with `--clear-cache`, `--backend`, `--ttl`, `--max-entries`, `--no-respect-cache-control`, and `--log-level`.

---

## 5. Verification & Test Results

### 5.1 Automated Test Suite (`pytest`)
All **33 tests** across 4 test modules passed in **8.56s** on Python 3.14.5 (`pytest 9.1.1`):

| Test File | Scope Covered | Result |
| --- | --- | --- |
| `tests/test_http_utils.py` | URL normalization, query sorting, cache key determinism, `Vary` headers, hop-by-hop header stripping, `Cache-Control` parsing, cacheability matrix (17 cases) | **17 passed** |
| `tests/test_memory_cache.py` | Hit/miss counters, LRU eviction order, TTL expiration, delete/clear, 8-thread concurrent access | **5 passed** |
| `tests/test_redis_cache.py` | Binary payload base64 round-trip, prefix-scoped `clear()`, corrupted JSON resilience (via `FakeRedisClient`) | **3 passed** |
| `tests/test_proxy_e2e.py` | Live reverse proxy caching, `POST` bypass, `no-store` & `no-cache`, `/__proxy/*` admin routes, forward proxy mode, `502` connection error & `504` timeout handling | **8 passed** |

> **Note on Redis Verification**: In this workspace environment, neither a running Redis server nor the optional `redis` Python package was installed, so `RedisCache` was verified deterministically against `FakeRedisClient` implementing `RedisClientProtocol`. Running against a live Redis instance requires `pip install redis` and a Redis server on `REDIS_URL`.

### 5.2 Live Benchmark Results (`scripts/benchmark.py`)
Executed against a local mock upstream server with ~80 ms artificial processing latency (`10` consecutive requests to `/api/v1/products?category=books`):

```text
Mock Upstream : http://127.0.0.1:59329 (~80 ms simulated latency)
Caching Proxy : http://127.0.0.1:59330 (backend=memory)

Call 01 | HTTP 200 | X-Cache=MISS | Age=-  | Client Latency=104.52 ms
Call 02 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  5.54 ms
Call 03 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  1.92 ms
Call 04 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  1.62 ms
Call 05 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  2.02 ms
Call 06 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  1.51 ms
Call 07 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  3.59 ms
Call 08 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  2.59 ms
Call 09 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  1.65 ms
Call 10 | HTTP 200 | X-Cache=HIT  | Age=0  | Client Latency=  1.41 ms

--- Benchmark Summary ---
Upstream Calls Made : 1 (out of 10 requests)
Avg MISS Latency    : 104.52 ms
Avg HIT Latency     : 2.43 ms
Speedup Factor      : 43.1x faster on cache hits
```

Proxy `/__proxy/stats` output from the benchmark run:
- `total_requests`: `10`
- `cache_hits`: `9` (`hit_rate_percent`: `90.0%`)
- `cache_misses`: `1`
- `avg_miss_latency_ms` (proxy internal): `98.01 ms`
- `avg_hit_latency_ms` (proxy internal): `0.042 ms`

---

## 6. Challenges Solved During Development

1. **`Content-Encoding` & `Content-Length` Mismatch**: Because `requests` transparently decompresses `gzip`/`deflate` upstream payloads, forwarding the raw upstream `Content-Encoding` and compressed `Content-Length` headers causes client decoding errors. Stripping those entity headers and recomputing `Content-Length` from the actual cached byte buffer resolved this cleanly.
2. **Windows Loopback `502` vs `504` Behavior**: On Windows, connecting to a closed loopback port undergoes TCP SYN retries (~2s) before raising `ConnectionRefusedError`, which caused a 2.0s request timeout test to return `504` instead of `502`. Splitting error tests into an explicit simulated `ConnectionError` (`502`) and a real slow-upstream timeout (`504` with `0.08s` timeout) made verification fast and deterministic across OSes.

---

## 7. Publishing to GitHub & Future Enhancements

### Publishing Steps
```bash
cd caching-proxy-server
git init -b main
git add .
git commit -m "feat: implement HTTP caching proxy server with memory and Redis backends"
git remote add origin https://github.com/<your-username>/caching-proxy-server.git
git push -u origin main
```

### Recommended Next Enhancements
- **Conditional Revalidation (`ETag` / `If-None-Match`)**: Store upstream `ETag` / `Last-Modified` headers and revalidate stale entries to handle `304 Not Modified`.
- **Cache Invalidation on Writes**: Automatically evict matching `GET` resource keys when `POST`/`PUT`/`PATCH`/`DELETE` succeeds against the same path.
- **Asyncio Migration (`aiohttp` / `httpx`)**: Replace `ThreadingHTTPServer` with an `asyncio` event loop for C10K-scale concurrent connections.
- **HTTPS Tunneling (`CONNECT`)**: Add `do_CONNECT` socket tunneling for encrypted forward-proxy traffic.
