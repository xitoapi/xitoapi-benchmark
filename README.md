<p align="center">
    <img src="art/logo.svg" alt="XitoAPI" width="72" height="72">
</p>

<p align="center">
    <a href="https://github.com/xitoapi/xitoapi-benchmark/blob/main/results/results.json"><img src="https://img.shields.io/badge/MySQL-8.4-4479A1.svg" alt="MySQL 8.4"></a>
    <a href="scripts/k6/benchmark.js"><img src="https://img.shields.io/badge/load%20test-k6-7D64FF.svg" alt="k6"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License"></a>
</p>

## Introduction

XitoAPI Benchmark compares **XitoAPI + xitosql**, **FastAPI + SQLModel**, and **Laravel Rust** on the Chirper MySQL JSON API from [Laravel's 2026 framework benchmark](https://github.com/laravel/laravel-framework-benchmarking-2026): one folder per app, identical schema and seed data (10 authors, 200 chirps), and identical JSON responses verified before every run.

| App | Stack |
|---|---|
| [XitoAPI](apps/xitoapi/app.py) | XitoAPI + `xitosql` (non-blocking `libmysqlclient`), compiled to a native binary with Codon |
| [XitoAPI (ORM)](apps/xitoapi-orm/app.py) | The same app with every query through the `xitosql` ORM, at the same package versions |
| [Laravel Rust](apps/laravel-rust/) | Laravel Rust 0.1.0 (`chirper-laravel-rust`) with built-in MySQL support, copied from `laravel/laravel-framework-benchmarking-2026` |
| [FastAPI](apps/fastapi/app.py) | FastAPI + SQLModel + SQLAlchemy async + `aiomysql`, served by Uvicorn (`uvloop`, `httptools`, `--no-access-log`) |

Each app serves the same endpoints against MySQL 8.4:

| Endpoint | Answer |
|---|---|
| `GET /up` | `200 OK` health check (no database query) |
| `GET /api/v1/chirps?page=N` | Paginated feed of 50 chirps ordered by `id DESC` with embedded `author` (Laravel paginator envelope) |
| `GET /api/v1/chirps/{id}` | Single chirp with embedded `author` (`404` when missing) |

## Official Documentation

- [Full Linode benchmark report](results/2026-12-29.md)
- [Raw Linode results JSON](results/results.json)
- [Local Apple M3 Pro build-time JSON](results/build-times-macos-2026-12-29.json) and [script](scripts/build_times.py)
- [Archived local Apple M3 Pro report](results/macos-2026-12-29.md) and [raw JSON](results/macos-2026-12-29.json)
- [XitoAPI documentation](https://github.com/xitoapi/xitodocs)
- [Laravel 2026 framework benchmark](https://github.com/laravel/laravel-framework-benchmarking-2026)

## Results

The published numbers are from before the XitoAPI (ORM) app was added and use older `xitoapi` and `xitosql` commits than `apps/xitoapi/pyproject.toml` pins now.

Two-machine run on Linode (`us-east`), 29 December 2026: two `g6-standard-2` instances (AMD EPYC 7642, 2 vCPU, 4 GB RAM, Ubuntu 24.04) connected over a private VLAN — one running MySQL 8.4.13 (Docker host network) and one app at a time, and the other running `k6`. Three rounds of 15 seconds per server in rotated order, 60 VUs, 20 total MySQL connections per app, TLS enabled on all three DB connections, autocommit reads with zero `ROLLBACK`s, zero errors.

### Max throughput (1 worker)

| Server | Req/s (median) | Req/s (range) | p50 (ms) | p95 (ms) | p99 (ms) | RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|
| XitoAPI + xitosql | 2,192.5 | 2,146–2,388 | 23.14 | 48.39 | 58.41 | 46.9 |
| Laravel Rust | 1,596.6 | 1,481–1,888 | 31.97 | 73.33 | 109.37 | 28.6 |
| FastAPI + SQLModel | 223.6 | 213–226 | 262.75 | 318.50 | 365.96 | 85.6 |

### Max throughput (2 workers)

| Server | Req/s (median) | Req/s (range) | p50 (ms) | p95 (ms) | p99 (ms) | RSS (MB) |
|---|---:|---:|---:|---:|---:|---:|
| XitoAPI + xitosql | 2,437.9 | 1,925–2,443 | 21.46 | 45.39 | 54.97 | 79.5 |
| Laravel Rust | 1,714.2 | 1,573–1,726 | 31.91 | 62.49 | 95.31 | 29.9 |
| FastAPI + SQLModel | 406.3 | 404–418 | 139.10 | 192.80 | 212.16 | 205.8 |

### Steady-state latency (50 req/s, 1 worker)

| Server | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---:|---:|---:|
| XitoAPI + xitosql | 1.96 | 7.30 | 11.72 |
| Laravel Rust | 2.08 | 3.24 | 4.94 |
| FastAPI + SQLModel | 7.77 | 17.44 | 25.53 |

Median `xito build app.py` time on the 2-vCPU Linode: **30.02 s**.

## Build times (local Apple M3 Pro)

Measured separately from the Linode runtime benchmarks on a local Mac (Apple M3 Pro, 11 cores, 18 GB RAM, macOS 26.2 `25C56`), 3 runs each, with dependencies pre-fetched beforehand. Reproduce with `python3 scripts/build_times.py --runs 3 --output results/build-times-macos-2026-12-29.json`.

| App | Clean release build (median) | Clean range | One-line rebuild (median) | Rebuild range |
|---|---:|---:|---:|---:|
| XitoAPI + xitosql | 10.32 s | 9.40–12.48 s | 9.96 s | 9.14–12.02 s |
| Laravel Rust | 94.23 s | 89.67–138.86 s | 30.28 s | 27.65–31.59 s |

- **Clean definition:** build artifacts deleted before release compilation, excluding dependency downloads (`rm -rf build && xito build app.py` for XitoAPI with Codon cached; `cargo clean && cargo build --release --offline` for Laravel Rust, which compiles crates and app with `lto = "thin"` and `codegen-units = 1`).
- **One-line rebuild:** changing the pagination constant (`PER_PAGE` in `apps/xitoapi/app.py`; `.paginate(...)` in `apps/laravel-rust/src/http/handlers/chirps.rs`) and running the release build again.
- **Tool versions:** `rustc 1.99.1`, `cargo 1.99.1`, `laravel-rust 0.1.0`, Codon `0.20.9`, Python `3.15.2`, `xitoapi 0.1.0`, `xito 0.1.0`, `xitosql 0.1.0` (pinned commits in `apps/xitoapi/pyproject.toml`).
- **Notes:** `xito build` recompiles the app from scratch on every run, so clean and rebuild times are nearly identical. Raw per-run timings and load averages are in [results/build-times-macos-2026-12-29.json](results/build-times-macos-2026-12-29.json). Other desktop/background processes were active on the machine during measurement (see recorded `load_avg` values in the JSON; no competing `codon`, `rustc`, or `cargo` processes were running at the start of each timed command).

## Method

- **Traffic mix** ([scripts/k6/benchmark.js](scripts/k6/benchmark.js)): matches Laravel's 2026 Chirper benchmark — 50% `GET /api/v1/chirps`, 20% `GET /api/v1/chirps?page=2`, 10% `GET /api/v1/chirps?page=1`, and 20% `GET /api/v1/chirps/{id}` (80% hot top-20 IDs, 20% full 100-ID pool).
- **Equivalence check**: before any timed run, `scripts/run.py` starts each server and asserts exact JSON equality against `laravel-rust` for `/api/v1/chirps`, `/api/v1/chirps?page=2`, and `/api/v1/chirps/1`, plus `200` on `/up` and `404` on `/api/v1/chirps/999999`.
- **Fair concurrency and DB pool**:
  - `1` worker: 1 worker process/thread and 20 MySQL connections for every app (`TOKIO_WORKER_THREADS=1` for Laravel Rust).
  - `2` workers (or `N` workers): `N` worker processes/threads and 20 total MySQL connections (`DB_MAX_CONNECTIONS=20 // N` per process for both XitoAPI apps and FastAPI; `DB_MAX_CONNECTIONS=20` shared pool with `TOKIO_WORKER_THREADS=N` for Laravel Rust).
- **Isolation per round**: each round rotates server order, starts a fresh server, warms it up for 3 seconds, runs `k6`, samples total process-group RSS memory, and fails immediately on any HTTP error, failed response check, or dropped steady-state iteration.

## Running the Benchmark

### Run locally (one command)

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

### Run on separate machines (Linode / Linux)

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

- The Linode run separates the load generator (`k6`) onto its own 2 vCPU / 4 GB machine over the private VLAN, while the app server and MySQL 8.4 (Docker host network) share the 2 vCPU / 4 GB app machine. Putting MySQL on a third dedicated host would give the faster servers (`xitoapi`, `laravel-rust`) more CPU headroom at 2+ workers.
- Direct HTTP runs do not include TLS termination or gzip compression (`gzip: false`).
- **Database TLS**: all apps connect to MySQL 8.4 over TLS (`xitosql` via `libmysqlclient` with `TLS_AES_128_GCM_SHA256`, `laravel-rust` via `sqlx` with `TLS_AES_256_GCM_SHA384`, and `fastapi` via `aiomysql` with `TLS_AES_256_GCM_SHA384`, without certificate verification for MySQL's local self-signed cert).
- **Per-request queries and protocol** (verified via MySQL `general_log`, zero `ROLLBACK`s per read in every app):
  - `xitoapi` (`xitosql`): **2 queries** on feed (`COUNT(*)`, `SELECT ... INNER JOIN`), **1 query** on detail (`SELECT ... INNER JOIN`) using the MySQL text protocol with client-side literal escaping.
  - `xitoapi-orm` (`xitosql` ORM): **3 queries** on feed (`COUNT(*)`, `SELECT ... FROM chirps ...`, `SELECT ... FROM authors WHERE id IN (...)`), **2 queries** on detail (`SELECT ... FROM chirps WHERE id = ... LIMIT 1`, `SELECT ... FROM authors WHERE id IN (...)`) using the same text protocol.
  - `fastapi` (`SQLModel` + `SQLAlchemy` async + `aiomysql`, `isolation_level="AUTOCOMMIT"`, `pool_reset_on_return=None`, `skip_autocommit_rollback=True`, FIFO `asyncio.Semaphore` around checkout): **2 queries** on feed (`COUNT(*)`, `SELECT ... LEFT OUTER JOIN`), **1 query** on detail (`SELECT ... LEFT OUTER JOIN`) using the MySQL text protocol.
  - `laravel-rust` (`sqlx-mysql`): **3 queries** on feed (`COUNT(*)`, `SELECT * FROM chirps ...`, `SELECT * FROM authors WHERE id IN (...)`), **2 queries** on detail (`SELECT * FROM chirps WHERE id = ?`, `SELECT * FROM authors WHERE id = ?`) using binary prepared statements (`with(Chirp::author)` eager loading).

## Contributing

Contributions are welcome. Please open an issue to discuss a change before sending a pull request.

## Code of Conduct

In order to ensure that the XitoAPI community is welcoming to all, please treat fellow contributors with respect and maintain constructive, inclusive discussions across issues, pull requests, and community channels.

## Security Vulnerabilities

If you discover a security vulnerability within XitoAPI Benchmark, please report it privately via [GitHub Security Advisories](https://github.com/xitoapi/xitoapi-benchmark/security/advisories/new) rather than opening a public issue. All security vulnerabilities will be promptly addressed.

## License

XitoAPI Benchmark is open-sourced software licensed under the [MIT license](LICENSE).
