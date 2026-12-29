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

Initial local run on Apple M3 Pro (11 cores, 18 GB RAM, macOS 26.2 / Darwin 25.2.0), 29 December 2026. App, MySQL 8.4 Docker container, and `k6` ran on the same machine. Three rounds of 15 seconds per server in rotated order, 60 VUs, 20 total MySQL connections per app, zero errors.

### Max throughput (1 worker)

| Server | Req/s (median) | Req/s (range) | p50 (ms) | p95 (ms) | p99 (ms) | RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|
| XitoAPI + xitosql | 7,259.2 | 6,674–7,408 | 8.64 | 12.28 | 14.37 | 37.5 |
| Laravel Rust | 4,921.9 | 4,745–5,519 | 11.86 | 16.42 | 22.22 | 21.8 |
| FastAPI + SQLModel | 884.4 | 837–977 | 13.72 | 315.67 | 585.95 | 89.8 |

### Max throughput (4 workers)

| Server | Req/s (median) | Req/s (range) | p50 (ms) | p95 (ms) | p99 (ms) | RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|
| XitoAPI + xitosql | 10,692.3 | 10,341–12,574 | 4.66 | 12.17 | 16.83 | 136.0 |
| Laravel Rust | 8,592.4 | 8,285–8,744 | 6.72 | 9.68 | 11.24 | 30.5 |
| FastAPI + SQLModel | 2,356.5 | 2,280–2,392 | 22.77 | 64.31 | 94.92 | 374.4 |

### Steady-state latency (50 req/s, 1 worker)

| Server | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---:|---:|---:|
| XitoAPI + xitosql | 2.65 | 4.10 | 9.21 |
| Laravel Rust | 3.35 | 5.47 | 6.70 |
| FastAPI + SQLModel | 5.07 | 12.42 | 14.97 |

Median `xito build app.py` time: **9.92 s** (3 runs).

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
- `xitoapi` executes raw SQL via `xitosql` (explicit JOIN), `fastapi` uses SQLModel/SQLAlchemy ORM with `joinedload`, and `laravel-rust` uses its built-in ORM eager loading (`with(Chirp::author)`).
