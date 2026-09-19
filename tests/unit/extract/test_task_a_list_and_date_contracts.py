"""Task A regressions for list-stage metadata and shared date parsing.

Evidence: the GTKSA rent board list is a `table > tbody > tr` grid whose notice
rows carry `td.td_num2 strong.notice_icon`, whose category lives in
`a.bo_cate_link`, and whose same-day rows show a clock time instead of a date.
The detail page metadata block renders the post date as `YY-MM-DD HH:MM`.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from korean_rental_etl.extract.date_utils import parse_korean_date
from korean_rental_etl.extract.scrapers.gtksa import GtksaScraper

if TYPE_CHECKING:
    import pytest

FIXTURES = Path(__file__).parents[2] / "fixtures" / "html"


def _gtksa_with_fixture(monkeypatch: pytest.MonkeyPatch, fixture_name: str) -> GtksaScraper:
    scraper = GtksaScraper(source_id=2)
    scraper.max_pages = 1
    html = (FIXTURES / "gtksa" / fixture_name).read_text()
    monkeypatch.setattr(scraper, "fetch_page", lambda url, **kwargs: scraper.parse_html(html))
    return scraper


class TestGtksaListRows:
    def test_notice_rows_are_not_emitted_as_listings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Board announcements are not rentals and must never reach the pipeline."""
        listings = list(
            _gtksa_with_fixture(monkeypatch, "list_page_notices.html").crawl_list_pages()
        )

        ids = [item["source_listing_id"] for item in listings]
        assert "92092" not in ids, "notice row (렌트 게시판 이용 안내) leaked into listings"
        assert "91273" not in ids, "notice row (사기 피해 주의 공지) leaked into listings"
        assert ids == ["93548", "93547", "93546"]
        assert all("공지" not in item["title"] for item in listings)

    def test_each_row_is_emitted_once_with_its_board_category(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The table path and the legacy div path must not both fire on one page."""
        listings = list(
            _gtksa_with_fixture(monkeypatch, "list_page_notices.html").crawl_list_pages()
        )

        ids = [item["source_listing_id"] for item in listings]
        assert len(ids) == len(set(ids)), f"duplicate rows emitted: {ids}"
        assert {item["source_listing_id"]: item.get("category") for item in listings} == {
            "93548": "룸메",
            "93547": "아파트",
            "93546": "하우스",
        }
        # The category anchor sits next to the title link; it must not be glued
        # onto the title.
        titles = {item["source_listing_id"]: item["title"] for item in listings}
        assert titles["93548"] == "둘루스 Hmart에서 가까운거리에있는 싱글하우스"
        assert not titles["93546"].startswith("하우스")

    def test_legacy_div_list_shape_still_parses(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The committed div.bo_tit fixture must keep working after the table rewrite."""
        listings = list(_gtksa_with_fixture(monkeypatch, "list_page_1.html").crawl_list_pages())

        assert len(listings) >= 3
        ids = [item["source_listing_id"] for item in listings]
        assert len(ids) == len(set(ids)), f"duplicate rows emitted: {ids}"
        assert all(item["source_listing_id"].isdigit() for item in listings)

    def test_same_day_time_cell_is_read_as_today(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """GTKSA shows `18:41` instead of a date for same-day rows."""
        listings = list(
            _gtksa_with_fixture(monkeypatch, "list_page_notices.html").crawl_list_pages()
        )
        by_id: dict[str, Any] = {item["source_listing_id"]: item for item in listings}

        assert by_id["93548"]["post_date"] == date.today()
        assert by_id["93546"]["post_date"] is not None
        assert by_id["93546"]["post_date"].month == 8


class TestDashedDateDisambiguation:
    def test_mm_dd_yy_is_not_reinterpreted_as_yy_mm_dd(self) -> None:
        """A MM-DD-YY list date whose day is <= 12 must stay in the current era.

        Reading `01-02-26` as 2001-02-26 pushes a fresh listing outside the
        30-day extraction cutoff, silently dropping it.
        """
        assert parse_korean_date("01-02-26", today=date(2026, 1, 3)) == date(2026, 1, 2)
        assert parse_korean_date("05-20-26", today=date(2026, 5, 21)) == date(2026, 5, 20)
        assert parse_korean_date("12-31-25", today=date(2026, 1, 3)) == date(2025, 12, 31)

    def test_detail_metadata_yy_mm_dd_with_time_parses(self) -> None:
        """GTKSA detail metadata renders `26-09-19 18:41`."""
        assert parse_korean_date("26-09-19 18:41") == date(2026, 9, 19)
        assert parse_korean_date("26-09-19") == date(2026, 9, 19)

    def test_time_only_value_means_today(self) -> None:
        assert parse_korean_date("18:41", today=date(2026, 9, 19)) == date(2026, 9, 19)
