"""Focused Task B contract tests for detail transport and enrichment."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

from click.testing import CliRunner

from korean_rental_etl.api.server import (
    BadParameterError,
    _serialize_row,
    build_listings_query,
)
from korean_rental_etl.cli.cli import main
from korean_rental_etl.extract.base_scraper import BaseScraper
from korean_rental_etl.extract.raw_writer import save
from korean_rental_etl.transform.pipeline import transform_row


class _Scraper(BaseScraper):
    source_name = "test"

    def crawl_list_pages(self):
        return iter(())

    def fetch_detail(self, url: str):
        return {"html": "<html />", "status": 200, "url": url}


def _parser_result(**extra: object) -> dict[str, object]:
    result: dict[str, object] = {
        "title_ko": "제목",
        "body_ko": "본문",
        "raw_price": "",
        "raw_location": "body location",
        "raw_posted_at": "",
        "contact_block": "",
        "source_listing_id": "42",
        "url": "https://example.test/42",
        "content_hash": "a" * 64,
    }
    result.update(extra)
    return result


def test_extract_transports_resolved_list_metadata_as_jsonb() -> None:
    scraper = _Scraper(1, download_delay_sec=0)
    with (
        patch("korean_rental_etl.extract.raw_writer.save", return_value=True) as save_mock,
        patch("korean_rental_etl.load.audit.start_run", return_value=1),
        patch("korean_rental_etl.load.audit.finish_run"),
        patch("korean_rental_etl.transform.dedup.redis_layer.seen", return_value=False),
        patch("korean_rental_etl.transform.dedup.redis_layer.mark"),
    ):
        scraper.crawl_list_pages = lambda: iter(
            [
                {
                    "url": "https://example.test/42",
                    "source_listing_id": "42",
                    "post_date": date.today(),
                    "location": "Irvine",
                    "category": "apartment",
                    "price": "$2,000",
                }
            ]
        )
        scraper.extract()

    metadata = save_mock.call_args.kwargs["list_meta"]
    assert metadata == {
        "post_date": date.today().isoformat(),
        "location": "Irvine",
        "category": "apartment",
        "price": "$2,000",
    }


def test_raw_save_wraps_metadata_and_keeps_legacy_location() -> None:
    cursor = MagicMock()
    cursor.__enter__.return_value = cursor
    cursor.__exit__.return_value = False
    cursor.fetchone.return_value = {"id": 1}
    with patch("korean_rental_etl.extract.raw_writer.get_cursor", return_value=cursor):
        assert save(
            1,
            "https://example.test/1",
            "html",
            list_page_location="LA",
            list_meta={"post_date": datetime(2025, 1, 2, tzinfo=UTC), "location": "Irvine"},
        )
    params = cursor.execute.call_args.args[1]
    assert params[-1] == "LA"
    assert params[-2].obj["post_date"] == "2025-01-02T00:00:00+00:00"


def test_transform_precedence_and_capture_reference() -> None:
    raw_page = {
        "html_content": "html",
        "url": "https://example.test/42",
        "content_hash": "a" * 64,
        "list_page_location": "legacy",
        "list_meta": {"location": "list location", "price": "$1,500", "category": "condo"},
        "fetched_at": datetime(2025, 1, 2, 12, tzinfo=UTC),
    }
    parser = MagicMock()
    parser.parse_detail.return_value = _parser_result(
        explicit_raw_location="explicit location",
        raw_posted_at="오늘",
        bedrooms=2.0,
        bathrooms=1.5,
        size_sqft=900,
        property_type_raw="studio",
    )
    with (
        patch("korean_rental_etl.transform.pipeline._get_parser", return_value=parser),
        patch("korean_rental_etl.transform.pipeline.geocode", return_value={"lat": 1, "lon": 2}),
        patch("korean_rental_etl.transform.pipeline.classify", return_value="other") as classify,
        patch("korean_rental_etl.transform.pipeline.normalize_date") as normalize,
    ):
        normalize.return_value = {"posted_at_utc": datetime(2025, 1, 2, tzinfo=UTC)}
        row = transform_row("test", 1, raw_page)
    assert row is not None
    assert row["raw_location"] == "explicit location"
    assert row["raw_price"] == "$1,500"
    assert row["bedrooms"] == 2.0
    assert row["size_sqft"] == 900
    assert normalize.call_args.kwargs["reference"] == raw_page["fetched_at"]
    assert classify.call_args.kwargs["property_type_raw"] == "studio"


def test_api_serializes_numeric_detail_fields_and_nulls() -> None:
    row = _serialize_row(
        {
            "bedrooms": Decimal("2.0"),
            "bathrooms": None,
            "size_sqft": 900,
            "geo_lat": None,
            "geo_lon": None,
        }
    )
    assert row["bedrooms"] == 2.0
    assert row["bathrooms"] is None
    assert row["size_sqft"] == 900


def test_bedrooms_min_includes_zero_and_excludes_nulls() -> None:
    sql, values = build_listings_query({"bedrooms_min": "0"})
    assert "l.bedrooms IS NOT NULL" in sql
    assert values[0] == 0
    for raw in ("-1", "abc"):
        try:
            build_listings_query({"bedrooms_min": raw})
        except BadParameterError:
            pass
        else:
            raise AssertionError(raw)


def test_cli_enrichment_does_not_invoke_normal_transform() -> None:
    runner = CliRunner()
    with (
        patch("korean_rental_etl.transform.pipeline.enrich_existing", return_value=3) as enrich,
        patch("korean_rental_etl.transform.pipeline.run") as run,
    ):
        result = runner.invoke(main, ["transform", "--enrich-existing", "--limit", "10"])
    assert result.exit_code == 0
    assert "Enriched 3 listings" in result.output
    enrich.assert_called_once_with(source_name=None, source_id=None, limit=10)
    run.assert_not_called()
