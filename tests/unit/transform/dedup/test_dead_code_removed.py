"""Dead helpers removed in the cleanup must not creep back in untested."""

from __future__ import annotations

import importlib

import pytest

from korean_rental_etl.extract import raw_writer
from korean_rental_etl.transform.dedup import redis_layer


@pytest.mark.parametrize("name", ["mark_batch", "count", "clear"])
def test_unused_redis_helpers_are_gone(name: str) -> None:
    assert not hasattr(redis_layer, name)


def test_surviving_redis_api() -> None:
    for name in ("_key", "seen", "mark", "test_connection"):
        assert hasattr(redis_layer, name)


def test_raw_writer_get_page_is_gone() -> None:
    assert not hasattr(raw_writer, "get_page")
    assert hasattr(raw_writer, "save")
    assert hasattr(raw_writer, "get_unparsed_pages")


def test_hash_layer_module_is_gone() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("korean_rental_etl.transform.dedup.hash_layer")
