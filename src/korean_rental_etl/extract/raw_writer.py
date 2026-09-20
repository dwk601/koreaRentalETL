"""Raw HTML writer - persists fetched HTML idempotently."""

from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime
from typing import Any

from psycopg.types.json import Jsonb

from korean_rental_etl.db.connection import get_cursor

logger = logging.getLogger(__name__)


def snapshot_identity_sql(source: str, url: str) -> str:
    """Return SQL for a source listing identity, with a URL fallback.

    Each source parser has a stable identifier in its detail URL.  Query
    parameters are intentionally not sorted or broadly discarded in the
    fallback: for an unknown source, only paging hints are removed.
    """
    fallback = (
        "regexp_replace("
        "regexp_replace("
        "regexp_replace("
        f"{url}, '([?&])(page|pageid)=[^&]*(&|$)', '\\1', 'gi'"
        "), '\\?&', '?', 'g'"
        "), '[?&]$', '')"
    )
    return f"""CASE
        WHEN {source} = 'svkoreans' AND {url} ~ '/rent_housing/[0-9]+'
            THEN {source} || ':' || regexp_replace({url}, '.*\\/rent_housing\\/([0-9]+).*', '\\1')
        WHEN {source} IN ('gtksa', 'radiokorea') AND {url} ~ '[?&]wr_id=[^&#]+'
            THEN {source} || ':' || regexp_replace({url}, '.*[?&]wr_id=([^&#]+).*', '\\1')
        WHEN {source} = 'missyusa' AND {url} ~ '[?&]idx=[^&#]+'
            THEN {source} || ':' || regexp_replace({url}, '.*[?&]idx=([^&#]+).*', '\\1')
        WHEN {source} = 'ktown_koreadaily' AND {url} ~ '[?&]data=[^&#]+'
            THEN {source} || ':' || regexp_replace({url}, '.*[?&]data=([^&#]+).*', '\\1')
        WHEN {source} = 'illinoisksa' AND {url} ~ '[?&]uid=[^&#]+'
            THEN {source} || ':' || regexp_replace({url}, '.*[?&]uid=([^&#]+).*', '\\1')
        ELSE {source} || ':url:' || {fallback}
    END"""


def _json_list_meta(metadata: dict[str, Any] | None) -> dict[str, Any] | None:
    """Keep the list evidence small and JSON serializable in raw snapshots."""
    if metadata is None:
        return None
    result: dict[str, Any] = {}
    for key in ("post_date", "location", "category", "price"):
        value = metadata.get(key)
        if key == "post_date" and isinstance(value, (date, datetime)):
            value = value.isoformat()
        result[key] = value
    return result


def compute_content_hash(html: str) -> str:
    """Compute SHA-256 hash of HTML content.

    Args:
        html: Raw HTML string.

    Returns:
        Hex digest of SHA-256 hash.
    """
    return hashlib.sha256(html.encode("utf-8")).hexdigest()


def save(
    source_id: int,
    url: str,
    html: str,
    http_status: int | None = None,
    list_page_location: str | None = None,
    list_meta: dict[str, Any] | None = None,
) -> bool:
    """Save raw HTML to raw.scraped_pages.

    Uses ON CONFLICT (source_id, url, content_hash) DO NOTHING for idempotency.

    Args:
        source_id: ID of the source from public.sources.
        url: URL that was fetched.
        html: Raw HTML content.
        http_status: HTTP status code of the response.
        list_page_location: Location signal from list page (e.g., '[LA]').
        list_meta: Metadata captured from the list row. ``post_date`` is stored
            as an ISO string so raw snapshots remain JSON serializable.

    Returns:
        True if a new row was inserted, False if it already existed (duplicate).
    """
    content_hash = compute_content_hash(html)

    with get_cursor() as cur:
        cur.execute(
            """
            INSERT INTO raw.scraped_pages AS existing
            (source_id, url, html_content, content_hash, http_status, list_meta, list_page_location)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (source_id, url, content_hash) DO UPDATE SET
                list_meta = COALESCE(existing.list_meta, '{}'::jsonb)
                    || jsonb_strip_nulls(COALESCE(EXCLUDED.list_meta, '{}'::jsonb)),
                list_page_location = COALESCE(
                    EXCLUDED.list_page_location, existing.list_page_location
                ),
                fetched_at = NOW()
            WHERE EXCLUDED.list_meta IS NOT NULL
               OR EXCLUDED.list_page_location IS NOT NULL
            RETURNING id, (xmax = 0) AS inserted
            """,
            (
                source_id,
                url,
                html,
                content_hash,
                http_status,
                Jsonb(_json_list_meta(list_meta)) if list_meta is not None else None,
                list_page_location,
            ),
        )
        result = cur.fetchone()
        if result is None:
            inserted = False
        elif isinstance(result, dict):
            inserted = bool(result.get("inserted", True))
        else:
            inserted = True

    if inserted:
        logger.debug(
            "Saved new page: source_id=%d url=%s hash=%s", source_id, url, content_hash[:12]
        )
    else:
        logger.debug(
            "Page already exists: source_id=%d url=%s hash=%s", source_id, url, content_hash[:12]
        )

    return inserted


def get_unparsed_pages(source_id: int, limit: int = 100) -> list[dict[str, object]]:
    """Get raw pages that haven't been parsed yet.

    A page is considered unparsed if its content_hash doesn't appear
    in staging.listings_staging for the same source.

    Args:
        source_id: Source ID to filter by.
        limit: Maximum number of pages to return.

    Returns:
        List of dicts with page data.
    """
    identity = snapshot_identity_sql("s.name", "rp.url")
    newer_identity = snapshot_identity_sql("s.name", "newer.url")
    staged_identity = snapshot_identity_sql("s.name", "ls.url")
    with get_cursor() as cur:
        cur.execute(
            f"""
            SELECT rp.id, rp.source_id, rp.url, rp.html_content, rp.content_hash,
                   rp.list_page_location, rp.list_meta, rp.fetched_at
            FROM raw.scraped_pages rp
            JOIN public.sources s ON s.id = rp.source_id
            WHERE rp.source_id = %s
              AND NOT EXISTS (
                  SELECT 1
                  FROM raw.scraped_pages newer
                  WHERE newer.source_id = rp.source_id
                    AND {newer_identity} = {identity}
                    AND (newer.fetched_at, newer.id) > (rp.fetched_at, rp.id)
              )
              AND NOT EXISTS (
                  SELECT 1 FROM staging.listings_staging ls
                  WHERE ls.source_id = rp.source_id
                    AND {staged_identity} = {identity}
                    AND ls.parsed_at >= rp.fetched_at
              )
            ORDER BY rp.fetched_at DESC, rp.id DESC
            LIMIT %s
            """,
            (source_id, limit),
        )
        return cur.fetchall()  # type: ignore[return-value]
