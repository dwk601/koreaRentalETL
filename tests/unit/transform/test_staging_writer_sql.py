"""SQL shape of insert_staging_row after the schema prune (004)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from korean_rental_etl.transform import staging_writer


@pytest.fixture
def executed() -> Any:
    cursor = MagicMock()
    cursor.fetchone.return_value = {"id": 42}
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=cursor)
    cm.__exit__ = MagicMock(return_value=None)
    with patch.object(staging_writer, "get_cursor", return_value=cm):
        yield cursor


def _row(**overrides: Any) -> dict[str, Any]:
    row = {
        "source_id": 1,
        "source_listing_id": "123",
        "url": "https://example.com/123",
        "content_hash": "a" * 64,
        "title_ko": "제목",
        "lat": 34.05,
        "lon": -118.25,
    }
    row.update(overrides)
    return row


class TestStagingSql:
    def test_changed_row_is_requeued_for_load(self, executed: MagicMock) -> None:
        staging_writer.insert_staging_row(_row())
        sql = executed.execute.call_args.args[0]
        assert "loaded_at = NULL" in sql

    def test_pruned_columns_are_not_written(self, executed: MagicMock) -> None:
        staging_writer.insert_staging_row(_row(duplicate_of=9, errors={"x": 1}))
        sql = executed.execute.call_args.args[0]
        for dead in ("duplicate_of", "errors", "title_en", "body_en"):
            assert dead not in sql

    def test_placeholder_count_matches_params(self, executed: MagicMock) -> None:
        staging_writer.insert_staging_row(_row())
        sql, params = executed.execute.call_args.args
        insert_sql = sql.split("ON CONFLICT")[0]
        assert insert_sql.count("%s") == len(params)

    def test_geo_point_uses_lon_lat_order(self, executed: MagicMock) -> None:
        staging_writer.insert_staging_row(_row())
        sql, params = executed.execute.call_args.args
        assert "ST_MakePoint" in sql
        # ST_MakePoint(longitude, latitude)
        assert params[24:28] == (-118.25, 34.05, -118.25, 34.05)

    def test_missing_coords_yield_null_geometry(self, executed: MagicMock) -> None:
        staging_writer.insert_staging_row(_row(lat=None, lon=None))
        _sql, params = executed.execute.call_args.args
        assert params[24:28] == (None, None, None, None)

    def test_returns_row_id(self, executed: MagicMock) -> None:
        assert staging_writer.insert_staging_row(_row()) == 42

    def test_returns_none_without_result(self, executed: MagicMock) -> None:
        executed.fetchone.return_value = None
        assert staging_writer.insert_staging_row(_row()) is None
