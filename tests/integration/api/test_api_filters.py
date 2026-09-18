"""Integration coverage for API search filters, paging, and the read-only guardrail."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from korean_rental_etl.api.server import create_pool, create_server

if TYPE_CHECKING:
    import psycopg


@pytest.mark.integration
class TestApiFilters:
    """Exercise the query parameters that the happy-path test does not cover."""

    @pytest.fixture(autouse=True)
    def seeded_server(self, test_conn: psycopg.Connection):
        with test_conn.cursor() as cur:
            cur.execute("SELECT id FROM public.sources WHERE name = 'svkoreans'")
            svkoreans = cur.fetchone()[0]
            cur.execute("SELECT id FROM public.sources WHERE name <> 'svkoreans' LIMIT 1")
            other_row = cur.fetchone()
            other = other_row[0] if other_row else svkoreans
            cur.execute(
                """
                INSERT INTO public.listings
                    (source_id, source_listing_id, url, title_ko, body_ko, address_raw,
                     city, category, rent_monthly_usd, posted_at_utc, is_active)
                VALUES
                    (%s, 'f-old', 'https://example.test/old', '오래된 원룸', 'old room',
                     '100 Main St', 'Irvine', 'room', 900.00, %s, TRUE),
                    (%s, 'f-new', 'https://example.test/new', '새 아파트', 'new apartment',
                     '200 Oak Ave', 'Irvine', 'apartment', 1800.50, %s, TRUE),
                    (%s, 'f-other', 'https://example.test/other', '다른 소스', 'other source',
                     '300 Elm Rd', 'Chicago', 'room', 1100.00, %s, TRUE)
                """,
                (
                    svkoreans,
                    datetime(2025, 1, 1, tzinfo=UTC),
                    svkoreans,
                    datetime(2025, 6, 1, tzinfo=UTC),
                    other,
                    datetime(2025, 3, 1, tzinfo=UTC),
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
            with urllib.request.urlopen(self.base_url + path, timeout=10) as response:  # noqa: S310
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def ids(self, path: str) -> list[str]:
        status, rows = self.request(path)
        assert status == 200
        return [row["source_listing_id"] for row in rows]

    def test_text_search_matches_title_body_and_address(self):
        assert self.ids("/listings?q=%EC%98%A4%EB%9E%98%EB%90%9C") == ["f-old"]  # 오래된
        assert self.ids("/listings?q=apartment") == ["f-new"]
        assert self.ids("/listings?q=Oak%20Ave") == ["f-new"]
        assert self.ids("/listings?q=nothing-matches-this") == []

    def test_since_filters_on_posted_at(self):
        assert self.ids("/listings?since=2025-02-01&city=Irvine") == ["f-new"]
        assert self.ids("/listings?since=2026-01-01") == []

    def test_category_and_source_filters(self):
        assert self.ids("/listings?category=apartment") == ["f-new"]
        assert set(self.ids("/listings?source=svkoreans")) == {"f-new", "f-old"}

    def test_limit_and_offset_page_through_the_default_ordering(self):
        ordered = self.ids("/listings")
        assert ordered == ["f-new", "f-other", "f-old"]
        assert self.ids("/listings?limit=1") == ["f-new"]
        assert self.ids("/listings?limit=1&offset=2") == ["f-old"]
        assert self.ids("/listings?limit=0") == []

    def test_listing_detail_returns_the_row_with_source_and_numbers(self, test_conn):
        with test_conn.cursor() as cur:
            cur.execute("SELECT id FROM public.listings WHERE source_listing_id = 'f-new'")
            listing_id = cur.fetchone()[0]
        status, body = self.request(f"/listings/{listing_id}")
        assert status == 200
        assert body["source_listing_id"] == "f-new"
        assert body["source"] == "svkoreans"
        assert body["rent_monthly_usd"] == 1800.50
        assert body["posted_at_utc"].startswith("2025-06-01")
        assert body["geo_point"] is None

    def test_bad_parameters_are_rejected_before_touching_the_database(self):
        for path in ("/listings?since=nope", "/listings?limit=abc", "/listings?active=maybe"):
            status, body = self.request(path)
            assert status == 400, path
            assert "error" in body

    def test_api_pool_transactions_are_read_only(self):
        """The guardrail must reject writes made over the API connection."""
        pool = create_pool()
        try:
            with pool.connection() as conn, conn.cursor() as cur:  # noqa: SIM117
                with pytest.raises(Exception, match="(?i)read.only"):
                    cur.execute("UPDATE public.listings SET city = 'hacked'")
        finally:
            pool.close()
