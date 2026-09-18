# Repository agent context

## Scope

`koreaRentalETL` is a personal-use ETL that collects Korean-American rental-board listings, normalizes them, and stores the result in PostgreSQL. It is not a general web crawler, a public service, or a source of guaranteed live-site behavior. Source code, `config/sources.yml`, SQL, and offline fixtures/tests are the current evidence.

## Load-bearing gotchas

- Extraction applies a 30-day cutoff by default (`EXTRACT_CUTOFF_DAYS`) and uses Redis URL state to avoid refetching seen detail pages. Do not treat an empty run as proof that a source has no listings.
- The scheduler serializes workflows with a file lock; an overlapping invocation exits 75. Run history and logs are operational state, while the listing database is the business output.
- IllinoisKSA is a KBoard board: notice rows must be excluded, detail URLs are keyed by the `uid` query value, and `pageid` is pagination noise that must not create duplicate detail URLs. Its detail fields are largely free-form body text.
- A restore uses `pg_restore --clean --if-exists`; it is destructive to the target database. Backups are generated as ignored custom-format dump files.

## On-demand skills

- `korea-rental-backup-recovery` — load for this repository’s `make backup`, `make restore`, dump safety, or recovery-drill work; do not use for ordinary database/schema work.
- `illinoisksa-selector-evidence` — load when changing or diagnosing IllinoisKSA extraction/parsing selectors, URL canonicalization, or its HTML fixtures; do not use for other sources or generic HTML scraping.

## Maintenance

Prune stale context instead of appending history. Update this file or a skill only from source, fixtures, tests, or a verified operational check. Point to the single relevant skill rather than copying its details here. Do not add generic framework guidance, product plans, or unsupported live-site claims.
