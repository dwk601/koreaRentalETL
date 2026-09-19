# Korean Rental ETL

![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-15%20%2B%20PostGIS-336791)
![Redis](https://img.shields.io/badge/Redis-7-DC382D)
![Scheduler](https://img.shields.io/badge/scheduler-Supercronic-lightweight)

ETL pipeline that scrapes Korean-American rental boards, normalizes listings, and loads them into PostgreSQL.

## Architecture

```text
Supercronic (6-hour schedule)
  -> source preflight
  -> extract (all active sources)
  -> transform
  -> load
  -> validate

Daily cleanup
  -> mark listings stale after 14 days
  -> purge raw pages after 90 days
```

The lightweight `etl-runner` preserves the former Airflow workflow's task order, schedules, retries, timeouts, `dag_id`/`run_id` audit values, validation, overlap prevention, and scheduler output. It removes the Airflow webserver, scheduler, metadata PostgreSQL database, initialization container, and Airflow Python dependency.

Business output is unchanged:

```text
source sites -> raw.scraped_pages -> staging.listings_staging -> public.listings
                                  -> audit.etl_runs
```

## Sources

| Name | URL | Status |
|---|---|---|
| svkoreans | https://svkoreans.com/rent_housing | Active |
| gtksa | https://gtksa.net/bbs/board.php?bo_table=rent | Active |
| missyusa | https://missyusa.com/town9 | Active |
| ktown_koreadaily | https://ktown.koreadaily.com/ad_rent/rentlist | Active |
| radiokorea | https://m.radiokorea.com/c_realestate | Active |
| illinoisksa | https://illinoisksa.org/housing | Active |
| hanintown | https://hanintown.com | Disabled |

## Quick start

```bash
cp .env.example .env
# Set POSTGRES_PASSWORD in .env
docker compose up -d --build
docker compose ps
```

The stack contains five services:

- `postgres`: application database
- `redis`: scraper cache and deduplication
- `app-migrate`: one-shot idempotent SQL migration job
- `scheduler`: Supercronic plus the Python ETL and workflow runner
- `api`: read-only HTTP API for listings and ETL run records

The API is bound to loopback (`127.0.0.1:8087`) by default; the other services expose no host ports. Host port 8080 is avoided because reverse proxies such as Coolify's Traefik occupy it.

## Operate

### Run workflows manually

```bash
# Same full ETL sequence as the scheduled 6-hour run
docker compose exec scheduler etl-runner run korean_rental_full_etl

# Daily cleanup sequence
docker compose exec scheduler etl-runner run korean_rental_cleanup
```

### Inspect workflow output and ETL history

```bash
docker compose logs -f scheduler
curl http://127.0.0.1:8087/runs
```

`docker compose logs` shows workflow output. The `/runs` endpoint exposes ETL task history (extract/transform/load rows in `audit.etl_runs`), not workflow history. Only one workflow can run at a time; a second overlapping invocation exits with code `75` instead of duplicating ETL work.

### Schedules

| Workflow | Cron (UTC) | Retries | Behavior |
|---|---:|---:|---|
| `korean_rental_full_etl` | `0 */6 * * *` | 1 | preflight → extract → transform → load → validate |
| `korean_rental_cleanup` | `0 3 * * *` | 2 | mark stale → purge raw pages |

Schedules live in `scheduler/crontab`; workflow definitions live in `src/korean_rental_etl/scheduler/runner.py`.

### API

The API is read-only and provides JSON responses:

- `GET /listings` — filter by `city`, `category`, source name (`source`), `active` (default `1`), text (`q`), `since` date, `limit` (maximum 200), and `offset`.
- `GET /listings/{id}` — fetch one listing.
- `GET /runs` — recent ETL task history, with an optional `limit` (maximum 200).
- `GET /healthz` — database-backed health check.

There is **no authentication**. The default `API_BIND_HOST=127.0.0.1` keeps the API on loopback; it must never face the public internet. Remote access is an explicit opt-in: point `API_BIND_HOST` at an appropriate Tailscale or trusted LAN address and protect that private network yourself. `API_PORT` controls the host port (the container always listens on port 8080 internally).

The API appends PostgreSQL's `default_transaction_read_only=on` option to its connection string while using the ETL credentials. This is a guardrail, not a permission boundary: a compromised process or a database superuser could turn it off. No write endpoints are provided.

```bash
curl 'http://127.0.0.1:8087/listings?city=Irvine&limit=5'
```

### Individual ETL commands

```bash
docker compose exec scheduler korean-rental-etl sources check
docker compose exec scheduler korean-rental-etl extract --all
docker compose exec scheduler korean-rental-etl transform --all
docker compose exec scheduler korean-rental-etl load
docker compose exec scheduler korean-rental-etl validate --run-id <run-id>
```

## Configuration

| Variable | Required | Default | Purpose |
|---|---:|---|---|
| `POSTGRES_PASSWORD` | Yes | — | Application database password |
| `POSTGRES_DB` | No | `korean_rental` | Database name |
| `POSTGRES_USER` | No | `etl_user` | Database user |
| `NOMINATIM_USER_AGENT` | No | project default | Geocoder identification |
| `NOMINATIM_RATE_LIMIT_PER_SEC` | No | `1` | Geocoder request rate |
| `DOWNLOAD_DELAY_SEC` | No | `2.0` | Delay between scraper requests |
| `MAX_RETRIES` | No | `3` | Scraper retry count |
| `EXTRACT_CUTOFF_DAYS` | No | `30` | Listing history window |
| `API_BIND_HOST` | No | `127.0.0.1` | Host address for the API port mapping; keep loopback unless private remote access is explicitly intended |
| `API_PORT` | No | `8087` | Host port mapped to the API |

See `.env.example` for the complete list. Airflow-specific passwords and hostnames are no longer used.

## Development

```bash
make dev
make lint
make typecheck
make test
make smoke
```

Integration tests require the test database stack:

```bash
docker compose -f docker-compose.test.yml down -v
docker compose -f docker-compose.test.yml up -d --wait
uv run --extra test pytest tests/integration -m integration
```

To verify the production image and scheduler:

```bash
POSTGRES_PASSWORD='replace-me' make verify-deploy
```

## Project layout

| Area | Path |
|---|---|
| Extract | `src/korean_rental_etl/extract/` |
| Transform | `src/korean_rental_etl/transform/` |
| Load | `src/korean_rental_etl/load/` |
| Validation | `src/korean_rental_etl/validation/` |
| Scheduler | `src/korean_rental_etl/scheduler/` and `scheduler/crontab` |
| Database | `sql/migrations/` |
| Infrastructure | `Dockerfile`, `docker-compose.yml` |
| Tests | `tests/` |

Database backup and recovery instructions are in [`docs/backups.md`](docs/backups.md).

## License

MIT
