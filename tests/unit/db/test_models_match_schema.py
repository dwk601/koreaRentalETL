"""The Listing dataclass must track the post-prune public.listings columns."""

from __future__ import annotations

import re
from dataclasses import fields
from pathlib import Path

from korean_rental_etl.db.models import Listing

SQL_DIR = Path(__file__).resolve().parents[3] / "sql" / "migrations"


def _created_columns(table: str) -> set[str]:
    sql = (SQL_DIR / "001_initial_schema.sql").read_text()
    match = re.search(
        rf"CREATE TABLE IF NOT EXISTS {re.escape(table)} \((.*?)\n\);", sql, re.DOTALL
    )
    assert match, f"{table} not found in 001"
    columns = set()
    for line in match.group(1).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(
            ("--", "UNIQUE", "PRIMARY", "FOREIGN", "CONSTRAINT")
        ):
            continue
        name = stripped.split()[0]
        if name.isidentifier():
            columns.add(name)
    return columns


def _dropped_columns(table: str) -> set[str]:
    dropped = set()
    pattern = re.compile(
        rf"ALTER TABLE {re.escape(table)} DROP COLUMN IF EXISTS (\w+);", re.IGNORECASE
    )
    for path in sorted(SQL_DIR.glob("*.sql")):
        dropped.update(pattern.findall(path.read_text()))
    return dropped


def test_listing_dataclass_matches_live_columns() -> None:
    expected = _created_columns("public.listings") - _dropped_columns("public.listings")
    expected.update({"bedrooms", "bathrooms", "size_sqft", "property_type_raw"})
    actual = {f.name for f in fields(Listing)}
    assert actual == expected


def test_pruned_columns_are_gone_from_the_model() -> None:
    names = {f.name for f in fields(Listing)}
    assert "title_en" not in names
    assert "body_en" not in names
    assert "duplicate_count" not in names


def test_kept_columns_remain_on_the_model() -> None:
    names = {f.name for f in fields(Listing)}
    assert "geo_point" in names
    assert "is_canonical" in names
    assert "last_seen_at" in names
