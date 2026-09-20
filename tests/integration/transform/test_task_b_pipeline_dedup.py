"""Task B integration coverage for the transform run over real raw snapshots."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest

from korean_rental_etl.transform import pipeline

if TYPE_CHECKING:
    import psycopg

SOURCE_ID = 1
SOURCE_NAME = "svkoreans"


class _MarkerParser:
    """Parses the `<listing_id>|<hash>` marker written into each fixture snapshot."""

    def parse_detail(self, html: str, url: str) -> dict[str, Any]:
        listing_id, content_hash = html.split("|")
        return {
            "title_ko": f"제목 {content_hash[:4]}",
            "body_ko": "본문",
            "raw_price": "$1,500",
            "raw_location": "Irvine",
            "raw_posted_at": "2026-05-01",
            "contact_block": "",
            "source_listing_id": listing_id,
            "url": url,
            "content_hash": content_hash,
            "bedrooms": 2,
            "bathrooms": 1,
            "size_sqft": 800,
            "property_type_raw": "아파트",
        }


def _snapshot(
    conn: psycopg.Connection,
    *,
    url: str,
    listing_id: str,
    content_hash: str,
    fetched_at: datetime,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO raw.scraped_pages
                (source_id, url, html_content, content_hash, http_status, fetched_at)
            VALUES (%s, %s, %s, %s, 200, %s)
            """,
            (SOURCE_ID, url, f"{listing_id}|{content_hash}", content_hash, fetched_at),
        )
    conn.commit()


def _staging(conn: psycopg.Connection) -> list[tuple[Any, ...]]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT source_listing_id, url, content_hash, title_ko, bedrooms, size_sqft
            FROM staging.listings_staging ORDER BY source_listing_id
            """
        )
        return cur.fetchall()


@pytest.mark.integration
class TestTransformRunOverSnapshots:
    def test_alias_urls_for_one_listing_produce_a_single_staging_row(
        self, test_conn: psycopg.Connection
    ) -> None:
        now = datetime.now(UTC)
        _snapshot(
            test_conn,
            url="https://example.test/view/7?ref=list",
            listing_id="7",
            content_hash="a" * 64,
            fetched_at=now - timedelta(hours=1),
        )
        _snapshot(
            test_conn,
            url="https://example.test/view/7",
            listing_id="7",
            content_hash="b" * 64,
            fetched_at=now,
        )

        with (
            patch.object(pipeline, "_get_parser", return_value=_MarkerParser()),
            patch.object(pipeline, "geocode", return_value={}),
        ):
            parsed, failed = pipeline.run(source_name=SOURCE_NAME, limit=50)

        rows = _staging(test_conn)
        assert len(rows) == 1, f"alias URLs produced {len(rows)} staging rows: {rows}"
        assert rows[0][2] == "b" * 64, "the older snapshot overwrote the newest content"
        assert (parsed, failed) == (1, 0)

    def test_detail_fields_reach_staging_through_the_run(
        self, test_conn: psycopg.Connection
    ) -> None:
        _snapshot(
            test_conn,
            url="https://example.test/view/8",
            listing_id="8",
            content_hash="c" * 64,
            fetched_at=datetime.now(UTC),
        )

        with (
            patch.object(pipeline, "_get_parser", return_value=_MarkerParser()),
            patch.object(pipeline, "geocode", return_value={}),
        ):
            pipeline.run(source_name=SOURCE_NAME, limit=50)

        rows = _staging(test_conn)
        assert len(rows) == 1
        assert rows[0][4] == 2
        assert rows[0][5] == 800

    def test_limit_bounds_the_snapshots_processed_per_invocation(
        self, test_conn: psycopg.Connection
    ) -> None:
        now = datetime.now(UTC)
        for index in range(5):
            _snapshot(
                test_conn,
                url=f"https://example.test/view/1{index}",
                listing_id=f"1{index}",
                content_hash=f"{index}" * 64,
                fetched_at=now - timedelta(minutes=index),
            )

        with (
            patch.object(pipeline, "_get_parser", return_value=_MarkerParser()),
            patch.object(pipeline, "geocode", return_value={}),
        ):
            parsed, _ = pipeline.run(source_name=SOURCE_NAME, limit=2)

        assert parsed == 2
        assert len(_staging(test_conn)) == 2

    def test_already_staged_snapshots_are_not_reprocessed(
        self, test_conn: psycopg.Connection
    ) -> None:
        _snapshot(
            test_conn,
            url="https://example.test/view/9",
            listing_id="9",
            content_hash="d" * 64,
            fetched_at=datetime.now(UTC),
        )
        with (
            patch.object(pipeline, "_get_parser", return_value=_MarkerParser()),
            patch.object(pipeline, "geocode", return_value={}),
        ):
            pipeline.run(source_name=SOURCE_NAME, limit=50)
            parsed, _ = pipeline.run(source_name=SOURCE_NAME, limit=50)

        assert parsed == 0
        assert len(_staging(test_conn)) == 1
