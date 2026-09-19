"""Static checks for the repeatable detail-fields migration."""

from __future__ import annotations

from pathlib import Path

MIGRATION = (
    Path(__file__).resolve().parents[2] / "sql" / "migrations" / "005_listing_detail_fields.sql"
)


def test_detail_migration_is_additive_and_replay_safe() -> None:
    sql = MIGRATION.read_text()
    assert "ADD COLUMN IF NOT EXISTS list_meta JSONB" in sql
    for table in ("staging.listings_staging", "public.listings"):
        assert f"ALTER TABLE {table}" in sql
        for column in ("bedrooms", "bathrooms", "size_sqft", "property_type_raw"):
            assert f"ADD COLUMN IF NOT EXISTS {column}" in sql
    assert "DROP " not in sql.upper()
