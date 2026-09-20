"""Task B evidence-precedence contracts for transform_row and the enrichment CLI.

These tests use the real normalizers/classifier so a precedence change shows up
as a value change rather than a mock call assertion.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from click.testing import CliRunner

from korean_rental_etl.cli.cli import main
from korean_rental_etl.transform.pipeline import transform_row

FETCHED_AT = datetime(2026, 5, 10, 12, tzinfo=UTC)


def _parsed(**extra: Any) -> dict[str, Any]:
    parsed: dict[str, Any] = {
        "title_ko": "제목",
        "body_ko": "본문",
        "raw_price": "",
        "raw_location": "본문에서 추정한 위치",
        "raw_posted_at": "",
        "contact_block": "",
        "source_listing_id": "42",
        "url": "https://example.test/42",
        "content_hash": "a" * 64,
    }
    parsed.update(extra)
    return parsed


def _raw_page(**extra: Any) -> dict[str, Any]:
    page: dict[str, Any] = {
        "html_content": "<html/>",
        "url": "https://example.test/42",
        "content_hash": "a" * 64,
        "list_page_location": None,
        "list_meta": None,
        "fetched_at": FETCHED_AT,
    }
    page.update(extra)
    return page


def _transform(parsed: dict[str, Any], raw_page: dict[str, Any]) -> dict[str, Any]:
    parser = MagicMock()
    parser.parse_detail.return_value = parsed
    with (
        patch("korean_rental_etl.transform.pipeline._get_parser", return_value=parser),
        patch("korean_rental_etl.transform.pipeline.geocode", return_value={}),
    ):
        row = transform_row("svkoreans", 1, raw_page)
    assert row is not None
    return row


class TestLocationPrecedence:
    def test_explicit_detail_label_wins(self) -> None:
        row = _transform(
            _parsed(explicit_raw_location="Irvine, CA"),
            _raw_page(list_meta={"location": "list location"}, list_page_location="[LA]"),
        )
        assert row["raw_location"] == "Irvine, CA"

    def test_list_metadata_beats_the_inferred_body_location(self) -> None:
        row = _transform(
            _parsed(),
            _raw_page(list_meta={"location": "North San Jose"}, list_page_location="[LA]"),
        )
        assert row["raw_location"] == "North San Jose"

    def test_legacy_list_page_location_is_used_for_old_snapshots(self) -> None:
        row = _transform(_parsed(), _raw_page(list_meta=None, list_page_location="[LA]"))
        assert row["raw_location"] == "[LA]", (
            "snapshots captured before list_meta existed must keep their location signal"
        )

    def test_blank_list_values_fall_through_to_the_body(self) -> None:
        row = _transform(
            _parsed(explicit_raw_location=None),
            _raw_page(list_meta={"location": None}, list_page_location=""),
        )
        assert row["raw_location"] == "본문에서 추정한 위치"


class TestPricePrecedence:
    def test_detail_price_beats_list_price(self) -> None:
        row = _transform(
            _parsed(raw_price="월세 $1,800"),
            _raw_page(list_meta={"price": "$3,300"}),
        )
        assert row["raw_price"] == "월세 $1,800"
        assert row["rent_monthly_usd"] == 1800

    def test_list_price_is_used_when_the_detail_page_has_none(self) -> None:
        row = _transform(_parsed(), _raw_page(list_meta={"price": "$3,300"}))
        assert row["raw_price"] == "$3,300"
        assert row["rent_monthly_usd"] == 3300

    def test_non_string_list_price_does_not_crash_the_row(self) -> None:
        row = _transform(_parsed(), _raw_page(list_meta={"price": 3300}))
        assert row["raw_price"] == "3300"


class TestDatePrecedenceAndReference:
    def test_detail_date_beats_list_date(self) -> None:
        row = _transform(
            _parsed(raw_posted_at="2026-05-09"),
            _raw_page(list_meta={"post_date": "2026-05-01"}),
        )
        assert row["posted_at_utc"] == datetime(2026, 5, 9, tzinfo=UTC)
        assert row["raw_posted_at"] == "2026-05-09"

    def test_list_date_is_used_when_the_detail_page_has_none(self) -> None:
        row = _transform(_parsed(), _raw_page(list_meta={"post_date": "2026-05-01"}))
        assert row["posted_at_utc"] == datetime(2026, 5, 1, tzinfo=UTC)
        assert row["raw_posted_at"] == "2026-05-01"

    def test_relative_date_uses_the_capture_time_not_the_wall_clock(self) -> None:
        row = _transform(_parsed(raw_posted_at="오늘"), _raw_page())
        assert row["posted_at_utc"] == FETCHED_AT

    def test_missing_capture_time_still_produces_a_row(self) -> None:
        row = _transform(_parsed(raw_posted_at="2026-05-09"), _raw_page(fetched_at=None))
        assert row["posted_at_utc"] == datetime(2026, 5, 9, tzinfo=UTC)


class TestDetailFieldTransport:
    def test_detail_fields_are_carried_into_the_staging_row(self) -> None:
        row = _transform(
            _parsed(bedrooms=2, bathrooms=1.5, size_sqft=900, property_type_raw="아파트"),
            _raw_page(),
        )
        assert (row["bedrooms"], row["bathrooms"], row["size_sqft"]) == (2, 1.5, 900)
        assert row["property_type_raw"] == "아파트"

    def test_absent_detail_fields_are_null_not_zero(self) -> None:
        row = _transform(_parsed(), _raw_page())
        for key in ("bedrooms", "bathrooms", "size_sqft", "property_type_raw"):
            assert row[key] is None, f"{key} should be NULL when the parser found nothing"

    def test_list_category_is_kept_as_the_raw_property_type(self) -> None:
        """The list category already drives classification; it must also persist."""
        row = _transform(_parsed(), _raw_page(list_meta={"category": "룸메"}))

        assert row["property_type_raw"] == "룸메", (
            "the source-provided category was used to classify but dropped from the row"
        )


class TestEnrichmentCli:
    def test_source_scoped_enrichment_is_forwarded(self) -> None:
        runner = CliRunner()
        with (
            patch("korean_rental_etl.transform.pipeline.enrich_existing", return_value=2) as enrich,
            patch("korean_rental_etl.transform.pipeline.run") as run,
        ):
            result = runner.invoke(
                main, ["transform", "--enrich-existing", "--source", "gtksa", "--limit", "25"]
            )

        assert result.exit_code == 0
        enrich.assert_called_once_with(source_name="gtksa", source_id=None, limit=25)
        run.assert_not_called()

    def test_enrichment_failure_exits_non_zero(self) -> None:
        runner = CliRunner()
        with patch(
            "korean_rental_etl.transform.pipeline.enrich_existing",
            side_effect=RuntimeError("boom"),
        ):
            result = runner.invoke(main, ["transform", "--enrich-existing"])

        assert result.exit_code == 1
        assert "boom" in result.output

    @pytest.mark.parametrize("args", [["transform"], ["transform", "--limit", "5"]])
    def test_plain_transform_still_requires_a_target(self, args: list[str]) -> None:
        runner = CliRunner()
        with patch("korean_rental_etl.transform.pipeline.run") as run:
            result = runner.invoke(main, args)

        assert result.exit_code == 1
        run.assert_not_called()
