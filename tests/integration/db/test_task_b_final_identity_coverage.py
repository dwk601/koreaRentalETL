"""Per-source coverage for the snapshot identity used by raw selection.

The identity SQL collapses alias URLs of one listing so an older snapshot can
never win. The same SQL must not collapse *different* listings, or two rentals
would share one row's evidence.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from korean_rental_etl.extract.raw_writer import get_unparsed_pages

if TYPE_CHECKING:
    import psycopg

# (source_id, source_name, older alias, newer alias, unrelated listing)
SOURCE_CASES = [
    (
        1,
        "svkoreans",
        "https://svkoreans.com/rent_housing/9990201?page=2",
        "https://svkoreans.com/rent_housing/9990201",
        "https://svkoreans.com/rent_housing/9990202",
    ),
    (
        2,
        "gtksa",
        "https://gtksa.net/bbs/board.php?bo_table=rent&wr_id=93548&page=3",
        "https://gtksa.net/bbs/board.php?bo_table=rent&wr_id=93548",
        "https://gtksa.net/bbs/board.php?bo_table=rent&wr_id=93549",
    ),
    (
        3,
        "missyusa",
        "https://www.missyusa.com/board/view.asp?idx=55501&page=4",
        "https://www.missyusa.com/board/view.asp?idx=55501",
        "https://www.missyusa.com/board/view.asp?idx=55502",
    ),
    (
        4,
        "ktown_koreadaily",
        "https://ktown.koreadaily.com/board.php?data=abc123&page=2",
        "https://ktown.koreadaily.com/board.php?data=abc123",
        "https://ktown.koreadaily.com/board.php?data=abc124",
    ),
    (
        5,
        "radiokorea",
        "https://www.radiokorea.com/bulletin/bbs/board.php?wr_id=5077&page=2",
        "https://www.radiokorea.com/bulletin/bbs/board.php?wr_id=5077",
        "https://www.radiokorea.com/bulletin/bbs/board.php?wr_id=5078",
    ),
    (
        7,
        "illinoisksa",
        "https://illinoisksa.com/?mod=document&uid=13952&pageid=3",
        "https://illinoisksa.com/?mod=document&uid=13952",
        "https://illinoisksa.com/?mod=document&uid=13972",
    ),
]


def _insert(
    conn: psycopg.Connection, source_id: int, url: str, marker: str, fetched_at: datetime
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO raw.scraped_pages
                (source_id, url, html_content, content_hash, http_status, fetched_at)
            VALUES (%s, %s, %s, %s, 200, %s)
            """,
            (source_id, url, f"<html>{marker}</html>", marker.ljust(64, "0"), fetched_at),
        )
    conn.commit()


@pytest.mark.integration
@pytest.mark.parametrize(("source_id", "source_name", "older", "newer", "other"), SOURCE_CASES)
def test_identity_collapses_aliases_per_source(
    test_conn: psycopg.Connection,
    source_id: int,
    source_name: str,
    older: str,
    newer: str,
    other: str,
) -> None:
    now = datetime.now(UTC)
    _insert(test_conn, source_id, older, "old", now - timedelta(hours=3))
    _insert(test_conn, source_id, newer, "new", now)
    _insert(test_conn, source_id, other, "other", now - timedelta(hours=1))

    pages = get_unparsed_pages(source_id, limit=10)
    urls = {page["url"] for page in pages}

    assert older not in urls, f"{source_name}: stale alias snapshot stayed eligible"
    assert urls == {newer, other}, (
        f"{source_name}: expected the newest alias and the unrelated listing, got {urls}"
    )


@pytest.mark.integration
def test_unknown_source_falls_back_to_paging_insensitive_url(
    test_conn: psycopg.Connection,
) -> None:
    """hanintown has no id rule; only paging hints may be ignored."""
    now = datetime.now(UTC)
    _insert(
        test_conn,
        6,
        "https://hanintown.com/rent/view?no=7788&page=2",
        "old",
        now - timedelta(hours=2),
    )
    _insert(test_conn, 6, "https://hanintown.com/rent/view?no=7788", "new", now)
    _insert(
        test_conn, 6, "https://hanintown.com/rent/view?no=7789", "other", now - timedelta(hours=1)
    )

    urls = {page["url"] for page in get_unparsed_pages(6, limit=10)}

    assert urls == {
        "https://hanintown.com/rent/view?no=7788",
        "https://hanintown.com/rent/view?no=7789",
    }


@pytest.mark.integration
def test_identity_is_scoped_to_one_source(test_conn: psycopg.Connection) -> None:
    """The same numeric id on two boards must stay two listings."""
    now = datetime.now(UTC)
    _insert(test_conn, 2, "https://gtksa.net/bbs/board.php?wr_id=5077", "gtksa", now)
    _insert(test_conn, 5, "https://www.radiokorea.com/bulletin/bbs/board.php?wr_id=5077", "rk", now)

    assert len(get_unparsed_pages(2, limit=10)) == 1
    assert len(get_unparsed_pages(5, limit=10)) == 1


@pytest.mark.integration
def test_metadata_merge_never_erases_previously_captured_evidence(
    test_conn: psycopg.Connection,
) -> None:
    """A later list row with gaps must not blank out known list evidence."""
    from korean_rental_etl.extract.raw_writer import save

    url = "https://svkoreans.com/rent_housing/9990301"
    assert (
        save(
            1,
            url,
            "<html>same</html>",
            200,
            "[SJ]",
            {
                "post_date": "2026-09-01",
                "location": "San Jose",
                "category": "아파트",
                "price": "$1,200",
            },
        )
        is True
    )
    assert (
        save(
            1,
            url,
            "<html>same</html>",
            200,
            None,
            {"post_date": None, "location": None, "category": "하우스", "price": None},
        )
        is False
    ), "a metadata-only merge must not be counted as a new extraction"

    with test_conn.cursor() as cur:
        cur.execute(
            "SELECT list_meta, list_page_location FROM raw.scraped_pages WHERE url = %s", (url,)
        )
        meta, legacy_location = cur.fetchone()
        cur.execute("SELECT count(*) FROM raw.scraped_pages WHERE url = %s", (url,))
        assert cur.fetchone()[0] == 1

    assert meta["category"] == "하우스", "newer evidence must win"
    assert meta["post_date"] == "2026-09-01", "null in the newer row erased a captured date"
    assert meta["location"] == "San Jose"
    assert meta["price"] == "$1,200"
    assert legacy_location == "[SJ]"
