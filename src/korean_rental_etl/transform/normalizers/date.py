"""Date normalizer - converts Korean date strings to ISO-8601 UTC."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)


def normalize_date(raw_date: str, reference: datetime | None = None) -> dict[str, Any]:
    """Normalize Korean date string into posted_at_utc.

    Handles patterns like:
        - 2024년 5월 1일
        - 오늘, 어제, 방금 전
        - 05-01, 2024-05-01
        - ~까지 (deadline, skip)

    Returns:
        Dict with posted_at_utc or None.
    """
    if not raw_date:
        return {"posted_at_utc": None}

    raw_date = raw_date.strip()
    if re.search(r"마감|마감일|deadline|available|availability|입주일", raw_date, re.IGNORECASE):
        return {"posted_at_utc": None}

    # Relative and yearless dates use the capture-time reference when supplied.
    now = reference or datetime.now(UTC)
    now = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    if raw_date in ("오늘", "today"):
        return {"posted_at_utc": now}
    if raw_date in ("어제", "yesterday"):
        return {"posted_at_utc": now - timedelta(days=1)}
    if "방금" in raw_date or "just now" in raw_date.lower():
        return {"posted_at_utc": now}

    # Handle Korean format: 2024년 5월 1일
    match = re.match(r"(\d{4})년\s*(\d{1,2})월\s*(\d{1,2})일", raw_date)
    if match:
        year, month, day = map(int, match.groups())
        try:
            return {"posted_at_utc": datetime(year, month, day, tzinfo=UTC)}
        except ValueError:
            logger.warning("Invalid Korean date: %s", raw_date)
            return {"posted_at_utc": None}

    # GTKSA detail metadata uses YY-MM-DD HH:MM without an offset.
    detail_match = re.match(r"(\d{2})-(\d{2})-(\d{2})(?:\s+(\d{2}:\d{2}))?$", raw_date)
    if detail_match:
        try:
            value = f"20{detail_match.group(1)}-{detail_match.group(2)}-{detail_match.group(3)}"
            if detail_match.group(4):
                value += f"T{detail_match.group(4)}"
            parsed = datetime.fromisoformat(value).replace(tzinfo=UTC)
            return {"posted_at_utc": parsed}
        except ValueError:
            return {"posted_at_utc": None}

    # ISO date/time, preserving an explicit offset and therefore the instant.
    iso_match = re.match(
        r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?))?",
        raw_date,
    )
    if iso_match:
        try:
            value = iso_match.group(1)
            if iso_match.group(2):
                value += "T" + iso_match.group(2).replace("Z", "+00:00")
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return {"posted_at_utc": parsed.astimezone(UTC)}
        except ValueError:
            return {"posted_at_utc": None}

    # Handle ISO date format: 2024-05-01
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", raw_date)
    if match:
        year, month, day = map(int, match.groups())
        try:
            return {"posted_at_utc": datetime(year, month, day, tzinfo=UTC)}
        except ValueError:
            return {"posted_at_utc": None}

    # Handle dot-separated datetime and two-digit year formats.
    for pattern in (r"(\d{4})\.(\d{2})\.(\d{2})\s+(\d{2}:\d{2})", r"(\d{2})\.(\d{2})\.(\d{2})"):
        match = re.match(pattern, raw_date)
        if match:
            try:
                if len(match.group(1)) == 4:
                    parsed = datetime.strptime(raw_date[:16], "%Y.%m.%d %H:%M").replace(tzinfo=UTC)
                else:
                    parsed = datetime(
                        2000 + int(match.group(3)),
                        int(match.group(1)),
                        int(match.group(2)),
                        tzinfo=UTC,
                    )
                return {"posted_at_utc": parsed}
            except ValueError:
                return {"posted_at_utc": None}

    # Handle short format: 05-01 (infer the most recent occurrence)
    match = re.match(r"(\d{2})-(\d{2})", raw_date)
    if match:
        month, day = map(int, match.groups())
        try:
            candidate = datetime(now.year, month, day, tzinfo=UTC)
            if candidate > now:
                candidate = candidate.replace(year=now.year - 1)
            return {"posted_at_utc": candidate}
        except ValueError:
            return {"posted_at_utc": None}

    # Handle MM/DD/YYYY
    match = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", raw_date)
    if match:
        month, day, year = map(int, match.groups())
        try:
            return {"posted_at_utc": datetime(year, month, day, tzinfo=UTC)}
        except ValueError:
            return {"posted_at_utc": None}

    return {"posted_at_utc": None}
