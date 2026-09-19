-- Detail enrichment fields and extraction evidence.
-- Every statement is replay-safe for both initdb and the migration runner.

ALTER TABLE raw.scraped_pages
    ADD COLUMN IF NOT EXISTS list_meta JSONB;

ALTER TABLE staging.listings_staging
    ADD COLUMN IF NOT EXISTS bedrooms NUMERIC(3,1),
    ADD COLUMN IF NOT EXISTS bathrooms NUMERIC(3,1),
    ADD COLUMN IF NOT EXISTS size_sqft INTEGER,
    ADD COLUMN IF NOT EXISTS property_type_raw VARCHAR(50);

ALTER TABLE public.listings
    ADD COLUMN IF NOT EXISTS bedrooms NUMERIC(3,1),
    ADD COLUMN IF NOT EXISTS bathrooms NUMERIC(3,1),
    ADD COLUMN IF NOT EXISTS size_sqft INTEGER,
    ADD COLUMN IF NOT EXISTS property_type_raw VARCHAR(50);
