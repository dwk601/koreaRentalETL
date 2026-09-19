"""geo_point must survive the staging -> public.listings hop.

Plan goal 4 keeps `public.listings.geo_point` and starts populating it from the
value staging already holds. `staging.listings_staging` stores the geometry in
`geo_point` only (migration 001 has no lat/lon columns), so `SELECT *` rows have
no `lat`/`lon` keys.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

from korean_rental_etl.load import upserter

# What psycopg returns for a GEOMETRY(Point, 4326) column without PostGIS adapters.
EWKB_POINT = "0101000020E61000000000000000605DC03D0AD7A3F0114140"


def _cm(value: MagicMock) -> MagicMock:
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=value)
    cm.__exit__ = MagicMock(return_value=None)
    return cm


def _staging_row() -> dict[str, Any]:
    """A row shaped exactly like `SELECT * FROM staging.listings_staging`."""
    return {
        "id": 1,
        "source_id": 1,
        "source_listing_id": "123",
        "url": "https://example.com/123",
        "content_hash": "a" * 64,
        "title_ko": "제목",
        "body_ko": "본문",
        "raw_price": "$1,500",
        "raw_location": "Irvine",
        "raw_posted_at": "2026-09-01",
        "contact_block": "213-555-1234",
        "rent_monthly_usd": 1500,
        "deposit_usd": None,
        "lease_type": "monthly",
        "currency_raw": "USD",
        "price_raw_ko": None,
        "posted_at_utc": None,
        "city": "Irvine",
        "state_or_province": "CA",
        "country": "US",
        "address_raw": "Irvine",
        "phone": "213-555-1234",
        "kakao_id": None,
        "email": None,
        "category": "apartment",
        "geo_point": EWKB_POINT,
        "is_duplicate": False,
        "canonical_id": None,
        "parsed_at": None,
        "loaded_at": None,
    }


def test_staging_geo_point_reaches_listings() -> None:
    """WORKER-BUG: geo_point is read from row['lat']/row['lon'], which staging rows never have."""
    select_cursor = MagicMock()
    select_cursor.fetchall.side_effect = [[_staging_row()], []]
    select_calls: list[str] = []
    select_cursor.execute.side_effect = lambda sql, params=(): select_calls.append(sql)

    insert_cursor = MagicMock()
    insert_cursor.fetchone.return_value = {"id": 5}
    conn = MagicMock()
    conn.cursor.return_value = _cm(insert_cursor)

    with (
        patch.object(upserter, "get_cursor", return_value=_cm(select_cursor)),
        patch.object(upserter, "get_connection", return_value=_cm(conn)),
        patch.object(upserter, "start_run", return_value=1),
        patch.object(upserter, "finish_run"),
    ):
        loaded, failed = upserter.load_from_staging()

    assert (loaded, failed) == (1, 0)

    insert_sql, insert_params = insert_cursor.execute.call_args.args
    assert "geo_point" in insert_sql

    # Either the geometry itself is forwarded, or the SELECT projects coordinates
    # (e.g. ST_X/ST_Y AS lon/lat) that the INSERT then uses. One must hold.
    geometry_forwarded = EWKB_POINT in insert_params
    coords_projected = any("ST_X" in sql or "ST_Y" in sql for sql in select_calls) and not all(
        p is None for p in insert_params[-4:]
    )
    assert geometry_forwarded or coords_projected, (
        "staging.geo_point is dropped on load: upsert_batch reads row['lon']/row['lat'], "
        "but staging rows expose the geometry as row['geo_point'], so "
        "public.listings.geo_point stays NULL in the only production load path"
    )


def test_upsert_batch_still_accepts_lat_lon_rows() -> None:
    """Transform-shaped rows (lat/lon keys) keep working."""
    insert_cursor = MagicMock()
    insert_cursor.fetchone.return_value = {"id": 5}
    conn = MagicMock()
    conn.cursor.return_value = _cm(insert_cursor)
    audit_cursor = MagicMock()

    with (
        patch.object(upserter, "get_connection", return_value=_cm(conn)),
        patch.object(upserter, "get_cursor", return_value=_cm(audit_cursor)),
    ):
        upserted, failed, ids = upserter.upsert_batch(
            [{"id": 9, "source_id": 1, "source_listing_id": "1", "lat": 34.05, "lon": -118.25}],
            run_db_id=1,
        )

    assert (upserted, failed, ids) == (1, 0, [9])
    _sql, params = insert_cursor.execute.call_args.args
    assert params[-4:] == (-118.25, 34.05, -118.25, 34.05)


def test_upsert_batch_empty_rows_is_noop() -> None:
    assert upserter.upsert_batch([], run_db_id=1) == (0, 0, [])


def _execute_upsert(row: dict[str, Any]) -> tuple[str, tuple[Any, ...]]:
    """Run one row through upsert_batch and return the INSERT (sql, params)."""
    insert_cursor = MagicMock()
    insert_cursor.fetchone.return_value = {"id": 5}
    conn = MagicMock()
    conn.cursor.return_value = _cm(insert_cursor)

    with (
        patch.object(upserter, "get_connection", return_value=_cm(conn)),
        patch.object(upserter, "get_cursor", return_value=_cm(MagicMock())),
    ):
        upserted, failed, _ids = upserter.upsert_batch([row], run_db_id=1)

    assert (upserted, failed) == (1, 0)
    sql, params = insert_cursor.execute.call_args.args
    return " ".join(sql.split()), params


def test_staging_geometry_wins_over_lat_lon() -> None:
    """COALESCE must try the staging geometry first, then fall back to lat/lon."""
    sql, params = _execute_upsert(
        {
            "id": 1,
            "source_id": 1,
            "source_listing_id": "1",
            "geo_point": EWKB_POINT,
            "lat": 34.05,
            "lon": -118.25,
        }
    )

    coalesce = sql[sql.index("COALESCE") : sql.index("TRUE, NOW()")]
    # The geometry placeholder precedes the ST_MakePoint fallback inside COALESCE.
    assert coalesce.index("%s::geometry") < coalesce.index("ST_MakePoint")

    # geo_point is passed immediately before the four lon/lat placeholders.
    assert params[-5:] == (EWKB_POINT, -118.25, 34.05, -118.25, 34.05)


def test_geo_point_absent_leaves_geometry_arm_null() -> None:
    """Rows without any coordinates must still bind a NULL geometry, not shift params."""
    _sql, params = _execute_upsert({"id": 1, "source_id": 1, "source_listing_id": "1"})

    assert params[-5:] == (None, None, None, None, None)


def test_insert_placeholder_and_param_counts_stay_in_sync() -> None:
    """Adding the geometry placeholder must not desync columns/placeholders/params."""
    sql, params = _execute_upsert(
        {"id": 1, "source_id": 1, "source_listing_id": "1", "geo_point": EWKB_POINT}
    )

    columns = sql[sql.index("public.listings (") + len("public.listings (") : sql.index(") VALUES")]
    values = sql[sql.index(") VALUES") : sql.index("ON CONFLICT")]

    column_names = [c.strip() for c in columns.split(",") if c.strip()]
    assert "geo_point" in column_names
    # 22 target columns: 19 scalars + geo_point + the two literals (TRUE, NOW()).
    assert len(column_names) == 22
    # 24 binds: 19 scalars + geo_point + lon/lat twice.
    assert values.count("%s") == 24
    assert len(params) == 24


def test_on_conflict_updates_geo_point() -> None:
    """Re-seen listings must refresh geo_point, not keep a stale/NULL geometry."""
    sql, _params = _execute_upsert(
        {"id": 1, "source_id": 1, "source_listing_id": "1", "geo_point": EWKB_POINT}
    )

    update_clause = sql[sql.index("DO UPDATE SET") :]
    assert "geo_point = EXCLUDED.geo_point" in update_clause
