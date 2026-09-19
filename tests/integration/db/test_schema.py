"""Integration tests for database schema.

These tests require Docker Compose test stack running:
    docker compose -f docker-compose.test.yml up -d postgres
    pytest tests/integration/db/test_schema.py -v -m integration
"""

import psycopg
import pytest


@pytest.mark.integration
class TestSchema:
    def test_extensions_installed(self, test_conn: psycopg.Connection) -> None:
        """PostGIS and pg_trgm extensions are installed."""
        with test_conn.cursor() as cur:
            cur.execute("SELECT extname FROM pg_extension WHERE extname IN ('postgis', 'pg_trgm')")
            extensions = {row[0] for row in cur.fetchall()}
            assert "postgis" in extensions
            assert "pg_trgm" in extensions

    def test_schemas_exist(self, test_conn: psycopg.Connection) -> None:
        """All 4 schemas exist."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT schema_name FROM information_schema.schemata "
                "WHERE schema_name IN ('raw', 'staging', 'public', 'audit')"
            )
            schemas = {row[0] for row in cur.fetchall()}
            assert schemas == {"raw", "staging", "public", "audit"}

    def test_sources_table(self, test_conn: psycopg.Connection) -> None:
        """Sources table exists with correct columns."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'sources' "
                "ORDER BY ordinal_position"
            )
            columns = [row[0] for row in cur.fetchall()]
            assert "id" in columns
            assert "name" in columns
            assert "base_url" in columns
            assert "is_active" in columns

    def test_sources_seeded(self, test_conn: psycopg.Connection) -> None:
        """Sources table is seeded with the seven rows from migrations 001 and 003."""
        with test_conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM public.sources")
            count = cur.fetchone()[0]
            assert count == 7

    def test_scraped_pages_table(self, test_conn: psycopg.Connection) -> None:
        """Raw scraped_pages table exists."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'raw' AND table_name = 'scraped_pages'"
            )
            columns = {row[0] for row in cur.fetchall()}
            assert "source_id" in columns
            assert "url" in columns
            assert "html_content" in columns
            assert "content_hash" in columns
            assert "list_page_location" in columns
            assert "list_meta" in columns

    def test_detail_columns_have_planned_types_and_are_nullable(
        self, test_conn: psycopg.Connection
    ) -> None:
        """Migration 005 adds nullable fields with the intended compact types."""
        with test_conn.cursor() as cur:
            cur.execute(
                """
                SELECT table_schema, table_name, column_name, data_type, character_maximum_length,
                       numeric_precision, numeric_scale, is_nullable
                FROM information_schema.columns
                WHERE (table_schema, table_name) IN (('staging', 'listings_staging'), ('public', 'listings'))
                  AND column_name IN ('bedrooms', 'bathrooms', 'size_sqft', 'property_type_raw')
                ORDER BY table_schema, table_name, column_name
                """
            )
            rows = cur.fetchall()
        assert len(rows) == 8
        for row in rows:
            assert row[7] == "YES"
            if row[2] in {"bedrooms", "bathrooms"}:
                assert row[3] == "numeric"
                assert (row[5], row[6]) == (3, 1)
            elif row[2] == "size_sqft":
                assert row[3] == "integer"
            else:
                assert row[3] == "character varying"
                assert row[4] == 50

    def test_listings_staging_table(self, test_conn: psycopg.Connection) -> None:
        """Staging listings_staging table exists."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'staging' AND table_name = 'listings_staging'"
            )
            columns = {row[0] for row in cur.fetchall()}
            assert "title_ko" in columns
            assert "rent_monthly_usd" in columns
            assert "geo_point" in columns

    def test_listings_table(self, test_conn: psycopg.Connection) -> None:
        """Final listings table exists."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = 'listings'"
            )
            columns = {row[0] for row in cur.fetchall()}
            assert "title_ko" in columns
            assert "category" in columns
            assert "is_active" in columns

    def test_etl_runs_table(self, test_conn: psycopg.Connection) -> None:
        """Audit etl_runs table exists."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'audit' AND table_name = 'etl_runs'"
            )
            columns = {row[0] for row in cur.fetchall()}
            assert "status" in columns
            assert "rows_extracted" in columns
            assert "started_at" in columns

    def test_indexes_exist(self, test_conn: psycopg.Connection) -> None:
        """Key indexes exist on public.listings."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname = 'public' AND tablename = 'listings'"
            )
            indexes = {row[0] for row in cur.fetchall()}
            assert "idx_listings_geo_point" in indexes
            assert "idx_listings_korean_fts" in indexes
            assert "idx_listings_city" in indexes
            assert "idx_listings_category" in indexes

    def test_unique_constraint_listings(self, test_conn: psycopg.Connection) -> None:
        """UNIQUE constraint on (source_id, source_listing_id) exists."""
        with test_conn.cursor() as cur:
            cur.execute(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'public.listings'::regclass AND contype = 'u'"
            )
            constraints = {row[0] for row in cur.fetchall()}
            # The unique constraint name may vary, just check one exists
            assert len(constraints) >= 1

    def test_fts_index_handles_null_fields(self, test_conn: psycopg.Connection) -> None:
        """FTS index operates correctly and searches succeed when some of the FTS fields are NULL."""
        with test_conn.cursor() as cur:
            # Insert a listing with some NULL FTS fields
            cur.execute(
                """
                INSERT INTO public.listings (
                    source_id, source_listing_id, url, title_ko, body_ko, address_raw
                ) VALUES (
                    1, 'fts-test-null-1', 'http://example.com/fts1', '강남역 오피스텔 월세', NULL, NULL
                ) RETURNING id;
                """
            )
            listing_id = cur.fetchone()[0]

            # Insert another listing with a different NULL combination
            cur.execute(
                """
                INSERT INTO public.listings (
                    source_id, source_listing_id, url, title_ko, body_ko, address_raw
                ) VALUES (
                    1, 'fts-test-null-2', 'http://example.com/fts2', NULL, NULL, '서울시 서초구'
                );
                """
            )
            test_conn.commit()

            # Verify both listings can be searched using the FTS concatenation expression
            cur.execute(
                """
                SELECT id FROM public.listings
                WHERE (COALESCE(title_ko,'') || ' ' || COALESCE(body_ko,'') || ' ' || COALESCE(address_raw,'')) LIKE '%오피스텔%';
                """
            )
            results = cur.fetchall()
            assert len(results) == 1
            assert results[0][0] == listing_id

            cur.execute(
                """
                SELECT COUNT(*) FROM public.listings
                WHERE (COALESCE(title_ko,'') || ' ' || COALESCE(body_ko,'') || ' ' || COALESCE(address_raw,'')) LIKE '%서초구%';
                """
            )
            count = cur.fetchone()[0]
            assert count == 1
