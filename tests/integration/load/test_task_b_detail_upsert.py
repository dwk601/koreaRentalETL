"""Task B integration coverage for loading detail fields into public.listings."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from korean_rental_etl.load.audit import start_run
from korean_rental_etl.load.upserter import upsert_batch

if TYPE_CHECKING:
    import psycopg

SOURCE_ID = 1


def _row(**extra: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source_id": SOURCE_ID,
        "source_listing_id": "load-1",
        "url": "https://example.test/load-1",
        "content_hash": "a" * 64,
        "title_ko": "제목",
        "body_ko": "본문",
        "rent_monthly_usd": 1500,
        "deposit_usd": 3000,
        "lease_type": "monthly",
        "currency_raw": "USD",
        "price_raw_ko": "$1,500",
        "posted_at_utc": datetime(2026, 5, 1, tzinfo=UTC),
        "city": "Irvine",
        "state_or_province": "CA",
        "country": "US",
        "address_raw": "1 Main St",
        "category": "apartment",
        "bedrooms": 2,
        "bathrooms": 1.5,
        "size_sqft": 900,
        "property_type_raw": "아파트",
        "lat": 33.68,
        "lon": -117.82,
    }
    row.update(extra)
    return row


def _detail(conn: psycopg.Connection, source_listing_id: str) -> tuple[Any, ...]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT bedrooms, bathrooms, size_sqft, property_type_raw, currency_raw, is_active
            FROM public.listings WHERE source_listing_id = %s
            """,
            (source_listing_id,),
        )
        return cur.fetchone()


@pytest.mark.integration
class TestDetailUpsert:
    def test_insert_persists_detail_fields_with_numeric_scale(
        self, test_conn: psycopg.Connection
    ) -> None:
        run_db_id = start_run(task_id="load", source_name="svkoreans")
        upserted, failed, _ = upsert_batch([_row()], run_db_id)

        assert (upserted, failed) == (1, 0)
        assert _detail(test_conn, "load-1") == (2, 1.5, 900, "아파트", "USD", True)

    def test_conflict_update_refreshes_detail_fields(self, test_conn: psycopg.Connection) -> None:
        run_db_id = start_run(task_id="load", source_name="svkoreans")
        upsert_batch([_row()], run_db_id)
        upserted, failed, _ = upsert_batch(
            [
                _row(
                    content_hash="b" * 64,
                    bedrooms=3,
                    bathrooms=2.5,
                    size_sqft=1600,
                    property_type_raw="하우스",
                    currency_raw="KRW",
                )
            ],
            run_db_id,
        )

        assert (upserted, failed) == (1, 0)
        assert _detail(test_conn, "load-1") == (3, 2.5, 1600, "하우스", "KRW", True)
        with test_conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM public.listings")
            assert cur.fetchone()[0] == 1

    def test_rows_without_detail_fields_load_as_null(self, test_conn: psycopg.Connection) -> None:
        run_db_id = start_run(task_id="load", source_name="svkoreans")
        row = _row(source_listing_id="load-2", url="https://example.test/load-2")
        for key in ("bedrooms", "bathrooms", "size_sqft", "property_type_raw"):
            row.pop(key)

        upserted, failed, _ = upsert_batch([row], run_db_id)

        assert (upserted, failed) == (1, 0)
        assert _detail(test_conn, "load-2")[:4] == (None, None, None, None)

    def test_half_bath_precision_is_preserved_not_rounded_away(
        self, test_conn: psycopg.Connection
    ) -> None:
        run_db_id = start_run(task_id="load", source_name="svkoreans")
        upsert_batch(
            [
                _row(
                    source_listing_id="load-3",
                    url="https://example.test/load-3",
                    bedrooms=4,
                    bathrooms=2.5,
                )
            ],
            run_db_id,
        )

        bedrooms, bathrooms = _detail(test_conn, "load-3")[:2]
        assert float(bedrooms) == 4.0
        assert float(bathrooms) == 2.5
