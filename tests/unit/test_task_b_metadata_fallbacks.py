"""Focused tests for list metadata fallbacks in Task B transport paths."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

from korean_rental_etl.transform.pipeline import enrich_existing, transform_row


def _parsed(**extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "title_ko": "제목",
        "body_ko": "본문",
        "raw_price": "",
        "raw_location": "",
        "raw_posted_at": "",
        "contact_block": "",
        "source_listing_id": "42",
        "url": "https://example.test/42",
        "content_hash": "a" * 64,
    }
    result.update(extra)
    return result


def test_transform_persists_list_category_as_property_type_raw() -> None:
    parser = MagicMock()
    parser.parse_detail.return_value = _parsed()
    raw_page = {
        "html_content": "html",
        "url": "https://example.test/42",
        "list_meta": {"category": "룸메"},
        "fetched_at": datetime(2026, 5, 10, tzinfo=UTC),
    }
    with (
        patch("korean_rental_etl.transform.pipeline._get_parser", return_value=parser),
        patch("korean_rental_etl.transform.pipeline.geocode", return_value={}),
    ):
        row = transform_row("svkoreans", 1, raw_page)
    assert row is not None
    assert row["property_type_raw"] == "룸메"


def test_enrichment_uses_list_category_and_post_date_when_detail_is_missing() -> None:
    cursor = MagicMock()
    cursor.fetchall.side_effect = [
        [
            {
                "listing_id": 7,
                "source_name": "svkoreans",
                "url": "https://example.test/7",
                "html_content": "html",
                "fetched_at": datetime(2026, 5, 10, tzinfo=UTC),
                "list_meta": {"category": "콘도", "post_date": "2026-05-09"},
                "list_page_location": None,
            }
        ],
        [],
    ]
    cursor_cm = MagicMock()
    cursor_cm.__enter__.return_value = cursor
    cursor_cm.__exit__.return_value = False
    parser = MagicMock()
    parser.parse_detail.return_value = _parsed()
    with (
        patch("korean_rental_etl.transform.pipeline.get_cursor", return_value=cursor_cm),
        patch("korean_rental_etl.transform.pipeline._get_parser", return_value=parser),
    ):
        assert enrich_existing(source_name="svkoreans", limit=1) == 1
    update_calls = [
        call for call in cursor.execute.call_args_list if "UPDATE public.listings" in call.args[0]
    ]
    assert len(update_calls) == 1
    update_sql, params = update_calls[0].args
    assert "property_type_raw" in update_sql
    assert "posted_at_utc" in update_sql
    assert "콘도" in params
    assert datetime(2026, 5, 9, tzinfo=UTC) in params
