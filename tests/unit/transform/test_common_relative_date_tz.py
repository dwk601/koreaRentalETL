"""Relative board dates must resolve against the local calendar day.

Commit e95ee95 (`fix: preserve staging geometry during load`) also switched
`parse_korean_date` from `datetime.now(UTC).date()` to `date.today()` so that
"오늘"/"어제" match the process's local calendar day. That hunk was unrelated to
the geometry fix and undocumented, so pin the behaviour here: at any real
instant, a UTC+14 and a UTC-11 zone cannot both share the UTC date, so these
assertions fail against the previous UTC-based implementation.
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from datetime import date, timedelta
from typing import TYPE_CHECKING

import pytest

from korean_rental_etl.transform.parsers._common import parse_korean_date

if TYPE_CHECKING:
    from collections.abc import Iterator


@contextmanager
def _local_timezone(tz: str) -> Iterator[None]:
    original = os.environ.get("TZ")
    os.environ["TZ"] = tz
    time.tzset()
    try:
        yield
    finally:
        if original is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original
        time.tzset()


@pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Midway", "Asia/Seoul", "UTC"])
@pytest.mark.parametrize("token", ["오늘", "today", "Today"])
def test_today_tracks_local_calendar_day(tz: str, token: str) -> None:
    with _local_timezone(tz):
        assert parse_korean_date(token) == date.today().isoformat()


@pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Midway"])
@pytest.mark.parametrize("token", ["어제", "yesterday"])
def test_yesterday_tracks_local_calendar_day(tz: str, token: str) -> None:
    with _local_timezone(tz):
        assert parse_korean_date(token) == (date.today() - timedelta(days=1)).isoformat()


def test_today_and_yesterday_stay_one_day_apart() -> None:
    """Both branches must use the same clock; a mixed UTC/local pair can skew by two days."""
    with _local_timezone("Pacific/Midway"):
        today = date.fromisoformat(parse_korean_date("오늘") or "")
        yesterday = date.fromisoformat(parse_korean_date("어제") or "")

    assert (today - yesterday) == timedelta(days=1)


def test_just_now_still_returns_a_utc_timestamp() -> None:
    """ "방금" keeps full UTC timestamp semantics; the fix only changed the date branches."""
    with _local_timezone("Pacific/Midway"):
        result = parse_korean_date("방금 전")

    assert result is not None
    assert result.endswith("+00:00")
