import json
import pathlib
import sys

SERVERS = [
    ("xitoapi", "XitoAPI + xitosql"),
    ("xitoapi-orm", "XitoAPI + xitosql ORM"),
    ("laravel-rust", "Laravel Rust"),
    ("fastapi", "FastAPI + SQLModel"),
]


def fmt_range(values, digits=0):
    lo, hi = min(values), max(values)
    if digits == 0:
        return f"{lo:,.0f}–{hi:,.0f}"
    return f"{lo:.{digits}f}–{hi:.{digits}f}"


def render(data: dict) -> str:
    med = data["median"]
    runs = data["runs"]
    s = data["settings"]
    m = data["machine"]
    v = data["versions"]
    # Older results do not have every server.
    servers = [(key, title) for key, title in SERVERS if f"steady/p50_ms/{key}" in med]

    lines = [
        f"# Chirper Benchmark Results ({data['date']})",
        "",
        f"- **Machine:** {m.get('cpu', m.get('arch'))}, {m.get('cpus')} cores, {m.get('memory_gb', '?')} GB RAM ({m.get('os')})",
        f"- **Load generator:** {data['loadGenerator']}",
        f"- **Workload:** {data['benchmark']} (`{s['vus']}` VUs, `{s['duration']}` per run, `{s['rounds']}` rounds; steady latency at `{s['steadyRate']}` req/s for `{s['steadyDuration']}`)",
        f"- **Database:** MySQL `{v['mysql']}`, total pool `{s['dbPoolTotal']}` connections per server",
        "",
    ]

    for workers in s["workers"]:
        label = "1 worker" if workers == 1 else f"{workers} workers"
        lines += [
            f"## Max throughput ({label})",
            "",
            "| Server | Req/s (median) | Req/s (range) | p50 (ms) | p95 (ms) | p99 (ms) | RSS (MB) |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for key, title in servers:
            rps = med[f"{workers}/rps/{key}"]
            rps_rng = fmt_range(runs[f"{workers}/rps/{key}"], 0)
            p50 = med[f"{workers}/p50_ms/{key}"]
            p95 = med[f"{workers}/p95_ms/{key}"]
            p99 = med[f"{workers}/p99_ms/{key}"]
            rss = med[f"{workers}/memory_mb/{key}"]
            lines.append(f"| {title} | {rps:,.1f} | {rps_rng} | {p50:.2f} | {p95:.2f} | {p99:.2f} | {rss:.1f} |")
        lines.append("")

    lines += [
        f"## Steady-state latency ({s['steadyRate']} req/s, 1 worker)",
        "",
        "| Server | p50 (ms) | p95 (ms) | p99 (ms) |",
        "|---|---:|---:|---:|",
    ]
    for key, title in servers:
        p50 = med[f"steady/p50_ms/{key}"]
        p95 = med[f"steady/p95_ms/{key}"]
        p99 = med[f"steady/p99_ms/{key}"]
        lines.append(f"| {title} | {p50:.2f} | {p95:.2f} | {p99:.2f} |")
    lines.append("")

    lines += [
        "## Versions",
        "",
        "| Component | Version |",
        "|---|---|",
    ]
    for comp, ver in v.items():
        lines.append(f"| {comp} | `{ver}` |")
    lines.append("")

    return "\n".join(lines)


def main():
    path = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path("results/results.json")
    data = json.loads(path.read_text())
    report = render(data)
    if len(sys.argv) > 2:
        pathlib.Path(sys.argv[2]).write_text(report)
    else:
        print(report)


if __name__ == "__main__":
    main()
