"""`load_from_staging` must drain the whole backlog with an id cursor."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from korean_rental_etl.load import upserter


def _cursor_cm(cursor: MagicMock) -> MagicMock:
    cm = MagicMock()
    cm.__enter__ = MagicMock(return_value=cursor)
    cm.__exit__ = MagicMock(return_value=None)
    return cm


def _staging_row(row_id: int) -> dict[str, Any]:
    return {
        "id": row_id,
        "source_id": 1,
        "source_listing_id": f"s{row_id}",
        "url": f"https://example.com/{row_id}",
        "title_ko": "제목",
    }


class _Loader:
    """Drives load_from_staging with scripted SELECT batches."""

    def __init__(self, batches: list[list[dict[str, Any]]]) -> None:
        self.cursor = MagicMock()
        self.cursor.fetchall.side_effect = batches
        self.selects: list[tuple[Any, ...]] = []
        self.updates: list[tuple[Any, ...]] = []

        def execute(sql: str, params: tuple[Any, ...] = ()) -> None:
            if "SELECT" in sql:
                self.selects.append(params)
            else:
                self.updates.append(params)

        self.cursor.execute.side_effect = execute

    def run(self, upsert_result: Any, source_id: int | None = None) -> tuple[int, int]:
        with (
            patch.object(upserter, "get_cursor", return_value=_cursor_cm(self.cursor)),
            patch.object(upserter, "start_run", return_value=11),
            patch.object(upserter, "finish_run") as finish,
            patch.object(upserter, "upsert_batch") as upsert,
        ):
            if isinstance(upsert_result, list):
                upsert.side_effect = upsert_result
            else:
                upsert.return_value = upsert_result
            self.upsert = upsert
            self.finish = finish
            return upserter.load_from_staging(source_id=source_id)


class TestLoadFromStagingLoop:
    def test_drains_multiple_batches_and_advances_cursor(self) -> None:
        loader = _Loader([[_staging_row(1), _staging_row(2)], [_staging_row(7)], []])

        loaded, failed = loader.run(
            [
                (2, 0, [1, 2]),
                (1, 0, [7]),
            ]
        )

        assert (loaded, failed) == (3, 0)
        assert loader.upsert.call_count == 2
        # One SELECT per batch plus the terminating empty one.
        assert len(loader.selects) == 3
        # Cursor starts at 0 then follows the last id of each batch.
        assert [params[0] for params in loader.selects] == [0, 2, 7]
        assert loader.finish.call_args.kwargs["status"] == "success"

    def test_failed_rows_do_not_loop_forever(self) -> None:
        # Both rows fail: no staging ids are marked loaded, so only the cursor moves.
        loader = _Loader([[_staging_row(1), _staging_row(2)], []])

        loaded, failed = loader.run((0, 2, []))

        assert (loaded, failed) == (0, 2)
        assert [params[0] for params in loader.selects] == [0, 2]
        assert loader.updates == []  # nothing marked loaded_at

    def test_empty_backlog_does_no_work(self) -> None:
        loader = _Loader([[]])

        assert loader.run((0, 0, [])) == (0, 0)
        assert loader.upsert.call_count == 0
        assert loader.finish.call_args.kwargs["status"] == "success"

    def test_source_filter_is_passed_with_cursor(self) -> None:
        loader = _Loader([[_staging_row(4)], []])

        loader.run((1, 0, [4]), source_id=3)

        assert loader.selects[0][:2] == (3, 0)
        assert loader.selects[1][:2] == (3, 4)

    def test_marks_loaded_ids_between_batches(self) -> None:
        loader = _Loader([[_staging_row(1)], [_staging_row(2)], []])

        loader.run([(1, 0, [1]), (1, 0, [2])])

        assert [params[0] for params in loader.updates] == [[1], [2]]

    def test_failure_mid_loop_records_failed_run(self) -> None:
        loader = _Loader([[_staging_row(1)], [_staging_row(2)], []])

        with pytest.raises(RuntimeError, match="db gone"):
            loader.run([(1, 0, [1]), RuntimeError("db gone")])

        kwargs = loader.finish.call_args.kwargs
        assert kwargs["status"] == "failed"
        assert kwargs["rows_loaded"] == 1
