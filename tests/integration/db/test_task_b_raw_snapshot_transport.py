"""Task B integration coverage for raw snapshot transport and migration replay.

Exercises the real `raw.scraped_pages` JSONB column, the newest-snapshot
selection in `get_unparsed_pages`, and replaying migration 005.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from korean_rental_etl.db.connection import get_cursor
from korean_rental_etl.extract.raw_writer import get_unparsed_pages, save

if TYPE_CHECKING:
    import psycopg

MIGRATION_005 = (
    Path(__file__).resolve().parents[3] / "sql" / "migrations" / "005_listing_detail_fields.sql"
)
SOURCE_ID = 1


def _insert_page(
    conn: psycopg.Connection,
    *,
    url: str,
    content_hash: str,
    fetched_at: datetime,
    list_meta: str | None = None,
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO raw.scraped_pages
                (source_id, url, html_content, content_hash, http_status, list_meta, fetched_at)
            VALUES (%s, %s, %s, %s, 200, %s::jsonb, %s)
            RETURNING id
            """,
            (SOURCE_ID, url, f"<html>{content_hash}</html>", content_hash, list_meta, fetched_at),
        )
        page_id = cur.fetchone()[0]
    conn.commit()
    return int(page_id)


@pytest.mark.integration
class TestListMetaRoundTrip:
    def test_metadata_is_stored_as_jsonb_with_serialisable_date(
        self, test_conn: psycopg.Connection
    ) -> None:
        assert save(
            source_id=SOURCE_ID,
            url="https://example.test/meta-1",
            html="<html>1</html>",
            http_status=200,
            list_page_location="[LA]",
            list_meta={
                "post_date": datetime(2026, 5, 1, 9, 30, tzinfo=UTC),
                "location": "Irvine",
                "category": "룸메",
                "price": "$2,000",
            },
        )
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT list_meta, list_page_location FROM raw.scraped_pages WHERE url = %s",
                ("https://example.test/meta-1",),
            )
            meta, legacy_location = cur.fetchone()

        assert isinstance(meta, dict), f"list_meta came back as {type(meta)!r}, not JSONB"
        assert meta["post_date"] == "2026-05-01T09:30:00+00:00"
        assert meta["location"] == "Irvine"
        assert meta["category"] == "룸메"
        assert meta["price"] == "$2,000"
        assert legacy_location == "[LA]", "legacy list_page_location must still be populated"

    def test_plain_date_metadata_round_trips(self, test_conn: psycopg.Connection) -> None:
        assert save(
            source_id=SOURCE_ID,
            url="https://example.test/meta-2",
            html="<html>2</html>",
            list_meta={"post_date": date(2026, 5, 2), "location": None},
        )
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT list_meta FROM raw.scraped_pages WHERE url = %s",
                ("https://example.test/meta-2",),
            )
            meta = cur.fetchone()[0]

        assert meta["post_date"] == "2026-05-02"
        assert meta["location"] is None
        assert meta["category"] is None and meta["price"] is None

    def test_legacy_call_without_metadata_still_inserts(
        self, test_conn: psycopg.Connection
    ) -> None:
        assert save(
            source_id=SOURCE_ID,
            url="https://example.test/meta-3",
            html="<html>3</html>",
            list_page_location="[OC]",
        )
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT list_meta, list_page_location FROM raw.scraped_pages WHERE url = %s",
                ("https://example.test/meta-3",),
            )
            meta, legacy_location = cur.fetchone()

        assert meta is None
        assert legacy_location == "[OC]"

    def test_identical_snapshot_is_not_duplicated(self, test_conn: psycopg.Connection) -> None:
        kwargs: dict[str, Any] = {
            "source_id": SOURCE_ID,
            "url": "https://example.test/meta-4",
            "html": "<html>same</html>",
            "list_meta": {"post_date": date(2026, 5, 3)},
        }
        assert save(**kwargs) is True
        assert save(**kwargs) is False
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM raw.scraped_pages WHERE url = %s",
                ("https://example.test/meta-4",),
            )
            assert cur.fetchone()[0] == 1


@pytest.mark.integration
class TestNewestSnapshotSelection:
    def test_only_the_newest_snapshot_per_url_is_unparsed(
        self, test_conn: psycopg.Connection
    ) -> None:
        now = datetime.now(UTC)
        _insert_page(
            test_conn,
            url="https://example.test/a",
            content_hash="a" * 64,
            fetched_at=now - timedelta(days=1),
        )
        newest = _insert_page(
            test_conn, url="https://example.test/a", content_hash="b" * 64, fetched_at=now
        )

        pages = get_unparsed_pages(SOURCE_ID, limit=10)

        assert [page["id"] for page in pages] == [newest]
        assert pages[0]["content_hash"] == "b" * 64

    def test_tied_fetched_at_is_broken_by_row_id(self, test_conn: psycopg.Connection) -> None:
        tied = datetime.now(UTC)
        _insert_page(
            test_conn, url="https://example.test/b", content_hash="c" * 64, fetched_at=tied
        )
        newer = _insert_page(
            test_conn, url="https://example.test/b", content_hash="d" * 64, fetched_at=tied
        )

        pages = get_unparsed_pages(SOURCE_ID, limit=10)

        assert [page["id"] for page in pages] == [newer]

    def test_older_snapshot_is_not_resurrected_when_newest_is_staged(
        self, test_conn: psycopg.Connection
    ) -> None:
        """Newest selection must happen before the already-staged filter."""
        now = datetime.now(UTC)
        _insert_page(
            test_conn,
            url="https://example.test/c",
            content_hash="e" * 64,
            fetched_at=now - timedelta(hours=2),
        )
        _insert_page(test_conn, url="https://example.test/c", content_hash="f" * 64, fetched_at=now)
        with test_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO staging.listings_staging
                    (source_id, source_listing_id, url, content_hash, title_ko)
                VALUES (%s, 'c-1', %s, %s, '제목')
                """,
                (SOURCE_ID, "https://example.test/c", "f" * 64),
            )
        test_conn.commit()

        pages = get_unparsed_pages(SOURCE_ID, limit=10)

        assert pages == [], (
            "the already-parsed newest snapshot must not fall back to an older snapshot"
        )

    def test_transport_columns_are_returned_for_the_transform_stage(
        self, test_conn: psycopg.Connection
    ) -> None:
        _insert_page(
            test_conn,
            url="https://example.test/d",
            content_hash="1" * 64,
            fetched_at=datetime.now(UTC),
            list_meta='{"post_date": "2026-05-04", "location": "Irvine", "category": "\\uc544\\ud30c\\ud2b8", "price": "$1,500"}',
        )
        with test_conn.cursor() as cur:
            cur.execute(
                "UPDATE raw.scraped_pages SET list_page_location = '[LA]' WHERE url = %s",
                ("https://example.test/d",),
            )
        test_conn.commit()

        page = get_unparsed_pages(SOURCE_ID, limit=10)[0]

        assert page["list_meta"]["location"] == "Irvine"
        assert page["list_meta"]["category"] == "아파트"
        assert page["list_page_location"] == "[LA]"
        assert isinstance(page["fetched_at"], datetime)


@pytest.mark.integration
class TestMigrationReplay:
    def test_migration_005_replays_without_error_and_preserves_data(
        self, test_conn: psycopg.Connection
    ) -> None:
        sql = MIGRATION_005.read_text()
        with test_conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO public.listings
                    (source_id, source_listing_id, url, title_ko, bedrooms, bathrooms,
                     size_sqft, property_type_raw, is_active)
                VALUES (%s, 'replay-1', 'https://example.test/replay', '제목', 2, 1.5, 900,
                        '아파트', TRUE)
                """,
                (SOURCE_ID,),
            )
            test_conn.commit()
            cur.execute(sql)
            cur.execute(sql)
            test_conn.commit()
            cur.execute(
                """
                SELECT bedrooms, bathrooms, size_sqft, property_type_raw
                FROM public.listings WHERE source_listing_id = 'replay-1'
                """
            )
            assert cur.fetchone() == (2, 1.5, 900, "아파트")

    def test_replaying_004_then_005_keeps_the_detail_columns(
        self, test_conn: psycopg.Connection
    ) -> None:
        """initdb applies the directory in order; a rerun must be order-safe."""
        prune = (MIGRATION_005.parent / "004_prune_dead_columns.sql").read_text()
        with test_conn.cursor() as cur:
            cur.execute(prune)
            cur.execute(MIGRATION_005.read_text())
            test_conn.commit()

        with get_cursor() as cur:
            cur.execute(
                """
                SELECT table_schema, column_name
                FROM information_schema.columns
                WHERE (table_schema, table_name) IN
                      (('staging', 'listings_staging'), ('public', 'listings'))
                  AND column_name IN ('bedrooms', 'bathrooms', 'size_sqft', 'property_type_raw')
                """
            )
            found = cur.fetchall()
        assert len(found) == 8, f"detail columns missing after replay: {found}"

        with get_cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'raw' AND table_name = 'scraped_pages' "
                "AND column_name = 'list_meta'"
            )
            assert cur.fetchone() is not None
