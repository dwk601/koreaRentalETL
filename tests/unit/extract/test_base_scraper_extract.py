"""Tests for BaseScraper.extract() failure handling and last_seen_at refresh.

Covers the behaviour changed when the nested detail retry was removed:
a failed detail fetch must be counted, must not be marked seen, and must not
abort the source; a ban must abort it. Also covers the single bulk
``last_seen_at`` refresh for every in-cutoff list row.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from korean_rental_etl.extract.base_scraper import BanDetectedError, BaseScraper


class _Scraper(BaseScraper):
    source_name = "test"

    def __init__(self, listings: list[dict[str, Any]], **kwargs: Any) -> None:
        super().__init__(source_id=7, download_delay_sec=0.0, **kwargs)
        self._listings = listings
        self.detail_calls: list[str] = []
        self.detail_error: Exception | None = None

    def crawl_list_pages(self):
        return iter(self._listings)

    def fetch_detail(self, url: str) -> dict[str, Any]:
        self.detail_calls.append(url)
        if self.detail_error is not None:
            raise self.detail_error
        return {"html": f"<html>{url}</html>", "status": 200, "url": url}


def _listing(url: str, days_old: int = 1) -> dict[str, Any]:
    return {
        "url": url,
        "source_listing_id": url.rsplit("/", 1)[-1],
        "title": "t",
        "post_date": date.today() - timedelta(days=days_old),
    }


class _Harness:
    """Patches every side-effecting collaborator used by extract()."""

    def __init__(self, seen: Any = False) -> None:
        self.seen = seen
        self.cursor = MagicMock()

    def __enter__(self) -> _Harness:
        cursor_cm = MagicMock()
        cursor_cm.__enter__ = MagicMock(return_value=self.cursor)
        cursor_cm.__exit__ = MagicMock(return_value=None)
        self._patches = [
            patch("korean_rental_etl.load.audit.start_run", return_value=99),
            patch("korean_rental_etl.load.audit.finish_run"),
            patch("korean_rental_etl.transform.dedup.redis_layer.seen"),
            patch("korean_rental_etl.transform.dedup.redis_layer.mark"),
            patch("korean_rental_etl.extract.raw_writer.save", return_value=True),
            patch("korean_rental_etl.db.connection.get_cursor", return_value=cursor_cm),
        ]
        (
            self.start_run,
            self.finish_run,
            self.mock_seen,
            self.mark,
            self.save,
            self.get_cursor,
        ) = (p.start() for p in self._patches)
        if callable(self.seen):
            self.mock_seen.side_effect = self.seen
        else:
            self.mock_seen.return_value = self.seen
        return self

    def __exit__(self, *exc: Any) -> None:
        for p in reversed(self._patches):
            p.stop()


class TestDetailFailureIsolation:
    def test_failed_detail_is_counted_and_not_marked_seen(self) -> None:
        scraper = _Scraper([_listing("http://x/1"), _listing("http://x/2")])

        with _Harness() as h:
            # Only the first URL fails.
            calls: list[str] = []

            def fetch_detail(url: str) -> dict[str, Any]:
                calls.append(url)
                if url.endswith("/1"):
                    raise RuntimeError("404 dead detail page")
                return {"html": "<html>ok</html>", "status": 200, "url": url}

            scraper.fetch_detail = fetch_detail  # type: ignore[method-assign]

            extracted, skipped = scraper.extract()

            assert extracted == 1
            assert skipped == 0
            # The dead URL is NOT marked seen, so a later run can retry it.
            assert h.mark.call_args_list == [(("test", "http://x/2"),)]
            assert h.save.call_count == 1
            # rows_failed is reported on an otherwise successful run.
            kwargs = h.finish_run.call_args.kwargs
            assert kwargs["status"] == "success"
            assert kwargs["rows_failed"] == 1
            assert kwargs["rows_extracted"] == 1

    def test_failed_detail_is_fetched_once_no_nested_retry(self) -> None:
        scraper = _Scraper([_listing("http://x/1")])
        scraper.detail_error = RuntimeError("boom")

        with _Harness():
            scraper.extract()

        assert scraper.detail_calls == ["http://x/1"]

    def test_ban_aborts_source_and_records_failed_run(self) -> None:
        scraper = _Scraper([_listing("http://x/1"), _listing("http://x/2")])
        scraper.detail_error = BanDetectedError("HTTP 429 detected for test")

        with _Harness() as h, pytest.raises(BanDetectedError):
            scraper.extract()

        assert scraper.detail_calls == ["http://x/1"]
        kwargs = h.finish_run.call_args.kwargs
        assert kwargs["status"] == "failed"
        assert kwargs["rows_extracted"] == 0
        assert "429" in kwargs["error_message"]

    def test_list_fetch_error_propagates_as_failed_run(self) -> None:
        class Boom(_Scraper):
            def crawl_list_pages(self):
                raise RuntimeError("list page blocked")

        scraper = Boom([])

        with _Harness() as h, pytest.raises(RuntimeError, match="list page blocked"):
            scraper.extract()

        assert h.finish_run.call_args.kwargs["status"] == "failed"
        # A blocked list page must never look like an empty board.
        assert h.get_cursor.call_count == 0


class TestLastSeenRefresh:
    def test_refresh_covers_seen_and_new_urls_in_one_statement(self) -> None:
        scraper = _Scraper([_listing("http://x/1"), _listing("http://x/2")])

        # First URL already in Redis, second one new.
        def seen(_source: str, url: str) -> bool:
            return url.endswith("/1")

        with _Harness(seen=seen) as h:
            extracted, skipped = scraper.extract()

        assert (extracted, skipped) == (1, 1)
        assert h.cursor.execute.call_count == 1
        sql, params = h.cursor.execute.call_args.args
        assert "UPDATE public.listings" in sql
        assert "last_seen_at = NOW()" in sql
        assert params[0] == 7
        assert sorted(params[1]) == ["http://x/1", "http://x/2"]

    def test_stale_urls_are_not_refreshed(self) -> None:
        scraper = _Scraper([_listing("http://x/fresh", days_old=1), _listing("http://x/old", 400)])

        with _Harness() as h:
            scraper.extract()

        _sql, params = h.cursor.execute.call_args.args
        assert params[1] == ["http://x/fresh"]

    def test_no_statement_when_nothing_observed(self) -> None:
        scraper = _Scraper([])

        with _Harness() as h:
            assert scraper.extract() == (0, 0)

        assert h.get_cursor.call_count == 0

    def test_refresh_failure_does_not_fail_the_run(self) -> None:
        scraper = _Scraper([_listing("http://x/1")])

        with _Harness() as h:
            h.cursor.execute.side_effect = RuntimeError("db down")
            extracted, _skipped = scraper.extract()

        assert extracted == 1
        assert h.finish_run.call_args.kwargs["status"] == "success"
