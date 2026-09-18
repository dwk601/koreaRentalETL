"""HTTP-level unit tests for the read-only API.

The server is exercised over a real socket but with a stub connection pool,
so these tests need no database and stay in the unit suite.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from korean_rental_etl.api.server import create_server

LISTING_ROW = {
    "id": 42,
    "source_id": 1,
    "source_listing_id": "abc-1",
    "url": "https://example.test/1",
    "title_ko": "어바인 원룸",
    "body_ko": "조용한 방",
    "rent_monthly_usd": Decimal("1200.00"),
    "posted_at_utc": datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC),
    "city": "Irvine",
    "category": "room",
    "is_active": True,
    "geo_point": "0101000020E6100000",
    "geo_lat": 33.68,
    "geo_lon": -117.82,
    "source": "svkoreans",
}

RUN_ROW = {
    "id": 9,
    "dag_id": "korean_rental_full_etl",
    "task_id": "extract_svkoreans",
    "status": "success",
    "rows_loaded": 12,
    "duration_sec": Decimal("3.25"),
    "started_at": datetime(2025, 1, 2, tzinfo=UTC),
    "finished_at": None,
}


class _FakeCursor:
    def __init__(self, pool: _FakePool) -> None:
        self._pool = pool

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    def execute(self, sql: str, params: Any = ()) -> None:
        self._pool.calls.append((sql, list(params)))
        if self._pool.error is not None:
            raise self._pool.error

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._pool.rows)


class _FakeConnection:
    def __init__(self, pool: _FakePool) -> None:
        self._pool = pool

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._pool)


class _FakePool:
    """Minimal stand-in for psycopg_pool.ConnectionPool."""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.error: Exception | None = None
        self.calls: list[tuple[str, list[Any]]] = []

    @contextmanager
    def connection(self):
        yield _FakeConnection(self)

    def close(self) -> None:
        pass

    @property
    def last_call(self) -> tuple[str, list[Any]]:
        return self.calls[-1]


class _Client:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url

    def get(self, path: str, method: str = "GET") -> tuple[int, Any, str]:
        request = urllib.request.Request(self.base_url + path, method=method)  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
                body = response.read().decode("utf-8")
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as error:
            body = error.read().decode("utf-8")
            content_type = error.headers.get("Content-Type", "")
            return error.code, _maybe_json(body), content_type
        return 200, _maybe_json(body), content_type


def _maybe_json(body: str) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return body


@pytest.fixture
def pool() -> _FakePool:
    return _FakePool()


@pytest.fixture
def client(pool: _FakePool):
    server = create_server("127.0.0.1", 0, pool)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield _Client(f"http://127.0.0.1:{server.server_port}")
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_listings_returns_json_array(client: _Client, pool: _FakePool):
    pool.rows = [LISTING_ROW]
    status, body, content_type = client.get("/listings")

    assert status == 200
    assert content_type.startswith("application/json")
    assert isinstance(body, list)
    assert body[0]["id"] == 42
    assert body[0]["source"] == "svkoreans"
    assert body[0]["rent_monthly_usd"] == 1200.0
    assert body[0]["posted_at_utc"] == "2025-01-02T03:04:05+00:00"
    assert body[0]["geo_point"] == {"lat": 33.68, "lon": -117.82}
    assert body[0]["title_ko"] == "어바인 원룸"


def test_listing_filters_are_passed_as_bound_parameters(client: _Client, pool: _FakePool):
    pool.rows = []
    status, body, _ = client.get(
        "/listings?city=Irvine&category=room&source=svkoreans&active=0"
        "&q=%EC%9B%90%EB%A3%B8&since=2024-01-02&limit=5&offset=2"
    )

    assert status == 200
    assert body == []
    sql, values = pool.last_call
    assert "Irvine" not in sql
    assert values[:5] == ["Irvine", "room", "svkoreans", False, "%원룸%"]
    assert values[-2:] == [5, 2]


def test_listings_limit_is_clamped_over_the_wire(client: _Client, pool: _FakePool):
    client.get("/listings?limit=10000")
    assert pool.last_call[1][-2] == 200


def test_listing_detail_returns_a_single_object(client: _Client, pool: _FakePool):
    pool.rows = [LISTING_ROW]
    status, body, _ = client.get("/listings/42")

    assert status == 200
    assert isinstance(body, dict)
    assert body["id"] == 42
    sql, values = pool.last_call
    assert "WHERE l.id = %s" in sql
    assert values == [42]


def test_listing_detail_404_when_missing(client: _Client, pool: _FakePool):
    pool.rows = []
    status, body, content_type = client.get("/listings/999999")

    assert status == 404
    assert body == {"error": "listing not found"}
    assert content_type.startswith("application/json")


@pytest.mark.parametrize("raw_id", ["abc", "1abc", "1%202", "4.2", "1/2", "42/extra/deep"])
def test_listing_detail_rejects_non_integer_ids(client: _Client, raw_id: str):
    status, body, _ = client.get(f"/listings/{raw_id}")
    assert status == 400
    assert "integer" in body["error"]


@pytest.mark.parametrize("path", ["/", "/foo", "/runs/1", "/health", "/listings.json"])
def test_unknown_routes_return_json_404(client: _Client, path: str):
    status, body, content_type = client.get(path)
    assert status == 404
    assert content_type.startswith("application/json")
    assert "error" in body


@pytest.mark.parametrize(
    "query",
    ["?limit=abc", "?limit=-1", "?offset=abc", "?since=nope", "?since=2024-13-01", "?active=maybe"],
)
def test_bad_parameters_return_json_400(client: _Client, query: str):
    status, body, content_type = client.get("/listings" + query)
    assert status == 400
    assert content_type.startswith("application/json")
    assert "error" in body


def test_runs_uses_default_limit_and_descending_order(client: _Client, pool: _FakePool):
    pool.rows = [RUN_ROW]
    status, body, _ = client.get("/runs")

    assert status == 200
    sql, values = pool.last_call
    assert "audit.etl_runs" in sql
    assert "ORDER BY id DESC" in sql
    assert values == [20]
    assert body[0]["task_id"] == "extract_svkoreans"
    assert body[0]["duration_sec"] == 3.25


def test_runs_limit_is_clamped(client: _Client, pool: _FakePool):
    client.get("/runs?limit=9999")
    assert pool.last_call[1] == [200]


def test_runs_rejects_a_bad_limit(client: _Client):
    status, body, _ = client.get("/runs?limit=abc")
    assert status == 400
    assert "limit" in body["error"]


def test_runs_payload_has_no_geo_point_field(client: _Client, pool: _FakePool):
    """WORKER-BUG: /runs rows carry a bogus geo_point key (see test_serialization)."""
    pool.rows = [RUN_ROW]
    _, body, _ = client.get("/runs")
    assert "geo_point" not in body[0]


def test_healthz_ok(client: _Client, pool: _FakePool):
    pool.rows = [{"?column?": 1}]
    status, body, _ = client.get("/healthz")

    assert status == 200
    assert body == {"status": "ok"}
    assert pool.last_call[0] == "SELECT 1"


def test_healthz_returns_503_when_the_database_is_unavailable(client: _Client, pool: _FakePool):
    pool.error = RuntimeError("connection refused")
    status, body, content_type = client.get("/healthz")

    assert status == 503
    assert body == {"error": "database unavailable"}
    assert content_type.startswith("application/json")


def test_database_failure_on_listings_returns_json_500(client: _Client, pool: _FakePool):
    pool.error = RuntimeError("boom")
    status, body, content_type = client.get("/listings")

    assert status == 500
    assert content_type.startswith("application/json")
    assert body == {"error": "database request failed"}
    # internal error details must not leak to clients
    assert "boom" not in json.dumps(body)


def test_server_survives_a_failed_request(client: _Client, pool: _FakePool):
    pool.error = RuntimeError("boom")
    assert client.get("/listings")[0] == 500
    pool.error = None
    pool.rows = [LISTING_ROW]
    assert client.get("/listings")[0] == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_write_methods_are_not_served(client: _Client, pool: _FakePool, method: str):
    status, _, _ = client.get("/listings", method=method)
    assert status >= 400
    assert pool.calls == []
