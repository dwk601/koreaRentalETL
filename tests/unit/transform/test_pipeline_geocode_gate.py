"""Geocoding is gated on a real city match (plan 2.3)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from korean_rental_etl.transform import pipeline
from korean_rental_etl.transform.pipeline import _PARSERS, transform_row


def _raw_page(url: str = "https://svkoreans.com/rent_housing/1") -> dict[str, Any]:
    return {"html_content": "<html></html>", "url": url, "content_hash": "c" * 64}


def _parser(raw_location: str) -> MagicMock:
    parser = MagicMock()
    parser.parse_detail.return_value = {
        "title_ko": "방 렌트",
        "body_ko": "본문",
        "raw_price": "$1,500",
        "raw_location": raw_location,
        "raw_posted_at": "2026-09-01",
        "contact_block": "213-555-1234",
        "source_listing_id": "1",
        "url": "https://svkoreans.com/rent_housing/1",
        "content_hash": "c" * 64,
    }
    return parser


def _transform(raw_location: str) -> tuple[dict[str, Any] | None, MagicMock]:
    with (
        patch.object(pipeline, "_get_parser", return_value=_parser(raw_location)),
        patch.object(pipeline, "geocode") as geocode,
    ):
        geocode.return_value = {"lat": 33.68, "lon": -117.82}
        row = transform_row("svkoreans", 1, _raw_page())
    return row, geocode


class TestGeocodeGate:
    def test_no_geocode_without_a_city_match(self) -> None:
        row, geocode = _transform("large room near campus")

        assert row is not None
        assert geocode.call_count == 0
        assert row["lat"] is None
        assert row["lon"] is None

    def test_geocodes_matched_city_only(self) -> None:
        row, geocode = _transform("Irvine 방")

        assert row is not None
        geocode.assert_called_once_with(address_raw="Irvine", city=None, country="US")
        assert (row["lat"], row["lon"]) == (33.68, -117.82)

    def test_korean_city_passes_country_kr(self) -> None:
        row, geocode = _transform("서울 강남구")

        assert row is not None
        geocode.assert_called_once_with(address_raw="서울", city=None, country="KR")

    def test_empty_location_is_not_geocoded(self) -> None:
        row, geocode = _transform("")

        assert row is not None
        assert geocode.call_count == 0

    def test_geocode_failure_is_non_fatal(self) -> None:
        with (
            patch.object(pipeline, "_get_parser", return_value=_parser("Irvine")),
            patch.object(pipeline, "geocode", side_effect=RuntimeError("nominatim down")),
        ):
            row = transform_row("svkoreans", 1, _raw_page())

        assert row is not None
        assert row["lat"] is None

    def test_pruned_keys_are_not_emitted(self) -> None:
        row, _ = _transform("Irvine")

        assert row is not None
        assert "duplicate_of" not in row
        assert "errors" not in row


class TestParserRegistry:
    def test_registry_is_shared_not_rebuilt_per_row(self) -> None:
        first = pipeline._get_parser("svkoreans")
        second = pipeline._get_parser("svkoreans")
        assert first is second
        assert first is _PARSERS["svkoreans"]

    @pytest.mark.parametrize(
        "name",
        ["svkoreans", "gtksa", "ktown_koreadaily", "missyusa", "radiokorea", "illinoisksa"],
    )
    def test_every_source_has_a_parser(self, name: str) -> None:
        assert pipeline._get_parser(name) is not None

    def test_unknown_source_has_no_parser(self) -> None:
        assert pipeline._get_parser("nope") is None
