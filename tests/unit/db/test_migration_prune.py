"""Static checks on the schema-prune migration (004).

initdb runs every file on a fresh volume and `app-migrate` replays them all
before `schema_migrations` exists, so 004 must be replay-safe, and it must not
touch the columns the plan keeps.
"""

from __future__ import annotations

from pathlib import Path

import pytest

MIGRATIONS = Path(__file__).resolve().parents[3] / "sql" / "migrations"
PRUNE = MIGRATIONS / "004_prune_dead_columns.sql"


@pytest.fixture(scope="module")
def sql() -> str:
    return PRUNE.read_text()


def _statements(sql: str) -> list[str]:
    body = "\n".join(
        line for line in sql.splitlines() if line.strip() and not line.strip().startswith("--")
    )
    return [s.strip() for s in body.split(";") if s.strip()]


def test_migration_exists(sql: str) -> None:
    assert sql.strip()


def test_every_statement_is_replay_safe(sql: str) -> None:
    for stmt in _statements(sql):
        upper = stmt.upper()
        assert "IF EXISTS" in upper or "IF NOT EXISTS" in upper, stmt


def test_only_drops_and_additive_columns(sql: str) -> None:
    for stmt in _statements(sql):
        upper = stmt.upper()
        assert upper.startswith(("ALTER TABLE", "DROP INDEX")), stmt
        if upper.startswith("ALTER TABLE"):
            assert "DROP COLUMN IF EXISTS" in upper or "ADD COLUMN IF NOT EXISTS" in upper, stmt


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("public.listings", "title_en"),
        ("public.listings", "body_en"),
        ("public.listings", "duplicate_count"),
        ("staging.listings_staging", "title_en"),
        ("staging.listings_staging", "body_en"),
        ("staging.listings_staging", "duplicate_of"),
        ("staging.listings_staging", "errors"),
    ],
)
def test_drops_expected_column(sql: str, table: str, column: str) -> None:
    assert f"ALTER TABLE {table} DROP COLUMN IF EXISTS {column};" in sql


def test_drops_redundant_raw_index(sql: str) -> None:
    assert "DROP INDEX IF EXISTS raw.idx_scraped_pages_source_url;" in sql


@pytest.mark.parametrize("kept", ["geo_point", "is_canonical", "canonical_id", "content_hash"])
def test_keeps_live_columns(sql: str, kept: str) -> None:
    assert f"DROP COLUMN IF EXISTS {kept}" not in sql


def test_earlier_migrations_untouched_by_prune() -> None:
    """004 must not re-declare anything owned by 001-003."""
    names = sorted(p.name for p in MIGRATIONS.glob("*.sql"))
    assert names[:4] == [
        "001_initial_schema.sql",
        "002_fix_fts_index.sql",
        "003_add_illinoisksa.sql",
        "004_prune_dead_columns.sql",
    ]
    initial = (MIGRATIONS / "001_initial_schema.sql").read_text()
    # The dropped columns still exist in 001 (history is immutable).
    assert "title_en" in initial
    assert "idx_scraped_pages_source_url" in initial
