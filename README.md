# Caching Proxy Server

An HTTP caching proxy server built in Python that intercepts outgoing API requests, caches eligible responses in **in-memory LRU** storage or **Redis**, and serves repeat calls directly from the cache to cut latency and upstream load.

Designed with a clean, modular architecture, RFC-aware `Cache-Control` handling, thread-safe concurrency, runtime observability endpoints, and an automated `pytest` test suite.

---

## Features

- **Dual Proxy Modes**
  - **Reverse / Origin Proxy**: Forward requests from `http://localhost:8080/...` to a configured `--origin` base URL.
  - **Forward HTTP Proxy**: Act as a standard `HTTP_PROXY` handling absolute request URIs (`GET http://api.example.com/...`) when `--origin` is omitted.
- **Pluggable Cache Backends**
  - **In-Memory LRU (`memory`)**: Thread-safe `OrderedDict` cache with `RLock`, configurable `--max-entries` eviction, and per-entry TTL expiration.
  - **Redis (`redis`)**: Distributed cache storing JSON metadata + base64-encoded payloads (preserving binary responses) with native `SETEX` TTL and non-blocking `SCAN` clearing.
- **HTTP Caching Semantics**
  - Canonicalizes URLs and sorts query parameters so `/items?b=2&a=1` and `/items?a=1&b=2` share the same SHA-256 cache key.
  - Caches safe methods (`GET`, `HEAD`) and cacheable status codes (`200`, `203`, `204`, `206`, `300`, `301`, `404`, `410`); bypasses mutating methods (`POST`, `PUT`, `PATCH`, `DELETE`).
  - Respects `Cache-Control` directives (`no-store`, `no-cache`, `private`, `max-age`, `s-maxage`), with `--no-respect-cache-control` override.
  - Strips RFC hop-by-hop headers and recomputes `Content-Length` cleanly for decompressed payloads.
- **Observability & Admin API**
  - Adds diagnostic response headers: `X-Cache: HIT | MISS | BYPASS`, `X-Cache-Backend`, `X-Proxy-Latency-Ms`, and `Age`.
  - Built-in management endpoints:
    - `GET /__proxy/health` — Backend connectivity status
    - `GET /__proxy/stats` — Hit rate, latency averages, evictions, and entry count
    - `DELETE /__proxy/cache` — Flush all cached entries at runtime

---

## Architecture

```text
Client (curl / browser / app)
        │
        ▼
┌───────────────────────────────────────────┐
│        CachingProxyServer (Threaded)      │
│  1. Normalize URL & build SHA-256 key     │
│  2. Check Cache-Control & method rules    │
│  3. Lookup in CacheBackend                │
└───────┬──────────────────────────┬────────┘
        │ HIT                      │ MISS / BYPASS
        ▼                          ▼
 Return cached response     Forward via requests.Session
 (X-Cache: HIT, Age)               │
                                   ▼
                            Upstream Origin API
                                   │
                                   ▼
                        Store if cacheable + return
                        (X-Cache: MISS / BYPASS)
```

### Project Structure

```text
caching-proxy-server/
├── .github/workflows/ci.yml        # GitHub Actions pytest workflow
├── docs/PROJECT_REPORT.md          # Complete scratch-to-output technical report
├── scripts/benchmark.py            # Offline MISS vs HIT latency benchmark
├── src/caching_proxy/
│   ├── __init__.py
│   ├── __main__.py                 # Enables `python -m caching_proxy`
│   ├── cli.py                      # Argparse CLI & bootstrap
│   ├── config.py                   # ProxyConfig dataclass & env loader
│   ├── http_utils.py               # URL normalization, Cache-Control, keys, headers
│   ├── server.py                   # ThreadingHTTPServer, handler, metrics, admin API
│   └── cache/
│       ├── __init__.py             # Backend factory
│       ├── base.py                 # CacheBackend ABC & CachedResponse model
│       ├── memory.py               # Thread-safe InMemoryCache (LRU + TTL)
│       └── redis_backend.py        # RedisCache implementation
├── tests/
│   ├── test_http_utils.py
│   ├── test_memory_cache.py
│   ├── test_proxy_e2e.py
│   └── test_redis_cache.py
├── .env.example
├── LICENSE
├── pyproject.toml
└── requirements.txt
```

---

## Quickstart

### 1. Clone & Install

```bash
git clone https://github.com/ajayrajakula7-svg/caching-proxy-server.git
cd caching-proxy-server

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -e ".[dev]"
```

### 2. Run in Reverse-Proxy Mode (In-Memory Cache)

```bash
caching-proxy --port 8080 --origin https://jsonplaceholder.typicode.com --ttl 60
```

Or run directly as a module:

```bash
python -m caching_proxy --port 8080 --origin https://jsonplaceholder.typicode.com --ttl 60
```

Test repeat calls with `curl -i`:

```bash
# First request -> X-Cache: MISS
curl -i http://127.0.0.1:8080/posts/1

# Second request -> X-Cache: HIT
curl -i http://127.0.0.1:8080/posts/1
```

### 3. Run with Redis Backend

Start Redis (e.g., via Docker):

```bash
docker run -d --name proxy-redis -p 6379:6379 redis:7-alpine
```

Start the proxy pointing to Redis:

```bash
caching-proxy --port 8080 --origin https://jsonplaceholder.typicode.com --backend redis --redis-url redis://localhost:6379/0 --ttl 120
```

Clear Redis cache via CLI:

```bash
caching-proxy --backend redis --redis-url redis://localhost:6379/0 --clear-cache
```

### 4. Inspect Stats & Clear Cache at Runtime

```bash
curl http://127.0.0.1:8080/__proxy/health
curl http://127.0.0.1:8080/__proxy/stats
curl -X DELETE http://127.0.0.1:8080/__proxy/cache
```

---

## CLI Options

| Flag | Default | Description |
| --- | --- | --- |
| `--host` | `127.0.0.1` | Bind interface address |
| `--port` | `8080` | Listening port |
| `--origin` | `None` | Upstream origin base URL (omit for forward proxy mode) |
| `--backend` | `memory` | Cache backend (`memory` or `redis`) |
| `--ttl` | `60` | Default cache TTL in seconds |
| `--max-entries` | `500` | Maximum entries in memory LRU cache |
| `--redis-url` | `redis://localhost:6379/0` | Redis connection URI |
| `--no-respect-cache-control` | `False` | Ignore `Cache-Control` headers and always apply `--ttl` |
| `--timeout` | `15.0` | Upstream HTTP request timeout in seconds |
| `--clear-cache` | `False` | Clear configured backend cache and exit |
| `--log-level` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

---

## Testing & Benchmark

Run the full automated test suite:

```bash
pytest
```

Run the self-contained latency benchmark (starts an in-process mock upstream API with ~80 ms simulated delay):

```bash
python scripts/benchmark.py
```

Observed benchmark run (`10` sequential requests, memory backend):
- **Call 01 (`MISS`)**: `104.52 ms`
- **Calls 02–10 (`HIT`)**: `2.43 ms` average client latency (**43.1x faster**)
- **Upstream Calls Made**: `1` out of `10` requests (`90.0%` hit rate)

---

## License

MIT License — see [LICENSE](LICENSE).
