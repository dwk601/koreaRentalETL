"""Small read-only HTTP API backed by PostgreSQL."""

from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import date, datetime
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlsplit

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from korean_rental_etl.db.connection import get_conninfo

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

_LISTING_TEXT = (
    "COALESCE(l.title_ko,'') || ' ' || COALESCE(l.body_ko,'') || ' ' || COALESCE(l.address_raw,'')"
)
_LISTING_SELECT = "SELECT l.*, ST_Y(l.geo_point) AS geo_lat, ST_X(l.geo_point) AS geo_lon, s.name AS source FROM public.listings l JOIN public.sources s ON s.id = l.source_id"


class BadParameterError(ValueError):
    """A request parameter could not be parsed or is out of range."""


def _integer(params: Mapping[str, str], name: str, default: int, maximum: int | None = None) -> int:
    value = params.get(name)
    if value is None or value == "":
        result = default
    else:
        try:
            result = int(value)
        except ValueError as exc:
            raise BadParameterError(f"{name} must be an integer") from exc
    if result < 0:
        raise BadParameterError(f"{name} must not be negative")
    if maximum is not None:
        result = min(result, maximum)
    return result


def _active(value: str) -> bool:
    if value in {"1", "true", "True"}:
        return True
    if value in {"0", "false", "False"}:
        return False
    raise BadParameterError("active must be 0 or 1")


def build_listings_query(params: Mapping[str, str]) -> tuple[str, list[Any]]:
    """Build the parameterized listings query for a request.

    The function deliberately accepts only scalar string values so it can be used
    directly with the result of ``parse_qs`` after its values are normalized.
    User values are always query parameters, never SQL fragments.
    """
    clauses: list[str] = []
    values: list[Any] = []

    if "city" in params and params["city"]:
        clauses.append("l.city = %s")
        values.append(params["city"])
    if "category" in params and params["category"]:
        clauses.append("l.category = %s")
        values.append(params["category"])
    if "source" in params and params["source"]:
        clauses.append("s.name = %s")
        values.append(params["source"])
    if "bedrooms_min" in params and params["bedrooms_min"] != "":
        bedrooms_min = _integer(params, "bedrooms_min", 0)
        clauses.append("l.bedrooms IS NOT NULL AND l.bedrooms >= %s")
        values.append(bedrooms_min)

    active_value = params.get("active") or "1"
    if active_value:
        clauses.append("l.is_active = %s")
        values.append(_active(active_value))

    if "q" in params and params["q"]:
        clauses.append(f"{_LISTING_TEXT} ILIKE %s")
        values.append(f"%{params['q']}%")

    if "since" in params and params["since"]:
        try:
            since = date.fromisoformat(params["since"])
        except ValueError as exc:
            raise BadParameterError("since must be an ISO date (YYYY-MM-DD)") from exc
        clauses.append("l.posted_at_utc >= %s")
        values.append(since)

    limit = _integer(params, "limit", 50, maximum=200)
    offset = _integer(params, "offset", 0)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    sql = f"{_LISTING_SELECT}{where} ORDER BY posted_at_utc DESC NULLS LAST, id DESC LIMIT %s OFFSET %s"
    values.extend((limit, offset))
    return sql, values


def _api_conninfo() -> str:
    """Use the ETL connection settings with PostgreSQL's read-only guardrail."""
    return f"{get_conninfo()} options='-c default_transaction_read_only=on'"


def create_pool() -> ConnectionPool:
    """Create the API's read-only connection pool."""
    return ConnectionPool(
        conninfo=_api_conninfo(),
        min_size=1,
        max_size=10,
        kwargs={"row_factory": dict_row},
    )


def _json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return value.hex()
    return value


def _serialize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    result = {
        key: _json_value(value)
        for key, value in row.items()
        if key not in {"geo_point", "geo_lat", "geo_lon"}
    }
    if "geo_lat" in row or "geo_lon" in row:
        lat = row.get("geo_lat")
        lon = row.get("geo_lon")
        result["geo_point"] = (
            None
            if lat is None or lon is None
            else {"lat": _json_value(lat), "lon": _json_value(lon)}
        )
    return result


def _parse_params(query: str) -> dict[str, str]:
    parsed = parse_qs(query, keep_blank_values=True)
    return {key: values[-1] for key, values in parsed.items()}


class ApiHandler(BaseHTTPRequestHandler):
    """HTTP request handler for the four read-only endpoints."""

    server: ApiHTTPServer

    def _send_json(self, status: HTTPStatus, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: HTTPStatus, message: str) -> None:
        self._send_json(status, {"error": message})

    def _query(self, sql: str, values: list[Any] | tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        with self.server.pool.connection() as conn, conn.cursor() as cur:
            cur.execute(sql, values)
            return cast("list[dict[str, Any]]", cur.fetchall())

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path.rstrip("/") or "/"
        try:
            if path == "/listings":
                self._listings(_parse_params(parsed.query))
            elif path.startswith("/listings/"):
                self._listing_detail(path.removeprefix("/listings/"))
            elif path == "/runs":
                self._runs(_parse_params(parsed.query))
            elif path == "/healthz":
                self._health()
            else:
                self._error(HTTPStatus.NOT_FOUND, "not found")
        except BadParameterError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception:
            logger.exception("API request failed")
            self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "database request failed")

    def _listings(self, params: dict[str, str]) -> None:
        sql, values = build_listings_query(params)
        rows = self._query(sql, values)
        self._send_json(HTTPStatus.OK, [_serialize_row(row) for row in rows])

    def _listing_detail(self, raw_id: str) -> None:
        try:
            listing_id = int(raw_id)
        except ValueError as exc:
            raise BadParameterError("listing id must be an integer") from exc
        if listing_id < 1:
            raise BadParameterError("listing id must be positive")
        rows = self._query(
            f"{_LISTING_SELECT} WHERE l.id = %s",
            [listing_id],
        )
        if not rows:
            self._error(HTTPStatus.NOT_FOUND, "listing not found")
            return
        self._send_json(HTTPStatus.OK, _serialize_row(rows[0]))

    def _runs(self, params: dict[str, str]) -> None:
        limit = _integer(params, "limit", 20, maximum=200)
        rows = self._query("SELECT * FROM audit.etl_runs ORDER BY id DESC LIMIT %s", [limit])
        self._send_json(HTTPStatus.OK, [_serialize_row(row) for row in rows])

    def _health(self) -> None:
        try:
            self._query("SELECT 1")
        except Exception:
            logger.exception("Health check failed")
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, "database unavailable")
            return
        self._send_json(HTTPStatus.OK, {"status": "ok"})

    def log_message(self, format: str, *args: object) -> None:
        logger.info("%s - %s", self.address_string(), format % args)


class ApiHTTPServer(ThreadingHTTPServer):
    """Threading server carrying the API connection pool."""

    def __init__(self, address: tuple[str, int], pool: ConnectionPool):
        super().__init__(address, ApiHandler)
        self.pool = pool


def create_server(
    host: str = "0.0.0.0", port: int = 8080, pool: ConnectionPool | None = None
) -> ApiHTTPServer:
    """Create an API server, optionally with a test-supplied connection pool."""
    return ApiHTTPServer((host, port), pool or create_pool())


def main() -> None:
    """Run the API server until interrupted."""
    parser = argparse.ArgumentParser(description="Korean rental read API")
    parser.add_argument("--host", default=os.environ.get("API_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("API_PORT", "8080")))
    args = parser.parse_args()
    pool = create_pool()
    server = create_server(args.host, args.port, pool)
    logger.info("Korean rental API listening on %s:%d", args.host, server.server_port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        pool.close()


if __name__ == "__main__":
    main()
