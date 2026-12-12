"""Unit tests for HTTP normalization, Cache-Control parsing, and cache keys."""

from __future__ import annotations

import pytest

from caching_proxy.http_utils import (
    build_cache_key,
    evaluate_cacheability,
    normalize_target_url,
    parse_cache_control,
    strip_hop_by_hop_headers,
)


def test_normalize_target_url_reverse_proxy_sorts_query_params() -> None:
    url_a = normalize_target_url("/posts?userId=1&sort=asc", origin="https://API.Example.com/")
    url_b = normalize_target_url("/posts?sort=asc&userId=1", origin="https://api.example.com")
    assert url_a == "https://api.example.com/posts?sort=asc&userId=1"
    assert url_a == url_b


def test_normalize_target_url_forward_proxy_absolute_uri() -> None:
    url = normalize_target_url("http://Example.ORG/v1/items?b=2&a=1")
    assert url == "http://example.org/v1/items?a=1&b=2"


def test_normalize_target_url_raises_without_origin_or_host() -> None:
    with pytest.raises(ValueError, match="Cannot determine target URL"):
        normalize_target_url("/items", origin=None, host_header=None)


def test_build_cache_key_is_deterministic_and_method_sensitive() -> None:
    k_get_1 = build_cache_key("get", "https://api.example.com/data")
    k_get_2 = build_cache_key("GET", "https://api.example.com/data")
    k_head = build_cache_key("HEAD", "https://api.example.com/data")
    assert k_get_1 == k_get_2
    assert k_get_1 != k_head


def test_build_cache_key_respects_vary_headers() -> None:
    k_json = build_cache_key(
        "GET",
        "https://api.example.com/data",
        headers={"Accept": "application/json"},
        vary_headers=("accept",),
    )
    k_xml = build_cache_key(
        "GET",
        "https://api.example.com/data",
        headers={"Accept": "application/xml"},
        vary_headers=("accept",),
    )
    assert k_json != k_xml


def test_strip_hop_by_hop_headers_removes_rfc_and_connection_listed_headers() -> None:
    headers = {
        "Content-Type": "application/json",
        "Connection": "keep-alive, X-Custom-Hop",
        "Keep-Alive": "timeout=5",
        "X-Custom-Hop": "secret",
        "Transfer-Encoding": "chunked",
        "Content-Encoding": "gzip",
        "Content-Length": "42",
    }
    cleaned = strip_hop_by_hop_headers(headers, drop_entity_length=True)
    assert cleaned == {"Content-Type": "application/json"}


def test_parse_cache_control_extracts_flags_and_max_age() -> None:
    parsed = parse_cache_control('public, max-age="120", no-transform')
    assert parsed == {"public": True, "max-age": "120", "no-transform": True}


@pytest.mark.parametrize(
    ("method", "req_cc", "status", "resp_cc", "default_ttl", "respect", "expected"),
    [
        ("GET", {}, 200, {}, 60, True, (True, 60)),
        ("POST", {}, 200, {}, 60, True, (False, 0)),
        ("GET", {}, 500, {}, 60, True, (False, 0)),
        ("GET", {"no-store": True}, 200, {}, 60, True, (False, 0)),
        ("GET", {}, 200, {"no-store": True}, 60, True, (False, 0)),
        ("GET", {}, 200, {"private": True}, 60, True, (False, 0)),
        ("GET", {}, 200, {"max-age": "30"}, 60, True, (True, 30)),
        ("GET", {}, 200, {"s-maxage": "90", "max-age": "30"}, 60, True, (True, 90)),
        ("GET", {}, 200, {"max-age": "0"}, 60, True, (False, 0)),
        ("GET", {}, 200, {"no-store": True}, 45, False, (True, 45)),
    ],
)
def test_evaluate_cacheability(
    method: str,
    req_cc: dict,
    status: int,
    resp_cc: dict,
    default_ttl: int,
    respect: bool,
    expected: tuple[bool, int],
) -> None:
    assert (
        evaluate_cacheability(method, req_cc, status, resp_cc, default_ttl, respect)
        == expected
    )
