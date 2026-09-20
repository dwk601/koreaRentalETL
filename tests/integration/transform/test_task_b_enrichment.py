"""Task B integration coverage for staging detail fields and historical enrichment.

`enrich_existing` repairs retained public rows from raw snapshots. It must not
reactivate listings, must not write staging rows, must not geocode, must not
overwrite known values with nulls, and must page past its per-query limit.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

import pytest

from korean_rental_etl.db.connection import get_cursor
from korean_rental_etl.transform import pipeline
from korean_rental_etl.transform.staging_writer import insert_staging_row

if TYPE_CHECKING:
    import psycopg

SOURCE_ID = 1
SOURCE_NAME = "svkoreans"


class _StubParser:
    """Returns a canned detail dict keyed by the HTML marker of the snapshot."""

    def __init__(self, by_html: dict[str, dict[str, Any]]) -> None:
        self.by_html = by_html
        self.seen_html: list[str] = []

    def parse_detail(self, html: str, url: str) -> dict[str, Any]:
        self.seen_html.append(html)
        return dict(self.by_html[html])


def _insert_listing(
    conn: psycopg.Connection,
    *,
    source_listing_id: str,
    url: str,
    is_active: bool = True,
    bedrooms: float | None = None,
    size_sqft: int | None = None,
    title: str = "원본 제목",
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.listings
                (source_id, source_listing_id, url, title_ko, bedrooms, size_sqft,
                 is_active, last_seen_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, TIMESTAMPTZ '2026-01-01 00:00:00+00')
            RETURNING id
            """,
            (SOURCE_ID, source_listing_id, url, title, bedrooms, size_sqft, is_active),
        )
        listing_id = int(cur.fetchone()[0])
    conn.commit()
    return listing_id


def _insert_snapshot(
    conn: psycopg.Connection,
    *,
    url: str,
    html: str,
    content_hash: str,
    fetched_at: datetime,
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO raw.scraped_pages
                (source_id, url, html_content, content_hash, http_status, fetched_at)
            VALUES (%s, %s, %s, %s, 200, %s)
            RETURNING id
            """,
            (SOURCE_ID, url, html, content_hash, fetched_at),
        )
        page_id = int(cur.fetchone()[0])
    conn.commit()
    return page_id


def _listing(conn: psycopg.Connection, listing_id: int) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT title_ko, bedrooms, bathrooms, size_sqft, property_type_raw,
                   posted_at_utc, is_active, last_seen_at
            FROM public.listings WHERE id = %s
            """,
            (listing_id,),
        )
        row = cur.fetchone()
    keys = (
        "title_ko",
        "bedrooms",
        "bathrooms",
        "size_sqft",
        "property_type_raw",
        "posted_at_utc",
        "is_active",
        "last_seen_at",
    )
    return dict(zip(keys, row, strict=True))


@pytest.mark.integration
class TestStagingDetailFields:
    def _row(self, **extra: Any) -> dict[str, Any]:
        row: dict[str, Any] = {
            "source_id": SOURCE_ID,
            "source_listing_id": "stage-1",
            "url": "https://example.test/stage-1",
            "content_hash": "a" * 64,
            "title_ko": "제목",
            "body_ko": "본문",
            "raw_price": "$1,500",
            "raw_location": "Irvine",
            "raw_posted_at": "2026-05-01",
            "contact_block": "",
            "rent_monthly_usd": 1500,
            "posted_at_utc": "2026-05-01T00:00:00Z",
            "city": "Irvine",
            "category": "apartment",
            "bedrooms": 2,
            "bathrooms": 1.5,
            "size_sqft": 900,
            "property_type_raw": "아파트",
        }
        row.update(extra)
        return row

    def test_detail_fields_round_trip_on_insert(self, test_conn: psycopg.Connection) -> None:
        staging_id = insert_staging_row(self._row())
        assert staging_id is not None

        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT bedrooms, bathrooms, size_sqft, property_type_raw "
                "FROM staging.listings_staging WHERE id = %s",
                (staging_id,),
            )
            assert cur.fetchone() == (2, 1.5, 900, "아파트")

    def test_conflict_update_refreshes_detail_fields(self, test_conn: psycopg.Connection) -> None:
        insert_staging_row(self._row())
        staging_id = insert_staging_row(
            self._row(
                content_hash="b" * 64,
                bedrooms=3,
                bathrooms=2,
                size_sqft=1200,
                property_type_raw="하우스",
            )
        )

        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT bedrooms, bathrooms, size_sqft, property_type_raw, loaded_at "
                "FROM staging.listings_staging WHERE id = %s",
                (staging_id,),
            )
            bedrooms, bathrooms, size_sqft, property_type_raw, loaded_at = cur.fetchone()
            cur.execute("SELECT count(*) FROM staging.listings_staging")
            assert cur.fetchone()[0] == 1

        assert (bedrooms, bathrooms, size_sqft, property_type_raw) == (3, 2, 1200, "하우스")
        assert loaded_at is None, "a re-parsed row must be re-loadable"

    def test_missing_detail_fields_are_stored_as_null(self, test_conn: psycopg.Connection) -> None:
        staging_id = insert_staging_row(
            self._row(
                source_listing_id="stage-2",
                url="https://example.test/stage-2",
                content_hash="c" * 64,
                bedrooms=None,
                bathrooms=None,
                size_sqft=None,
                property_type_raw=None,
            )
        )
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT bedrooms, bathrooms, size_sqft, property_type_raw "
                "FROM staging.listings_staging WHERE id = %s",
                (staging_id,),
            )
            assert cur.fetchone() == (None, None, None, None)


@pytest.mark.integration
class TestEnrichExisting:
    def test_uses_the_newest_snapshot_and_fills_detail_fields(
        self, test_conn: psycopg.Connection
    ) -> None:
        url = "https://example.test/enrich-1"
        listing_id = _insert_listing(test_conn, source_listing_id="e-1", url=url)
        now = datetime.now(UTC)
        _insert_snapshot(
            test_conn,
            url=url,
            html="OLD",
            content_hash="a" * 64,
            fetched_at=now - timedelta(days=2),
        )
        _insert_snapshot(test_conn, url=url, html="NEW", content_hash="b" * 64, fetched_at=now)
        parser = _StubParser(
            {
                "OLD": {"title_ko": "옛 제목", "bedrooms": 1, "raw_posted_at": ""},
                "NEW": {
                    "title_ko": "새 제목",
                    "bedrooms": 3,
                    "bathrooms": 2.5,
                    "size_sqft": 1400,
                    "property_type_raw": "하우스",
                    "raw_posted_at": "2026-05-04",
                },
            }
        )

        with (
            patch.object(pipeline, "_get_parser", return_value=parser),
            patch.object(pipeline, "geocode") as geocode,
        ):
            updated = pipeline.enrich_existing(source_name=SOURCE_NAME)

        assert updated == 1
        assert parser.seen_html == ["NEW"], "enrichment parsed a stale snapshot"
        row = _listing(test_conn, listing_id)
        assert (row["bedrooms"], row["bathrooms"], row["size_sqft"]) == (3, 2.5, 1400)
        assert row["property_type_raw"] == "하우스"
        assert row["title_ko"] == "새 제목"
        assert row["posted_at_utc"] == datetime(2026, 5, 4, tzinfo=UTC)
        geocode.assert_not_called()

    def test_relative_detail_date_resolves_against_the_snapshot_capture_time(
        self, test_conn: psycopg.Connection
    ) -> None:
        url = "https://example.test/enrich-2"
        listing_id = _insert_listing(test_conn, source_listing_id="e-2", url=url)
        _insert_snapshot(
            test_conn,
            url=url,
            html="SNAP",
            content_hash="c" * 64,
            fetched_at=datetime(2026, 3, 10, 12, tzinfo=UTC),
        )
        parser = _StubParser({"SNAP": {"raw_posted_at": "어제", "bedrooms": 2}})

        with patch.object(pipeline, "_get_parser", return_value=parser):
            assert pipeline.enrich_existing(source_name=SOURCE_NAME) == 1

        posted = _listing(test_conn, listing_id)["posted_at_utc"]
        assert posted is not None
        assert posted.date() == datetime(2026, 3, 9, tzinfo=UTC).date(), (
            f"relative date resolved against wall clock, not capture time: {posted}"
        )

    def test_inactive_listing_is_repaired_without_reactivation(
        self, test_conn: psycopg.Connection
    ) -> None:
        url = "https://example.test/enrich-3"
        listing_id = _insert_listing(test_conn, source_listing_id="e-3", url=url, is_active=False)
        _insert_snapshot(
            test_conn, url=url, html="SNAP", content_hash="d" * 64, fetched_at=datetime.now(UTC)
        )
        parser = _StubParser({"SNAP": {"bedrooms": 2, "raw_posted_at": ""}})

        with patch.object(pipeline, "_get_parser", return_value=parser):
            pipeline.enrich_existing(source_name=SOURCE_NAME)

        row = _listing(test_conn, listing_id)
        assert row["bedrooms"] == 2
        assert row["is_active"] is False, "historical repair reactivated a dead listing"
        assert row["last_seen_at"] == datetime(2026, 1, 1, tzinfo=UTC), (
            "historical repair moved last_seen_at"
        )

    def test_null_parse_results_do_not_erase_known_values(
        self, test_conn: psycopg.Connection
    ) -> None:
        url = "https://example.test/enrich-4"
        listing_id = _insert_listing(
            test_conn, source_listing_id="e-4", url=url, bedrooms=3, size_sqft=1100
        )
        _insert_snapshot(
            test_conn, url=url, html="SNAP", content_hash="e" * 64, fetched_at=datetime.now(UTC)
        )
        parser = _StubParser(
            {
                "SNAP": {
                    "title_ko": "",
                    "bedrooms": None,
                    "bathrooms": 2,
                    "size_sqft": None,
                    "property_type_raw": None,
                    "raw_posted_at": "",
                }
            }
        )

        with patch.object(pipeline, "_get_parser", return_value=parser):
            pipeline.enrich_existing(source_name=SOURCE_NAME)

        row = _listing(test_conn, listing_id)
        assert row["bedrooms"] == 3
        assert row["size_sqft"] == 1100
        assert row["title_ko"] == "원본 제목"
        assert row["bathrooms"] == 2

    def test_enrichment_does_not_write_staging_rows(self, test_conn: psycopg.Connection) -> None:
        url = "https://example.test/enrich-5"
        _insert_listing(test_conn, source_listing_id="e-5", url=url)
        _insert_snapshot(
            test_conn, url=url, html="SNAP", content_hash="f" * 64, fetched_at=datetime.now(UTC)
        )
        parser = _StubParser({"SNAP": {"bedrooms": 2, "raw_posted_at": ""}})

        with (
            patch.object(pipeline, "_get_parser", return_value=parser),
            patch.object(pipeline, "insert_staging_row") as staging,
            patch.object(pipeline, "find_duplicates", MagicMock()) as dedup,
            patch.object(pipeline, "start_run", MagicMock()) as audit_run,
        ):
            pipeline.enrich_existing(source_name=SOURCE_NAME)

        staging.assert_not_called()
        dedup.assert_not_called()
        audit_run.assert_not_called()
        with test_conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM staging.listings_staging")
            assert cur.fetchone()[0] == 0

    def test_pagination_covers_more_listings_than_the_query_limit(
        self, test_conn: psycopg.Connection
    ) -> None:
        listing_ids = []
        for index in range(5):
            url = f"https://example.test/enrich-page-{index}"
            listing_ids.append(_insert_listing(test_conn, source_listing_id=f"p-{index}", url=url))
            _insert_snapshot(
                test_conn,
                url=url,
                html="SNAP",
                content_hash=f"{index}" * 64,
                fetched_at=datetime.now(UTC),
            )
        parser = _StubParser({"SNAP": {"bedrooms": 2, "raw_posted_at": ""}})

        with patch.object(pipeline, "_get_parser", return_value=parser):
            updated = pipeline.enrich_existing(source_name=SOURCE_NAME, limit=2)

        assert updated == 5
        with get_cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM public.listings WHERE bedrooms = 2 AND id = ANY(%s)",
                (listing_ids,),
            )
            assert cur.fetchone()["n"] == 5

    def test_source_filter_limits_the_repair(self, test_conn: psycopg.Connection) -> None:
        url = "https://example.test/enrich-6"
        listing_id = _insert_listing(test_conn, source_listing_id="e-6", url=url)
        _insert_snapshot(
            test_conn, url=url, html="SNAP", content_hash="9" * 64, fetched_at=datetime.now(UTC)
        )
        parser = _StubParser({"SNAP": {"bedrooms": 2, "raw_posted_at": ""}})

        with patch.object(pipeline, "_get_parser", return_value=parser):
            updated = pipeline.enrich_existing(source_name="gtksa")

        assert updated == 0
        assert _listing(test_conn, listing_id)["bedrooms"] is None
