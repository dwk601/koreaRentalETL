---
name: korea-rental-backup-recovery
description: An agent should load this skill when working on this repository's PostgreSQL backup, restore, dump safety, or recovery-drill procedures, especially when the request mentions `make backup`, `make restore`, `pg_dump`, `pg_restore`, or destructive restore behavior. An agent should not load it for ordinary schema changes, migrations, or unrelated database operations.
---

# Korea rental backup and recovery

The application database is the business output. Scheduler history and logs are reproducible operational state. `make backup` writes an ignored timestamped custom-format dump under `backups/` using `pg_dump -Fc` through the Compose `postgres` service. `make restore BACKUP_FILE=...` streams that dump to `pg_restore --clean --if-exists`; treat the target database as destructive and verify the input path before running it. Offsite retention/provider settings described in the removed guide were not established by repository source and are intentionally not preserved here.

## Verify

- Inspect targets without running them: `make -n backup` and `make -n restore BACKUP_FILE=backups/example.dump`.
- For a non-production local drill only, use the test Compose stack and an explicitly selected dump; never use live scraping or production access for documentation validation.
