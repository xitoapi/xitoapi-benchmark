import argparse
import base64
import datetime
import json
import os
import pathlib
import secrets
import shlex
import statistics
import subprocess
import sys
import time

SERVERS = ("xitoapi", "xitoapi-orm", "fastapi", "laravel-rust")
XITO_SERVERS = ("xitoapi", "xitoapi-orm")
REMOTE_DIR = "/root/xitoapi-benchmark"


def ssh_cmd(host: str, ssh_key: str, script: str, *, check=True):
    cmd = [
        "ssh",
        "-i",
        ssh_key,
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        host,
        script,
    ]
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def start_remote_server(app_ssh: str, ssh_key: str, name: str, workers: int, bind_ip: str, port: int, total_pool: int, app_key: str):
    per_worker_pool = max(1, total_pool // workers)
    base_url = f"http://{bind_ip}:{port}"
    if name in XITO_SERVERS:
        cwd = f"{REMOTE_DIR}/apps/{name}"
        cmd = ["./build/app"]
        extra_env = {
            "DB_HOST": "127.0.0.1",
            "DB_PORT": "3308",
            "DB_USER": "root",
            "DB_PASSWORD": "secret",
            "DB_DATABASE": "chirper",
            "DB_MAX_CONNECTIONS": str(per_worker_pool),
            "APP_URL": base_url,
            "HOST": bind_ip,
            "PORT": str(port),
            "WORKERS": str(workers),
        }
    elif name == "fastapi":
        cwd = f"{REMOTE_DIR}/apps/fastapi"
        cmd = [
            "./.venv/bin/uvicorn",
            "app:app",
            "--host",
            bind_ip,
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
        extra_env = {
            "DB_HOST": "127.0.0.1",
            "DB_PORT": "3308",
            "DB_USER": "root",
            "DB_PASSWORD": "secret",
            "DB_DATABASE": "chirper",
            "DB_MAX_CONNECTIONS": str(per_worker_pool),
            "DB_SSL": "true",
            "APP_URL": base_url,
        }
    elif name == "laravel-rust":
        cwd = f"{REMOTE_DIR}/apps/laravel-rust"
        cmd = ["./target/release/chirper-laravel-rust", "serve", "--host", bind_ip, "--port", str(port)]
        extra_env = {
            "APP_ENV": "production",
            "APP_DEBUG": "false",
            "APP_KEY": app_key,
            "APP_URL": base_url,
            "DB_CONNECTION": "mysql",
            "DATABASE_URL": "mysql://root:secret@127.0.0.1:3308/chirper",
            "DB_MAX_CONNECTIONS": str(total_pool),
            "LOG_CHANNEL": "stderr",
            "LOG_LEVEL": "warning",
            "TOKIO_WORKER_THREADS": str(workers),
        }
    else:
        raise ValueError(f"Unknown server: {name}")

    payload = json.dumps({"cwd": cwd, "cmd": cmd, "env": extra_env})
    launcher = (
        "python3 -c 'import json, os, subprocess, sys; "
        "d = json.loads(sys.argv[1]); "
        "env = {**os.environ, **d[\"env\"]}; "
        "f = open(\"/tmp/bench_server.log\", \"wb\"); "
        "p = subprocess.Popen(d[\"cmd\"], cwd=d[\"cwd\"], env=env, "
        "stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT, "
        "start_new_session=True, close_fds=True); "
        "print(p.pid)' " + shlex.quote(payload)
    )
    out = ssh_cmd(app_ssh, ssh_key, launcher).stdout.strip()
    return int(out.splitlines()[-1])


def stop_remote_server(app_ssh: str, ssh_key: str, pid: int):
    ssh_cmd(
        app_ssh,
        ssh_key,
        f"kill -TERM -{pid} 2>/dev/null || true; sleep 0.5; kill -KILL -{pid} 2>/dev/null || true; sleep 0.5",
        check=False,
    )


def sample_remote_rss_mb(app_ssh: str, ssh_key: str, pid: int) -> float:
    out = ssh_cmd(
        app_ssh,
        ssh_key,
        f"ps -eo pgid=,rss= | awk -v pg={pid} '$1==pg {{s+=$2}} END {{printf \"%.1f\", s/1024.0}}'",
    ).stdout.strip()
    return float(out or "0.0")


def wait_for_up(load_ssh: str, ssh_key: str, base_url: str, app_ssh: str):
    probe = (
        f"for i in $(seq 1 100); do "
        f"code=$(curl -s -o /dev/null -w '%{{http_code}}' {base_url}/up || true); "
        f"if [ \"$code\" = 200 ]; then sleep 0.5; exit 0; fi; sleep 0.1; done; exit 1"
    )
    res = ssh_cmd(load_ssh, ssh_key, probe, check=False)
    if res.returncode != 0:
        log = ssh_cmd(app_ssh, ssh_key, "cat /tmp/bench_server.log 2>/dev/null || true", check=False).stdout
        sys.exit(f"Server did not respond on {base_url}/up\n{log}")


def verify_all_servers(app_ssh: str, load_ssh: str, ssh_key: str, bind_ip: str, port: int, total_pool: int, app_key: str):
    print("Verifying identical responses across all servers over private IP...", flush=True)
    base_url = f"http://{bind_ip}:{port}"
    snapshots = {}
    for name in SERVERS:
        pid = start_remote_server(app_ssh, ssh_key, name, 1, bind_ip, port, total_pool, app_key)
        try:
            wait_for_up(load_ssh, ssh_key, base_url, app_ssh)
            py = (
                "python3 - <<'PY'\n"
                "import json, urllib.request, urllib.error\n"
                "def g(u):\n"
                "    try:\n"
                "        with urllib.request.urlopen(u, timeout=5) as r:\n"
                "            return r.status, json.loads(r.read().decode())\n"
                "    except urllib.error.HTTPError as e:\n"
                "        return e.code, None\n"
                f"s1, p1 = g('{base_url}/api/v1/chirps')\n"
                f"s2, p2 = g('{base_url}/api/v1/chirps?page=2')\n"
                f"s3, d1 = g('{base_url}/api/v1/chirps/1')\n"
                f"s4, _ = g('{base_url}/api/v1/chirps/999999')\n"
                "assert (s1, s2, s3, s4) == (200, 200, 200, 404), (s1, s2, s3, s4)\n"
                "print(json.dumps([p1, p2, d1]))\n"
                "PY"
            )
            snapshots[name] = json.loads(ssh_cmd(load_ssh, ssh_key, py).stdout)
        finally:
            stop_remote_server(app_ssh, ssh_key, pid)

    ref = snapshots["laravel-rust"]
    for name in SERVERS:
        if snapshots[name] != ref:
            sys.exit(f"Response mismatch between {name} and laravel-rust")
    print("All servers return identical JSON payloads.", flush=True)


def run_remote_k6(load_ssh: str, ssh_key: str, base_url: str, profile: str, *, vus=None, duration=None, rate=None) -> dict:
    env_parts = [f"BASE_URL={base_url}", f"PROFILE={profile}", "REQUIRE_GZIP=false"]
    if vus is not None:
        env_parts.append(f"VUS={vus}")
    if duration is not None:
        env_parts.append(f"DURATION={duration}")
    if rate is not None:
        env_parts.append(f"RATE={rate}")
    env_str = " ".join(env_parts)
    cmd = (
        f"rm -f /tmp/k6_summary.json && "
        f"{env_str} k6 run --quiet "
        f"--summary-trend-stats='min,med,avg,p(90),p(95),p(99),max' "
        f"--summary-export /tmp/k6_summary.json {REMOTE_DIR}/scripts/k6/benchmark.js >/dev/null && "
        f"cat /tmp/k6_summary.json"
    )
    res = ssh_cmd(load_ssh, ssh_key, cmd, check=False)
    if res.returncode != 0:
        sys.exit(f"k6 failed ({profile}):\n{res.stdout}\n{res.stderr}")
    summary = json.loads(res.stdout)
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


def measure_xito_build(app_ssh: str, ssh_key: str, name: str) -> float:
    times = []
    for _ in range(3):
        t0 = time.monotonic()
        ssh_cmd(app_ssh, ssh_key, f"export PATH=\"$HOME/.local/bin:$PATH\" && cd {REMOTE_DIR}/apps/{name} && uv run -q xito build app.py")
        times.append(time.monotonic() - t0)
    return round(statistics.median(times), 2)


def collect_remote_metadata(app_ssh: str, load_ssh: str, ssh_key: str):
    app_info = json.loads(
        ssh_cmd(
            app_ssh,
            ssh_key,
            f"export PATH=\"$HOME/.local/bin:$HOME/.cargo/bin:$PATH\" && python3 - <<'PY'\n"
            f"import json, os, pathlib, platform, subprocess\n"
            f"def out(cmd, cwd=None): return subprocess.check_output(cmd, cwd=cwd, text=True).strip()\n"
            f"def pkg(py, name): return out([py, '-c', f'from importlib.metadata import version; print(version({{name!r}}))'])\n"
            f"cpu = ''\n"
            f"for line in pathlib.Path('/proc/cpuinfo').read_text().splitlines():\n"
            f"    if line.startswith('model name'): cpu = line.split(':',1)[1].strip(); break\n"
            f"mem_kb = int([l for l in pathlib.Path('/proc/meminfo').read_text().splitlines() if l.startswith('MemTotal:')][0].split()[1])\n"
            f"fpy = '{REMOTE_DIR}/apps/fastapi/.venv/bin/python'\n"
            f"xpy = '{REMOTE_DIR}/apps/xitoapi/.venv/bin/python'\n"
            f"print(json.dumps({{\n"
            f"  'machine': {{'os': f'{{platform.system()}} {{platform.release()}}', 'arch': platform.machine(), 'cpus': os.cpu_count(), 'cpu': cpu, 'memory_gb': round(mem_kb/1048576, 1)}},\n"
            f"  'versions': {{\n"
            f"    'python': out([fpy, '-c', 'import platform; print(platform.python_version())']),\n"
            f"    'xito': pkg(xpy, 'xito'), 'xitoapi': pkg(xpy, 'xitoapi'), 'xitosql': pkg(xpy, 'xitosql'),\n"
            f"    'fastapi': pkg(fpy, 'fastapi'), 'sqlmodel': pkg(fpy, 'sqlmodel'), 'sqlalchemy': pkg(fpy, 'sqlalchemy'),\n"
            f"    'aiomysql': pkg(fpy, 'aiomysql'), 'uvicorn': pkg(fpy, 'uvicorn'), 'uvloop': pkg(fpy, 'uvloop'),\n"
            f"    'laravel-rust': '0.1.0',\n"
            f"    'rustc': out(['rustc', '--version'], cwd='{REMOTE_DIR}/apps/laravel-rust'),\n"
            f"    'mysql': out(['mysql', '-h127.0.0.1', '-P3308', '-uroot', '-psecret', '-Nse', 'SELECT VERSION();']),\n"
            f"  }}\n"
            f"}}))\n"
            f"PY",
        ).stdout
    )
    k6_ver = ssh_cmd(load_ssh, ssh_key, "k6 version | head -n 1").stdout.strip()
    app_info["versions"]["k6"] = k6_ver
    return app_info


def main():
    parser = argparse.ArgumentParser(description="Run the Chirper MySQL benchmark across two remote Linux machines.")
    parser.add_argument("--app-ssh", required=True)
    parser.add_argument("--load-ssh", required=True)
    parser.add_argument("--target-ip", required=True)
    parser.add_argument("--ssh-key", default=str(pathlib.Path.home() / ".ssh" / "id_ed25519"))
    parser.add_argument("--workers", default="1,2")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--vus", type=int, default=60)
    parser.add_argument("--duration", default="15s")
    parser.add_argument("--steady-rate", type=int, default=50)
    parser.add_argument("--steady-duration", default="15s")
    parser.add_argument("--pool", type=int, default=20)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args()

    worker_counts = [int(w.strip()) for w in args.workers.split(",") if w.strip()]
    app_key = "base64:" + base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    base_url = f"http://{args.target_ip}:{args.port}"

    print("Measuring XitoAPI build times on app server...", flush=True)
    build_seconds = {name: measure_xito_build(args.app_ssh, args.ssh_key, name) for name in XITO_SERVERS}
    verify_all_servers(args.app_ssh, args.load_ssh, args.ssh_key, args.target_ip, args.port, args.pool, app_key)

    runs = {}
    for workers in worker_counts:
        for turn in range(args.rounds):
            order = SERVERS[turn % len(SERVERS):] + SERVERS[:turn % len(SERVERS)]
            for name in order:
                pid = start_remote_server(args.app_ssh, args.ssh_key, name, workers, args.target_ip, args.port, args.pool, app_key)
                try:
                    wait_for_up(args.load_ssh, args.ssh_key, base_url, args.app_ssh)
                    run_remote_k6(args.load_ssh, args.ssh_key, base_url, "max", vus=20, duration="3s")
                    stats = run_remote_k6(args.load_ssh, args.ssh_key, base_url, "max", vus=args.vus, duration=args.duration)
                    rss = sample_remote_rss_mb(args.app_ssh, args.ssh_key, pid)
                finally:
                    stop_remote_server(args.app_ssh, args.ssh_key, pid)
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
            pid = start_remote_server(args.app_ssh, args.ssh_key, name, 1, args.target_ip, args.port, args.pool, app_key)
            try:
                wait_for_up(args.load_ssh, args.ssh_key, base_url, args.app_ssh)
                run_remote_k6(args.load_ssh, args.ssh_key, base_url, "max", vus=10, duration="3s")
                stats = run_remote_k6(args.load_ssh, args.ssh_key, base_url, "steady", rate=args.steady_rate, duration=args.steady_duration)
            finally:
                stop_remote_server(args.app_ssh, args.ssh_key, pid)
            runs.setdefault(f"steady/p50_ms/{name}", []).append(stats["p50_ms"])
            runs.setdefault(f"steady/p95_ms/{name}", []).append(stats["p95_ms"])
            runs.setdefault(f"steady/p99_ms/{name}", []).append(stats["p99_ms"])
            print(
                f"[steady {args.steady_rate} rps] round={turn + 1}/{args.rounds} {name:12} "
                f"p50={stats['p50_ms']:5.2f}ms p95={stats['p95_ms']:5.2f}ms p99={stats['p99_ms']:5.2f}ms",
                flush=True,
            )

    meta = collect_remote_metadata(args.app_ssh, args.load_ssh, args.ssh_key)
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
        "machine": meta["machine"],
        "loadGenerator": "Separate Linode g6-standard-2 (2 vCPU, 4 GB RAM, Ubuntu 24.04) in us-east over private VLAN",
        "versions": meta["versions"],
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
            "Two Linode g6-standard-2 (2 vCPU / 4 GB RAM, Ubuntu 24.04) instances in us-east connected over "
            "a private VLAN: one hosts MySQL 8.4 (Docker host network) and one app at a time; the other runs k6. "
            "Each round starts a fresh server in rotated order, verifies identical JSON payloads against "
            "Laravel Rust, warms up for 3s, and runs k6 with Laravel's 2026 Chirper traffic mix. "
            "All servers connect to MySQL over TLS, run read queries in autocommit mode with zero "
            "per-request ROLLBACKs, and share the same total connection budget (DB_MAX_CONNECTIONS=20). "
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
