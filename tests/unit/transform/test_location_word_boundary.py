"""Word-boundary city/state matching and the city_matched geocode gate."""

from __future__ import annotations

import pytest

from korean_rental_etl.transform.normalizers.location import normalize_location


class TestCityWordBoundary:
    @pytest.mark.parametrize(
        "raw",
        [
            "large room for rent",
            "flat rate utilities",
            "Atlantic City",
            "playa",
        ],
    )
    def test_substring_no_longer_matches_a_city(self, raw: str) -> None:
        result = normalize_location(raw)
        assert result["city_matched"] is False
        # Falls back to the truncated raw text, which must not be treated as a city.
        assert result["address_raw"] == raw

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("LA", "La"),
            ("la, ca", "La"),
            ("[LA] 방 렌트", "La"),
            ("Los Angeles, CA", "Los Angeles"),
            ("Irvine", "Irvine"),
            ("sunnyvale 렌트", "Sunnyvale"),
            # NOTE: multi-match inputs such as "Flushing, NY" are order-dependent
            # because US_CITIES is a set; only single-match inputs are asserted.
            ("Flushing", "Flushing"),
        ],
    )
    def test_real_city_matches_case_insensitively(self, raw: str, expected: str) -> None:
        result = normalize_location(raw)
        assert result["city"] == expected
        assert result["city_matched"] is True

    def test_korean_city_name_matches_without_word_boundary(self) -> None:
        result = normalize_location("뉴욕 퀸즈 렌트")
        assert result["city_matched"] is True
        assert result["city"] in ("뉴욕", "퀸즈")

    def test_korean_domestic_city_sets_country_kr(self) -> None:
        result = normalize_location("서울 강남구")
        assert result["city"] == "서울"
        assert result["country"] == "KR"
        assert result["state_or_province"] is None
        assert result["city_matched"] is True

    def test_empty_input(self) -> None:
        result = normalize_location("")
        assert result["city"] is None
        assert result["country"] is None
        assert result["city_matched"] is False

    def test_unmatched_text_is_truncated_and_flagged(self) -> None:
        raw = "x" * 80
        result = normalize_location(raw)
        assert result["city_matched"] is False
        assert result["city"] == "x" * 50 + "..."


class TestStateWordBoundary:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Chicago, IL", "IL"),
            ("Illinois housing", "IL"),
            ("Dallas TX", "TX"),
            ("california", "CA"),
        ],
    )
    def test_state_matches(self, raw: str, expected: str) -> None:
        assert normalize_location(raw)["state_or_province"] == expected

    @pytest.mark.parametrize("raw", ["filbert street", "canyon road", "granny flat"])
    def test_state_abbreviation_not_matched_inside_word(self, raw: str) -> None:
        assert normalize_location(raw)["state_or_province"] is None
