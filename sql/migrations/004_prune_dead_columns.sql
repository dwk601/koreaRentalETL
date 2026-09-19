-- Remove columns no longer represented by the ETL data model.
ALTER TABLE public.listings DROP COLUMN IF EXISTS title_en;
ALTER TABLE public.listings DROP COLUMN IF EXISTS body_en;
ALTER TABLE public.listings DROP COLUMN IF EXISTS duplicate_count;

ALTER TABLE staging.listings_staging DROP COLUMN IF EXISTS title_en;
ALTER TABLE staging.listings_staging DROP COLUMN IF EXISTS body_en;
ALTER TABLE staging.listings_staging DROP COLUMN IF EXISTS duplicate_of;
ALTER TABLE staging.listings_staging DROP COLUMN IF EXISTS errors;

DROP INDEX IF EXISTS raw.idx_scraped_pages_source_url;
