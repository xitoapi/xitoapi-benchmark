# XitoAPI Benchmark

Compares **XitoAPI + xitosql**, **FastAPI + SQLModel**, and **Laravel Rust** on the Chirper MySQL JSON API from [Laravel's 2026 framework benchmark](https://github.com/laravel/laravel-framework-benchmarking-2026): one folder per app, identical schema and seed data (10 authors, 200 chirps), and identical JSON responses verified before every run.

| App | Stack |
|---|---|
| [XitoAPI](apps/xitoapi/app.py) | XitoAPI + `xitosql` (non-blocking `libmysqlclient`), compiled to a native binary with Codon |
| [Laravel Rust](apps/laravel-rust/) | Laravel Rust 0.1.0 (`chirper-laravel-rust`) with built-in MySQL support, copied from `laravel/laravel-framework-benchmarking-2026` |
| [FastAPI](apps/fastapi/app.py) | FastAPI + SQLModel + SQLAlchemy async + `aiomysql`, served by Uvicorn (`uvloop`, `httptools`, `--no-access-log`) |

Each app serves the same endpoints against MySQL 8.4:

| Endpoint | Answer |
|---|---|
| `GET /up` | `200 OK` health check (no database query) |
| `GET /api/v1/chirps?page=N` | Paginated feed of 50 chirps ordered by `id DESC` with embedded `author` (Laravel paginator envelope) |
| `GET /api/v1/chirps/{id}` | Single chirp with embedded `author` (`404` when missing) |

## Results

Initial local run on Apple M3 Pro (11 cores, 18 GB RAM, macOS 26.2 / Darwin 25.2.0), 29 December 2026. App, MySQL 8.4 Docker container, and `k6` ran on the same machine. Three rounds of 15 seconds per server in rotated order, 60 VUs, 20 total MySQL connections per app, TLS enabled on all three DB connections, autocommit reads with zero `ROLLBACK`s, zero errors.

### Max throughput (1 worker)

| Server | Req/s (median) | Req/s (range) | p50 (ms) | p95 (ms) | p99 (ms) | RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|
| XitoAPI + xitosql | 6,442.9 | 6,194–6,763 | 9.51 | 13.31 | 16.06 | 37.7 |
| Laravel Rust | 5,059.3 | 4,896–5,065 | 12.04 | 15.02 | 18.02 | 21.7 |
| FastAPI + SQLModel | 792.0 | 760–793 | 74.98 | 84.93 | 99.49 | 91.9 |

### Max throughput (4 workers)

| Server | Req/s (median) | Req/s (range) | p50 (ms) | p95 (ms) | p99 (ms) | RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|
| XitoAPI + xitosql | 9,402.0 | 9,230–9,762 | 3.98 | 16.50 | 24.93 | 114.6 |
| Laravel Rust | 7,251.3 | 7,094–7,524 | 7.86 | 11.89 | 15.01 | 23.6 |
| FastAPI + SQLModel | 2,432.3 | 2,356–2,450 | 13.19 | 60.97 | 78.32 | 381.0 |

### Steady-state latency (50 req/s, 1 worker)

| Server | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---:|---:|---:|
| XitoAPI + xitosql | 2.76 | 4.37 | 10.74 |
| Laravel Rust | 3.34 | 6.21 | 14.50 |
| FastAPI + SQLModel | 5.42 | 12.16 | 15.99 |

Median `xito build app.py` time: **9.47 s** (3 runs).

The [full report](results/2026-12-29.md) and [raw JSON](results/results.json) contain every round, hardware details, and exact package versions.

## How it measures

- **Traffic mix** ([scripts/k6/benchmark.js](scripts/k6/benchmark.js)): matches Laravel's 2026 Chirper benchmark — 50% `GET /api/v1/chirps`, 20% `GET /api/v1/chirps?page=2`, 10% `GET /api/v1/chirps?page=1`, and 20% `GET /api/v1/chirps/{id}` (80% hot top-20 IDs, 20% full 100-ID pool).
- **Equivalence check**: before any timed run, `scripts/run.py` starts each server and asserts exact JSON equality against `laravel-rust` for `/api/v1/chirps`, `/api/v1/chirps?page=2`, and `/api/v1/chirps/1`, plus `200` on `/up` and `404` on `/api/v1/chirps/999999`.
- **Fair concurrency and DB pool**:
  - `1` worker: 1 worker process/thread and 20 MySQL connections for all three apps (`TOKIO_WORKER_THREADS=1` for Laravel Rust).
  - `4` workers: 4 worker processes/threads and 20 total MySQL connections (`DB_MAX_CONNECTIONS=5` per process for XitoAPI and FastAPI; `DB_MAX_CONNECTIONS=20` shared pool with `TOKIO_WORKER_THREADS=4` for Laravel Rust).
- **Isolation per round**: each round rotates server order, starts a fresh server, warms it up for 3 seconds, runs `k6`, samples total process-group RSS memory, and fails immediately on any HTTP error, failed response check, or dropped steady-state iteration.

## Run locally (one command)

Requirements: `docker`, `mysql` client, `libmysqlclient` (`brew install mysql-client` on macOS or `apt install libmysqlclient21` on Ubuntu), `uv`, `cargo`, and `k6`.

```bash
./run.sh
```

This starts a dedicated `mysql:8.4` container on port `3308` (if nothing is listening there), builds all apps, runs the Chirper migrations/seed, verifies identical JSON payloads, runs 3 rounds for 1 and 4 workers plus steady-state latency, and writes `results/results.json`.

For a quick smoke test:

```bash
./run.sh --workers 1 --rounds 1 --duration 5s --steady-duration 5s
```

Render a Markdown report from any results file:

```bash
python3 scripts/report.py results/results.json results/new.md
```

## Run on separate machines (Linode / Linux)

To separate the app server, database, and load generator as in Laravel's 2026 benchmark:

1. Start MySQL 8.4 on the database host and export `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, `DB_DATABASE`.
2. On the app host, build and start one app at a time on port `8000` (with `APP_URL=http://<app-host>:8000`, matching worker counts and `DB_MAX_CONNECTIONS=20` total).
3. On the load generator host, run `scripts/k6/benchmark.js` with any of the three profiles (`max`, `steady`, or Laravel's 20-minute `ramp` from 1 to 2,000 req/s):

```bash
# Max throughput
k6 run -e BASE_URL=http://<app-host>:8000 -e PROFILE=max -e VUS=60 -e DURATION=30s scripts/k6/benchmark.js

# Laravel 2026 steady profile (50 RPS for 5 minutes)
k6 run -e BASE_URL=http://<app-host>:8000 -e PROFILE=steady -e RATE=50 -e DURATION=5m scripts/k6/benchmark.js

# Laravel 2026 ramp profile (1 -> 2,000 RPS over 20 minutes)
k6 run -e BASE_URL=http://<app-host>:8000 -e PROFILE=ramp -e END_RPS=2000 -e DURATION=20m scripts/k6/benchmark.js
```

Pass `-e REQUIRE_GZIP=true` when benchmarking behind a reverse proxy or CDN that adds gzip compression.

## Limits

- The initial results above were measured locally on macOS (app, MySQL 8.4 in Docker, and `k6` sharing one Apple M3 Pro host). Separate-machine Linux runs on Linode can rank and scale differently, especially at higher worker counts where local CPU and Docker networking contend with MySQL and `k6`.
- Direct HTTP runs do not include TLS termination or gzip compression (`gzip: false`).
- **Database TLS**: all three apps connect to MySQL 8.4 over TLS (`xitosql` via `libmysqlclient` with `TLS_AES_128_GCM_SHA256`, `laravel-rust` via `sqlx` with `TLS_AES_256_GCM_SHA384`, and `fastapi` via `aiomysql` with `TLS_AES_256_GCM_SHA384`, without certificate verification for MySQL's local self-signed cert).
- **Per-request queries and protocol** (verified via MySQL `general_log`, zero `ROLLBACK`s per read across all three):
  - `xitoapi` (`xitosql`): **2 queries** on feed (`COUNT(*)`, `SELECT ... INNER JOIN`), **1 query** on detail (`SELECT ... INNER JOIN`) using the MySQL text protocol with client-side literal escaping.
  - `fastapi` (`SQLModel` + `SQLAlchemy` async + `aiomysql`, `isolation_level="AUTOCOMMIT"`, `pool_reset_on_return=None`, `skip_autocommit_rollback=True`, FIFO `asyncio.Semaphore` around checkout): **2 queries** on feed (`COUNT(*)`, `SELECT ... LEFT OUTER JOIN`), **1 query** on detail (`SELECT ... LEFT OUTER JOIN`) using the MySQL text protocol.
  - `laravel-rust` (`sqlx-mysql`): **3 queries** on feed (`COUNT(*)`, `SELECT * FROM chirps ...`, `SELECT * FROM authors WHERE id IN (...)`), **2 queries** on detail (`SELECT * FROM chirps WHERE id = ?`, `SELECT * FROM authors WHERE id = ?`) using binary prepared statements (`with(Chirp::author)` eager loading).
