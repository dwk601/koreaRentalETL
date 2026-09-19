"""Integration tests for the read-only API."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    import psycopg

from korean_rental_etl.api.server import create_server


@pytest.mark.integration
class TestApiIntegration:
    """Run API requests against the integration PostgreSQL database."""

    @pytest.fixture(autouse=True)
    def server(self, test_conn: psycopg.Connection):
        with test_conn.cursor() as cur:
            cur.execute("SELECT id FROM public.sources WHERE name = 'svkoreans'")
            source_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO public.listings
                    (source_id, source_listing_id, url, title_ko, body_ko, city,
                     category, posted_at_utc, is_active)
                VALUES
                    (%s, 'api-1', 'https://example.test/1', 'Irvine room', 'quiet room', 'Irvine',
                     'apartment', %s, TRUE),
                    (%s, 'api-2', 'https://example.test/2', 'LA house', 'large house', 'Los Angeles',
                     'house', %s, FALSE)
                """,
                (
                    source_id,
                    datetime(2025, 1, 2, tzinfo=UTC),
                    source_id,
                    datetime(2025, 1, 1, tzinfo=UTC),
                ),
            )
            test_conn.commit()

        server = create_server("127.0.0.1", 0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.base_url = f"http://127.0.0.1:{server.server_port}"
        yield
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        server.pool.close()

    def request(self, path: str) -> tuple[int, Any]:
        try:
            with urllib.request.urlopen(self.base_url + path) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def test_listings_filter_and_order(self):
        status, rows = self.request("/listings?city=Irvine&active=1")
        assert status == 200
        assert [row["source_listing_id"] for row in rows] == ["api-1"]
        assert rows[0]["geo_point"] is None

        status, rows = self.request("/listings?active=0&limit=200")
        assert status == 200
        assert rows[0]["source_listing_id"] == "api-2"

    def test_missing_listing_is_not_found(self):
        status, body = self.request("/listings/999999")
        assert status == 404
        assert body["error"] == "listing not found"

    def test_runs_and_healthz(self, test_conn: psycopg.Connection):
        with test_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO audit.etl_runs (task_id, status) VALUES ('api-test', 'success')"
            )
            test_conn.commit()
        status, rows = self.request("/runs?limit=1")
        assert status == 200
        assert rows[0]["task_id"] == "api-test"

        status, body = self.request("/healthz")
        assert status == 200
        assert body == {"status": "ok"}
