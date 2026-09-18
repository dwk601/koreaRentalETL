"""Every scraper must propagate list-page fetch failures.

The production image has no ``tests/`` directory, so the old fixture fallback
turned a blocked site into a silent zero-row success. A fetch failure must now
surface from ``crawl_list_pages`` so the run is recorded as failed.
"""

from __future__ import annotations

from typing import Any

import pytest

from korean_rental_etl.extract.base_scraper import BanDetectedError
from korean_rental_etl.extract.scrapers.gtksa import GtksaScraper
from korean_rental_etl.extract.scrapers.illinoisksa import IllinoisksaScraper
from korean_rental_etl.extract.scrapers.ktown_koreadaily import KtownKoreadailyScraper
from korean_rental_etl.extract.scrapers.missyusa import MissyusaScraper
from korean_rental_etl.extract.scrapers.radiokorea import RadiokoreaScraper
from korean_rental_etl.extract.scrapers.svkoreans import SvkoreansScraper

SCRAPER_CLASSES = [
    SvkoreansScraper,
    GtksaScraper,
    MissyusaScraper,
    KtownKoreadailyScraper,
    RadiokoreaScraper,
    IllinoisksaScraper,
]


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES, ids=lambda c: c.__name__)
def test_fetch_error_propagates(
    scraper_cls: type, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    scraper = scraper_cls(source_id=1, download_delay_sec=0.0)

    def _raise(*_: Any, **__: Any) -> Any:
        raise RuntimeError("network unreachable")

    monkeypatch.setattr(scraper, "fetch_page", _raise)
    # Even if a fixture directory exists in the checkout, it must not be used.
    with pytest.raises(RuntimeError, match="network unreachable"):
        list(scraper.crawl_list_pages())


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES, ids=lambda c: c.__name__)
def test_ban_propagates(scraper_cls: type, monkeypatch: pytest.MonkeyPatch) -> None:
    scraper = scraper_cls(source_id=1, download_delay_sec=0.0)

    def _ban(*_: Any, **__: Any) -> Any:
        raise BanDetectedError("Cloudflare challenge detected")

    monkeypatch.setattr(scraper, "fetch_page", _ban)
    with pytest.raises(BanDetectedError):
        list(scraper.crawl_list_pages())


@pytest.mark.parametrize("scraper_cls", SCRAPER_CLASSES, ids=lambda c: c.__name__)
def test_no_fixture_read_in_crawl_source(scraper_cls: type) -> None:
    """The fixture fallback is gone from the scraper source itself."""
    import inspect

    src = inspect.getsource(scraper_cls.crawl_list_pages)
    assert "_fixture_path" not in src
    assert "fixture fallback" not in src
