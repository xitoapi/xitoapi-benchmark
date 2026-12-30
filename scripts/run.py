import argparse
import base64
import datetime
import json
import os
import pathlib
import platform
import secrets
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
APPS_DIR = ROOT / "apps"
K6_SCRIPT = ROOT / "scripts" / "k6" / "benchmark.js"
DEFAULT_OUT = ROOT / "results" / "results.json"

SERVERS = ("xitoapi", "xitoapi-orm", "fastapi", "laravel-rust")
XITO_SERVERS = ("xitoapi", "xitoapi-orm")
CONTAINER_NAME = "xitoapi-bench-mysql"


def run_cmd(cmd, *, cwd=None, env=None, capture=False, check=True):
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        check=check,
        capture_output=capture,
        text=True,
    )


def port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def ensure_mysql(host: str, port: int, user: str, password: str, database: str):
    if not port_open(host, port):
        if host not in ("127.0.0.1", "localhost"):
            sys.exit(f"MySQL is not reachable at {host}:{port}")
        existing = run_cmd(
            ["docker", "ps", "-a", "--filter", f"name=^{CONTAINER_NAME}$", "--format", "{{.Names}}"],
            capture=True,
        ).stdout.strip()
        if existing == CONTAINER_NAME:
            run_cmd(["docker", "start", CONTAINER_NAME])
        else:
            run_cmd(
                [
                    "docker",
                    "run",
                    "-d",
                    "--name",
                    CONTAINER_NAME,
                    "-e",
                    f"MYSQL_ROOT_PASSWORD={password}",
                    "-e",
                    f"MYSQL_DATABASE={database}",
                    "-p",
                    f"{port}:3306",
                    "mysql:8.4",
                ]
            )
        for _ in range(90):
            probe = run_cmd(
                [
                    "mysql",
                    f"-h{host}",
                    f"-P{port}",
                    f"-u{user}",
                    f"-p{password}",
                    "-e",
                    "SELECT 1;",
                ],
                capture=True,
                check=False,
            )
            if probe.returncode == 0:
                break
            time.sleep(1)
        else:
            sys.exit("MySQL container did not become ready in time")

    run_cmd(
        [
            "mysql",
            f"-h{host}",
            f"-P{port}",
            f"-u{user}",
            f"-p{password}",
            "-e",
            f"CREATE DATABASE IF NOT EXISTS `{database}`;",
        ],
        capture=True,
    )


def check_same_xito_versions():
    locks = {
        (APPS_DIR / name / "uv.lock").read_text().replace(f'"chirper-{name}"', '"chirper"')
        for name in XITO_SERVERS
    }
    if len(locks) != 1:
        sys.exit(f"{' and '.join(XITO_SERVERS)} must lock the same package versions")


def build_apps(measure_build_rounds: int) -> dict:
    check_same_xito_versions()
    fastapi_dir = APPS_DIR / "fastapi"
    rust_dir = APPS_DIR / "laravel-rust"

    print("Syncing Python environments...", flush=True)
    for name in XITO_SERVERS:
        run_cmd(["uv", "sync", "-q"], cwd=APPS_DIR / name)
    run_cmd(["uv", "sync", "-q"], cwd=fastapi_dir)

    build_seconds = {}
    for name in XITO_SERVERS:
        print(f"Building {name} binary...", flush=True)
        run_cmd(["uv", "run", "-q", "xito", "build", "app.py"], cwd=APPS_DIR / name)
        times = []
        for _ in range(measure_build_rounds):
            start = time.monotonic()
            run_cmd(["uv", "run", "-q", "xito", "build", "app.py"], cwd=APPS_DIR / name, capture=True)
            times.append(time.monotonic() - start)
        build_seconds[name] = round(statistics.median(times), 2)

    print("Building Laravel Rust binary...", flush=True)
    run_cmd(["cargo", "build", "--release", "--locked"], cwd=rust_dir)

    return build_seconds


def migrate_database(db_env: dict, app_key: str):
    rust_dir = APPS_DIR / "laravel-rust"
    binary = rust_dir / "target" / "release" / "chirper-laravel-rust"
    env = {
        **os.environ,
        "APP_ENV": "production",
        "APP_DEBUG": "false",
        "APP_KEY": app_key,
        "DB_CONNECTION": "mysql",
        "DATABASE_URL": (
            f"mysql://{db_env['DB_USER']}:{db_env['DB_PASSWORD']}"
            f"@{db_env['DB_HOST']}:{db_env['DB_PORT']}/{db_env['DB_DATABASE']}"
        ),
        "LOG_CHANNEL": "stderr",
        "LOG_LEVEL": "warning",
    }
    print("Running Chirper migrations and seed...", flush=True)
    run_cmd([str(binary), "migrate", "--force"], cwd=rust_dir, env=env)


def fetch_json(url: str):
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, None


def fetch_status(url: str) -> int:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as err:
        return err.code


def process_group_rss_mb(pgid: int) -> float:
    out = run_cmd(["ps", "-eo", "pgid=,rss="], capture=True).stdout
    total_kb = 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) == pgid:
            total_kb += int(parts[1])
    return round(total_kb / 1024.0, 1)


class RunningServer:
    def __init__(self, name: str, workers: int, port: int, db_env: dict, total_pool: int, app_key: str):
        self.name = name
        self.workers = workers
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        per_worker_pool = max(1, total_pool // workers)

        if name in XITO_SERVERS:
            cwd = APPS_DIR / name
            cmd = [str(cwd / "build" / "app")]
            env = {
                **os.environ,
                **db_env,
                "DB_MAX_CONNECTIONS": str(per_worker_pool),
                "APP_URL": self.base_url,
                "HOST": "127.0.0.1",
                "PORT": str(port),
                "WORKERS": str(workers),
            }
        elif name == "fastapi":
            cwd = APPS_DIR / "fastapi"
            uvicorn = cwd / ".venv" / "bin" / "uvicorn"
            cmd = [
                str(uvicorn),
                "app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--workers",
                str(workers),
                "--loop",
                "uvloop",
                "--http",
                "httptools",
                "--no-access-log",
                "--log-level",
                "warning",
            ]
            env = {
                **os.environ,
                **db_env,
                "DB_MAX_CONNECTIONS": str(per_worker_pool),
                "APP_URL": self.base_url,
            }
        elif name == "laravel-rust":
            cwd = APPS_DIR / "laravel-rust"
            cmd = [
                str(cwd / "target" / "release" / "chirper-laravel-rust"),
                "serve",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ]
            env = {
                **os.environ,
                "APP_ENV": "production",
                "APP_DEBUG": "false",
                "APP_KEY": app_key,
                "APP_URL": self.base_url,
                "DB_CONNECTION": "mysql",
                "DATABASE_URL": (
                    f"mysql://{db_env['DB_USER']}:{db_env['DB_PASSWORD']}"
                    f"@{db_env['DB_HOST']}:{db_env['DB_PORT']}/{db_env['DB_DATABASE']}"
                ),
                "DB_MAX_CONNECTIONS": str(total_pool),
                "LOG_CHANNEL": "stderr",
                "LOG_LEVEL": "warning",
                "TOKIO_WORKER_THREADS": str(workers),
            }
        else:
            raise ValueError(f"Unknown server: {name}")

        self.cwd = cwd
        self.cmd = cmd
        self.env = env
        self.process = None

    def __enter__(self):
        self.process = subprocess.Popen(
            self.cmd,
            cwd=self.cwd,
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        for _ in range(100):
            if self.process.poll() is not None:
                err = self.process.stderr.read().decode("utf-8", errors="replace")
                sys.exit(f"{self.name} exited early:\n{err}")
            try:
                if fetch_status(f"{self.base_url}/up") == 200:
                    time.sleep(0.5)
                    return self
            except OSError:
                time.sleep(0.1)
        self.__exit__(None, None, None)
        sys.exit(f"{self.name} did not respond on {self.base_url}/up")

    def __exit__(self, *_):
        if self.process is not None and self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait()
            except ProcessLookupError:
                pass
        time.sleep(0.5)

    def rss_mb(self) -> float:
        return process_group_rss_mb(self.process.pid)


def verify_all_servers(port: int, db_env: dict, total_pool: int, app_key: str):
    print("Verifying identical responses across all servers...", flush=True)
    snapshots = {}
    for name in SERVERS:
        with RunningServer(name, 1, port, db_env, total_pool, app_key) as srv:
            up_status = fetch_status(f"{srv.base_url}/up")
            if up_status != 200:
                sys.exit(f"{name} /up returned {up_status}")
            s1, p1 = fetch_json(f"{srv.base_url}/api/v1/chirps")
            s2, p2 = fetch_json(f"{srv.base_url}/api/v1/chirps?page=2")
            s3, detail = fetch_json(f"{srv.base_url}/api/v1/chirps/1")
            s4, _ = fetch_json(f"{srv.base_url}/api/v1/chirps/999999")
            if (s1, s2, s3, s4) != (200, 200, 200, 404):
                sys.exit(f"{name} returned unexpected statuses: {(s1, s2, s3, s4)}")
            snapshots[name] = (p1, p2, detail)

    ref = snapshots["laravel-rust"]
    for name in SERVERS:
        if snapshots[name] != ref:
            sys.exit(f"Response mismatch between {name} and laravel-rust")
    print("All servers return identical JSON payloads.", flush=True)


def run_k6(base_url: str, profile: str, *, vus=None, duration=None, rate=None) -> dict:
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
        summary_path = pathlib.Path(tmp.name)
    try:
        env = {
            **os.environ,
            "BASE_URL": base_url,
            "PROFILE": profile,
            "REQUIRE_GZIP": "false",
        }
        if vus is not None:
            env["VUS"] = str(vus)
        if duration is not None:
            env["DURATION"] = duration
        if rate is not None:
            env["RATE"] = str(rate)

        proc = run_cmd(
            [
                "k6",
                "run",
                "--quiet",
                "--summary-trend-stats=min,med,avg,p(90),p(95),p(99),max",
                "--summary-export",
                str(summary_path),
                str(K6_SCRIPT),
            ],
            env=env,
            capture=True,
            check=False,
        )
        if proc.returncode != 0:
            sys.exit(f"k6 failed ({profile}):\n{proc.stdout}\n{proc.stderr}")
        summary = json.loads(summary_path.read_text())
    finally:
        summary_path.unlink(missing_ok=True)

    metrics = summary["metrics"]
    failed = metrics.get("http_req_failed", {}).get("passes", 0)
    checks_fails = metrics.get("checks", {}).get("fails", 0)
    dropped = metrics.get("dropped_iterations", {}).get("count", 0)
    if failed > 0 or checks_fails > 0:
        sys.exit(f"Load errors detected ({profile}): http_req_failed={failed}, checks_fails={checks_fails}")
    if profile == "steady" and dropped > 0:
        sys.exit(f"Steady profile had {dropped} dropped iterations")

    dur = metrics["http_req_duration"]
    return {
        "rps": round(metrics["http_reqs"]["rate"], 1),
        "requests": int(metrics["http_reqs"]["count"]),
        "p50_ms": round(dur["med"], 2),
        "p95_ms": round(dur["p(95)"], 2),
        "p99_ms": round(dur["p(99)"], 2),
        "dropped": int(dropped),
    }


def collect_versions(db_env: dict) -> dict:
    def py_pkg(venv_python: pathlib.Path, pkg: str) -> str:
        return run_cmd(
            [str(venv_python), "-c", f"from importlib.metadata import version; print(version('{pkg}'))"],
            capture=True,
        ).stdout.strip()

    fastapi_py = APPS_DIR / "fastapi" / ".venv" / "bin" / "python"
    xito_py = APPS_DIR / "xitoapi" / ".venv" / "bin" / "python"
    rustc_ver = run_cmd(["rustc", "--version"], cwd=APPS_DIR / "laravel-rust", capture=True).stdout.strip()
    k6_ver = run_cmd(["k6", "version"], capture=True).stdout.strip().splitlines()[0]
    mysql_ver = run_cmd(
        [
            "mysql",
            f"-h{db_env['DB_HOST']}",
            f"-P{db_env['DB_PORT']}",
            f"-u{db_env['DB_USER']}",
            f"-p{db_env['DB_PASSWORD']}",
            "-Nse",
            "SELECT VERSION();",
        ],
        capture=True,
    ).stdout.strip()

    return {
        "python": run_cmd([str(fastapi_py), "-c", "import platform; print(platform.python_version())"], capture=True).stdout.strip(),
        "xito": py_pkg(xito_py, "xito"),
        "xitoapi": py_pkg(xito_py, "xitoapi"),
        "xitosql": py_pkg(xito_py, "xitosql"),
        "fastapi": py_pkg(fastapi_py, "fastapi"),
        "sqlmodel": py_pkg(fastapi_py, "sqlmodel"),
        "sqlalchemy": py_pkg(fastapi_py, "sqlalchemy"),
        "aiomysql": py_pkg(fastapi_py, "aiomysql"),
        "uvicorn": py_pkg(fastapi_py, "uvicorn"),
        "uvloop": py_pkg(fastapi_py, "uvloop"),
        "laravel-rust": "0.1.0",
        "rustc": rustc_ver,
        "mysql": mysql_ver,
        "k6": k6_ver,
    }


def collect_machine() -> dict:
    info = {
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "cpus": os.cpu_count(),
    }
    if platform.system() == "Darwin":
        info["cpu"] = run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"], capture=True).stdout.strip()
        mem_bytes = int(run_cmd(["sysctl", "-n", "hw.memsize"], capture=True).stdout.strip())
        info["memory_gb"] = round(mem_bytes / (1024 ** 3), 1)
    elif pathlib.Path("/proc/cpuinfo").exists():
        for line in pathlib.Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                info["cpu"] = line.split(":", 1)[1].strip()
                break
    return info


def main():
    parser = argparse.ArgumentParser(description="Run the Chirper MySQL benchmark across XitoAPI, FastAPI, and Laravel Rust.")
    parser.add_argument("--workers", default="1,4", help="Comma-separated worker counts (default: 1,4)")
    parser.add_argument("--rounds", type=int, default=3, help="Measured rounds per server (default: 3)")
    parser.add_argument("--vus", type=int, default=60, help="Concurrent VUs for max throughput (default: 60)")
    parser.add_argument("--duration", default="15s", help="Duration per throughput run (default: 15s)")
    parser.add_argument("--steady-rate", type=int, default=50, help="Fixed RPS for steady latency test (default: 50)")
    parser.add_argument("--steady-duration", default="15s", help="Duration per steady latency run (default: 15s)")
    parser.add_argument("--pool", type=int, default=20, help="Total MySQL connections per app (default: 20)")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port for servers (default: 8000)")
    parser.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT, help="Output JSON path")
    args = parser.parse_args()

    worker_counts = [int(w.strip()) for w in args.workers.split(",") if w.strip()]
    db_env = {
        "DB_HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "DB_PORT": os.environ.get("DB_PORT", "3308"),
        "DB_USER": os.environ.get("DB_USER", "root"),
        "DB_PASSWORD": os.environ.get("DB_PASSWORD", "secret"),
        "DB_DATABASE": os.environ.get("DB_DATABASE", "chirper"),
    }
    app_key = "base64:" + base64.b64encode(secrets.token_bytes(32)).decode("ascii")

    ensure_mysql(db_env["DB_HOST"], int(db_env["DB_PORT"]), db_env["DB_USER"], db_env["DB_PASSWORD"], db_env["DB_DATABASE"])
    build_seconds = build_apps(measure_build_rounds=3)
    migrate_database(db_env, app_key)
    verify_all_servers(args.port, db_env, args.pool, app_key)

    runs = {}
    for workers in worker_counts:
        for turn in range(args.rounds):
            order = SERVERS[turn % len(SERVERS):] + SERVERS[:turn % len(SERVERS)]
            for name in order:
                with RunningServer(name, workers, args.port, db_env, args.pool, app_key) as srv:
                    run_k6(srv.base_url, "max", vus=20, duration="3s")
                    stats = run_k6(srv.base_url, "max", vus=args.vus, duration=args.duration)
                    rss = srv.rss_mb()
                runs.setdefault(f"{workers}/rps/{name}", []).append(stats["rps"])
                runs.setdefault(f"{workers}/p50_ms/{name}", []).append(stats["p50_ms"])
                runs.setdefault(f"{workers}/p95_ms/{name}", []).append(stats["p95_ms"])
                runs.setdefault(f"{workers}/p99_ms/{name}", []).append(stats["p99_ms"])
                runs.setdefault(f"{workers}/memory_mb/{name}", []).append(rss)
                print(
                    f"[max] workers={workers} round={turn + 1}/{args.rounds} {name:12} "
                    f"rps={stats['rps']:8.1f} p95={stats['p95_ms']:6.2f}ms rss={rss:5.1f}MB",
                    flush=True,
                )

    for turn in range(args.rounds):
        order = SERVERS[turn % len(SERVERS):] + SERVERS[:turn % len(SERVERS)]
        for name in order:
            with RunningServer(name, 1, args.port, db_env, args.pool, app_key) as srv:
                run_k6(srv.base_url, "max", vus=10, duration="3s")
                stats = run_k6(srv.base_url, "steady", rate=args.steady_rate, duration=args.steady_duration)
            runs.setdefault(f"steady/p50_ms/{name}", []).append(stats["p50_ms"])
            runs.setdefault(f"steady/p95_ms/{name}", []).append(stats["p95_ms"])
            runs.setdefault(f"steady/p99_ms/{name}", []).append(stats["p99_ms"])
            print(
                f"[steady {args.steady_rate} rps] round={turn + 1}/{args.rounds} {name:12} "
                f"p50={stats['p50_ms']:5.2f}ms p95={stats['p95_ms']:5.2f}ms p99={stats['p99_ms']:5.2f}ms",
                flush=True,
            )

    result = {
        "date": datetime.date.today().isoformat(),
        "benchmark": "Chirper MySQL JSON API (Laravel 2026 benchmark)",
        "source": {
            "reference": "https://github.com/laravel/laravel-framework-benchmarking-2026",
            "laravel_rust": "Copied from laravel/laravel-framework-benchmarking-2026 (apps/laravel-rust)",
            "xitoapi": "Implemented against the same schema, seed data, and JSON contract using XitoAPI + xitosql",
            "xitoapi_orm": "The same app as xitoapi with every database call through the xitosql ORM",
            "fastapi": "Implemented against the same schema, seed data, and JSON contract using FastAPI + SQLModel + aiomysql",
        },
        "machine": collect_machine(),
        "loadGenerator": "Local machine (same host as app and MySQL 8.4 Docker container)",
        "versions": collect_versions(db_env),
        "settings": {
            "workers": worker_counts,
            "dbPoolTotal": args.pool,
            "vus": args.vus,
            "duration": args.duration,
            "steadyRate": args.steady_rate,
            "steadyDuration": args.steady_duration,
            "rounds": args.rounds,
            "trafficMix": {
                "feed_latest": "50% GET /api/v1/chirps",
                "feed_next": "20% GET /api/v1/chirps?page=2",
                "feed_previous": "10% GET /api/v1/chirps?page=1",
                "chirp_detail": "20% GET /api/v1/chirps/{id} (80/20 hot-ID skew)",
            },
            "gzip": False,
            "dbTls": True,
        },
        "method": (
            "Each round starts a fresh server in rotated order, verifies identical JSON payloads against "
            "Laravel Rust, warms up for 3s, and runs k6 with Laravel's 2026 Chirper traffic mix. "
            "All servers share the same MySQL 8.4 database (10 authors, 200 chirps), connect over "
            "TLS, run read queries in autocommit mode with zero per-request ROLLBACKs, and share the same "
            "total connection budget (DB_MAX_CONNECTIONS split across multi-process workers). "
            "Zero HTTP failures and 100% response validation checks are required."
        ),
        "buildSeconds": build_seconds,
        "median": {key: round(statistics.median(values), 2) for key, values in runs.items()},
        "runs": runs,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(f"\nWrote {args.out}", flush=True)


if __name__ == "__main__":
    main()
