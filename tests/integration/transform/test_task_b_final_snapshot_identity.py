"""Final Task B regressions for identity-wide snapshot freshness."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

from korean_rental_etl.db.connection import get_cursor
from korean_rental_etl.extract.raw_writer import get_unparsed_pages, save
from korean_rental_etl.transform import pipeline

if TYPE_CHECKING:
    import psycopg

SOURCE_ID = 1
BASE = "https://svkoreans.com/rent_housing/9990201"


def _raw(
    conn: psycopg.Connection,
    url: str,
    html: str,
    fetched_at: datetime,
    content_hash: str,
    source_id: int = SOURCE_ID,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO raw.scraped_pages
                (source_id, url, html_content, content_hash, http_status, fetched_at)
            VALUES (%s, %s, %s, %s, 200, %s)
            """,
            (source_id, url, html, content_hash, fetched_at),
        )
    conn.commit()


def test_staged_newer_alias_does_not_return_older_snapshot(
    test_conn: psycopg.Connection,
) -> None:
    now = datetime.now(UTC)
    _raw(test_conn, f"{BASE}?page=1", "OLD", now - timedelta(hours=1), "a" * 64)
    _raw(test_conn, f"{BASE}?pageid=2&uid=9990201", "NEW", now, "b" * 64)
    with test_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO staging.listings_staging
                (source_id, source_listing_id, url, content_hash, title_ko, parsed_at)
            VALUES (%s, '9990201', %s, %s, '새 제목', %s)
            """,
            (SOURCE_ID, f"{BASE}?pageid=2&uid=9990201", "b" * 64, now + timedelta(seconds=1)),
        )
    test_conn.commit()

    assert get_unparsed_pages(SOURCE_ID, limit=20) == []


def test_enrichment_uses_newest_alias_for_original_public_url(
    test_conn: psycopg.Connection,
) -> None:
    now = datetime.now(UTC)
    with test_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO public.listings
                (source_id, source_listing_id, url, title_ko, bedrooms, posted_at_utc, is_active)
            VALUES (%s, '9990201', %s, 'stored title', 3, '2026-09-01', FALSE)
            RETURNING id
            """,
            (SOURCE_ID, f"{BASE}?page=1"),
        )
        listing_id = cur.fetchone()[0]
    test_conn.commit()
    _raw(test_conn, f"{BASE}?page=1", "OLD", now - timedelta(hours=1), "c" * 64)
    _raw(test_conn, f"{BASE}?page=2", "NEW", now, "d" * 64)

    class Parser:
        def parse_detail(self, html: str, url: str) -> dict[str, Any]:
            assert html == "NEW"
            return {
                "title_ko": "new title",
                "bedrooms": 4,
                "bathrooms": 2,
                "raw_posted_at": "2026-09-02",
            }

    with patch.object(pipeline, "_get_parser", return_value=Parser()):
        assert pipeline.enrich_existing(source_name="svkoreans") == 1

    with get_cursor() as cur:
        cur.execute(
            "SELECT title_ko, bedrooms, posted_at_utc, is_active FROM public.listings WHERE id = %s",
            (listing_id,),
        )
        row = cur.fetchone()
        assert (row["title_ko"], row["bedrooms"], row["posted_at_utc"], row["is_active"]) == (
            "new title",
            4,
            datetime(2026, 9, 2, tzinfo=UTC),
            False,
        )


def test_metadata_only_conflict_is_consumable_after_existing_snapshot(
    test_conn: psycopg.Connection,
) -> None:
    url = "https://svkoreans.com/rent_housing/9990303?page=1"
    assert save(SOURCE_ID, url, "same html", list_page_location=None, list_meta=None)
    with test_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO staging.listings_staging
                (source_id, source_listing_id, url, content_hash, title_ko, parsed_at)
            VALUES (%s, '9990303', %s, %s, 'old', NOW())
            """,
            (SOURCE_ID, url, __import__("hashlib").sha256(b"same html").hexdigest()),
        )
    test_conn.commit()
    assert (
        save(
            SOURCE_ID,
            url,
            "same html",
            list_page_location="[LA]",
            list_meta={
                "post_date": "2026-09-03",
                "location": "Los Angeles",
                "category": "apartment",
            },
        )
        is False
    )

    pages = get_unparsed_pages(SOURCE_ID, limit=20)
    matching = [page for page in pages if page["url"] == url]
    assert len(matching) == 1
    assert matching[0]["list_meta"]["category"] == "apartment"
    assert matching[0]["list_page_location"] == "[LA]"


def test_illinois_uid_identity_ignores_pageid_and_query_order(
    test_conn: psycopg.Connection,
) -> None:
    with test_conn.cursor() as cur:
        cur.execute("SELECT id FROM public.sources WHERE name = 'illinoisksa'")
        illinois_id = cur.fetchone()[0]
    now = datetime.now(UTC)
    base = "https://illinoisksa.org/housing/"
    old_url = f"{base}?pageid=1&mod=document&uid=9990404"
    new_url = f"{base}?uid=9990404&mod=document&pageid=2"
    _raw(test_conn, old_url, "OLD-IL", now - timedelta(hours=1), "e" * 64, illinois_id)
    _raw(test_conn, new_url, "NEW-IL", now, "f" * 64, illinois_id)

    first = get_unparsed_pages(illinois_id, limit=20)
    assert [page["url"] for page in first] == [new_url]
    with test_conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO staging.listings_staging
                (source_id, source_listing_id, url, content_hash, title_ko, parsed_at)
            VALUES (%s, '9990404', %s, %s, '새 Illinois', %s)
            """,
            (illinois_id, new_url, "f" * 64, now + timedelta(seconds=1)),
        )
    test_conn.commit()
    assert get_unparsed_pages(illinois_id, limit=20) == []
