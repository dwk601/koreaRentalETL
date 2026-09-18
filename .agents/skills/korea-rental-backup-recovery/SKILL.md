---
name: korea-rental-backup-recovery
description: Guides repository-specific PostgreSQL backup, restore, dump safety, and recovery-drill work. It applies when a request mentions `make backup`, `make restore`, `pg_dump`, `pg_restore`, or destructive restore behavior. It does not apply to ordinary schema changes, migrations, or unrelated database operations.
---

# Korea rental backup and recovery

Repository evidence covers the manual/local Makefile targets: `make backup` writes an ignored timestamped custom-format dump under `backups/` using `pg_dump -Fc` through the Compose `postgres` service, and `make restore BACKUP_FILE=...` streams that dump to `pg_restore --clean --if-exists`. Treat restore as destructive and verify the input path before running it. The deployment-related references in `.env.example` and `src/korean_rental_etl/db/connection.py` only show Coolify/local `.env` configuration paths; they do not establish a current production backup setup. Offsite storage, retention, and provider settings remain unverified.

## Verify

- Inspect targets without running them: `make -n backup` and `make -n restore BACKUP_FILE=backups/example.dump`.
- For a non-production local drill only, use the test Compose stack and an explicitly selected dump; never use live scraping or production access for documentation validation.
