import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
XITO_DIR = ROOT / "apps" / "xitoapi"
RUST_DIR = ROOT / "apps" / "laravel-rust"
XITO_APP = XITO_DIR / "app.py"
RUST_HANDLER = RUST_DIR / "src" / "http" / "handlers" / "chirps.rs"


def run_cmd(cmd: list[str], cwd: Path) -> str:
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def has_competing_compiler() -> bool:
    for name in ("codon", "rustc", "cargo"):
        proc = subprocess.run(["pgrep", "-x", name], capture_output=True)
        if proc.returncode == 0:
            return True
    return False


def wait_for_quiet(max_wait_seconds: int = 180) -> None:
    deadline = time.monotonic() + max_wait_seconds
    while time.monotonic() < deadline:
        if not has_competing_compiler():
            return
        time.sleep(3)


def time_cmd(cmd: list[str], cwd: Path) -> tuple[float, tuple[float, float, float]]:
    wait_for_quiet()
    load_before = os.getloadavg()
    start = time.perf_counter()
    subprocess.run(cmd, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, check=True)
    elapsed = time.perf_counter() - start
    return round(elapsed, 3), tuple(round(x, 2) for x in load_before)


def machine_specs() -> dict[str, object]:
    specs: dict[str, object] = {
        "os": platform.system(),
        "arch": platform.machine(),
    }
    if platform.system() == "Darwin":
        specs["cpu"] = run_cmd(["sysctl", "-n", "machdep.cpu.brand_string"], ROOT)
        specs["cores"] = int(run_cmd(["sysctl", "-n", "hw.ncpu"], ROOT))
        mem_bytes = int(run_cmd(["sysctl", "-n", "hw.memsize"], ROOT))
        specs["memory_gb"] = round(mem_bytes / (1024 ** 3))
        specs["macos_version"] = run_cmd(["sw_vers", "-productVersion"], ROOT)
        specs["macos_build"] = run_cmd(["sw_vers", "-buildVersion"], ROOT)
    return specs


def tool_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    versions["rustc"] = run_cmd(["rustc", "--version"], RUST_DIR)
    versions["cargo"] = run_cmd(["cargo", "--version"], RUST_DIR)
    versions["python"] = run_cmd([str(XITO_DIR / ".venv" / "bin" / "python"), "--version"], XITO_DIR)
    codon_bin = Path.home() / ".cache" / "xito" / "codon-0.20.9" / "bin" / "codon"
    if codon_bin.exists():
        versions["codon"] = run_cmd([str(codon_bin), "--version"], XITO_DIR)
    meta = run_cmd(
        [
            str(XITO_DIR / ".venv" / "bin" / "python"),
            "-c",
            "import importlib.metadata as m; "
            "print(','.join(f'{p}={m.version(p)}' for p in ('xitoapi', 'xito', 'xitosql')))",
        ],
        XITO_DIR,
    )
    for part in meta.split(","):
        k, v = part.split("=", 1)
        versions[k] = v
    versions["laravel_rust"] = "0.1.0"
    return versions


def summarize(samples: list[dict[str, object]]) -> dict[str, object]:
    times = [float(s["seconds"]) for s in samples]
    return {
        "median_seconds": round(statistics.median(times), 2),
        "min_seconds": round(min(times), 2),
        "max_seconds": round(max(times), 2),
        "runs": samples,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure clean and one-line-change build times.")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    xito_bin = str(XITO_DIR / ".venv" / "bin" / "xito")
    xito_orig = XITO_APP.read_text()
    rust_orig = RUST_HANDLER.read_text()

    assert "PER_PAGE = 50" in xito_orig
    assert ".paginate(50)" in rust_orig

    results: dict[str, list[dict[str, object]]] = {
        "xito_clean": [],
        "xito_rebuild": [],
        "rust_clean": [],
        "rust_rebuild": [],
    }

    try:
        for i in range(1, args.runs + 1):
            page_val = 50 + i

            shutil.rmtree(XITO_DIR / "build", ignore_errors=True)
            XITO_APP.write_text(xito_orig)
            sec, load = time_cmd([xito_bin, "build", "app.py"], XITO_DIR)
            print(f"[run {i}/{args.runs}] xito clean: {sec:.2f}s (load {load})", flush=True)
            results["xito_clean"].append({"run": i, "seconds": sec, "load_avg": list(load)})

            XITO_APP.write_text(xito_orig.replace("PER_PAGE = 50", f"PER_PAGE = {page_val}", 1))
            sec, load = time_cmd([xito_bin, "build", "app.py"], XITO_DIR)
            print(f"[run {i}/{args.runs}] xito rebuild: {sec:.2f}s (load {load})", flush=True)
            results["xito_rebuild"].append({"run": i, "seconds": sec, "load_avg": list(load)})
            XITO_APP.write_text(xito_orig)

            RUST_HANDLER.write_text(rust_orig)
            run_cmd(["cargo", "clean"], RUST_DIR)
            sec, load = time_cmd(["cargo", "build", "--release", "--offline"], RUST_DIR)
            print(f"[run {i}/{args.runs}] laravel-rust clean: {sec:.2f}s (load {load})", flush=True)
            results["rust_clean"].append({"run": i, "seconds": sec, "load_avg": list(load)})

            RUST_HANDLER.write_text(rust_orig.replace(".paginate(50)", f".paginate({page_val})", 1))
            sec, load = time_cmd(["cargo", "build", "--release", "--offline"], RUST_DIR)
            print(f"[run {i}/{args.runs}] laravel-rust rebuild: {sec:.2f}s (load {load})", flush=True)
            results["rust_rebuild"].append({"run": i, "seconds": sec, "load_avg": list(load)})
            RUST_HANDLER.write_text(rust_orig)
    finally:
        XITO_APP.write_text(xito_orig)
        RUST_HANDLER.write_text(rust_orig)

    payload = {
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "runs": args.runs,
        "machine": machine_specs(),
        "tools": tool_versions(),
        "method": {
            "dependencies": "Pre-fetched before timing (uv sync + cached Codon 0.20.9 for XitoAPI; cargo fetch + --offline for Laravel Rust).",
            "clean": "All build artifacts removed before release compile (rm -rf build && xito build app.py; cargo clean && cargo build --release --offline).",
            "rebuild": "One-line handler change in chirps pagination (PER_PAGE in apps/xitoapi/app.py; .paginate(...) in apps/laravel-rust/src/http/handlers/chirps.rs) followed by release compile.",
        },
        "results": {
            "xitoapi": {
                "clean": summarize(results["xito_clean"]),
                "rebuild": summarize(results["xito_rebuild"]),
            },
            "laravel_rust": {
                "clean": summarize(results["rust_clean"]),
                "rebuild": summarize(results["rust_rebuild"]),
            },
        },
    }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
