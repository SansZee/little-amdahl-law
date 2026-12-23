#!/usr/bin/env python3
"""
Automated end-to-end benchmark proving Little's Law (L = lambda * W)
against the single-node file server on port 3001.

Workflow per file (1kb, 100kb, 1mb, 10mb):
  1. ensure server is up (build + spawn Go binary if needed, probe /health)
  2. run Locust headless:  200 users, ramp 200/s, 60 s, constant concurrency
  3. parse stats CSV  ->  throughput lambda (Req/s) and mean latency W (s)
  4. compute L_predicted = lambda * W  vs  L_actual = users
  5. write results/summary.json and a markdown table

Usage:
  python run_benchmark.py                      # full run (defaults below)
  python run_benchmark.py --users 200 --run-time 60 --charts
  python run_benchmark.py --skip-server        # if server already running
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
FILES_DIR = ROOT / "files"
SERVER_DIR = ROOT / "server"
SERVER_BIN = SERVER_DIR / ".builds" / "server"
RESULTS_DIR = ROOT / "results"

BENCH_FILES = ["1kb.bin", "100kb.bin", "1mb.bin", "10mb.bin"]

LOCUST_INTERVAL_S = 0.01  # nominal constant-concurrency gap between requests


def run_locust(cmd: list[str], env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def locust_cmd_base() -> list[str]:
    return [sys.executable, "-m", "locust", "-f", str(ROOT / "locustfile.py")]


def run_distributed(
    master_cmd: list[str],
    worker_count: int,
    env: dict,
    history_path: Path,
    timeout: float = 90.0,
) -> None:
    """
    Run a Locust master + N worker processes so the HTTP client is not
    serialized onto a single CPU core by the GIL (200 user greenlets would
    otherwise bottleneck the measurement itself).
    """
    master = subprocess.Popen(
        master_cmd, cwd=str(ROOT), env=env,
        stdout=open(RESULTS_DIR / "locust_master.log", "a"),
        stderr=subprocess.STDOUT,
    )
    workers = []
    for _ in range(worker_count):
        wp = subprocess.Popen(
            locust_cmd_base() + [
                "--worker", "--master-host", "127.0.0.1", "--master-port", "5557",
                "--skip-log-setup", "--loglevel", "WARNING",
            ],
            cwd=str(ROOT), env=env,
            stdout=open(RESULTS_DIR / "locust_worker.log", "a"),
            stderr=subprocess.STDOUT,
        )
        workers.append(wp)

    try:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if master.poll() is not None:
                raise RuntimeError(
                    f"locust master exited early (code {master.returncode}); "
                    "see results/locust_master.log"
                )
            if history_path.exists():
                return
            time.sleep(0.5)
        raise RuntimeError(f"locust run did not start within {timeout:.0f}s")
    finally:
        master.wait()
        for wp in workers:
            wp.terminate()
        for wp in workers:
            try:
                wp.wait(timeout=10)
            except subprocess.TimeoutExpired:
                wp.kill()


def server_alive(host: str) -> bool:
    try:
        with urllib.request.urlopen(f"{host}/health", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def start_server() -> subprocess.Popen | None:
    if not SERVER_BIN.exists():
        print("[server] building binary ...")
        proc = subprocess.run(
            ["go", "build", "-o", str(SERVER_BIN), "."],
            cwd=str(SERVER_DIR),
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"go build failed:\n{proc.stderr}")
    print("[server] starting single-node server on :3001 ...")
    log = open(RESULTS_DIR / "server.log", "a")
    return subprocess.Popen(
        [str(SERVER_BIN)], cwd=str(ROOT), stdout=log, stderr=log
    )


def wait_server(host: str, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server_alive(host):
            print("[server] healthy.")
            return
        time.sleep(0.2)
    raise RuntimeError(f"server at {host} did not become healthy within {timeout}s")


def parse_stats_csv(prefix: str) -> dict:
    """Authoritative metrics from the Locust stats CSV (Aggregated row)."""
    stats_path = f"{prefix}_stats.csv"
    df = pd.read_csv(stats_path)
    row = df[df["Name"] == "Aggregated"].iloc[0]

    req_count = float(row["Request Count"])
    fail_count = float(row["Failure Count"])
    requests_s = float(row["Requests/s"])          # lambda (req/s)
    avg_ms = float(row["Average Response Time"])   # W in ms
    return {
        "request_count": int(req_count),
        "failure_count": int(fail_count),
        "error_rate_percent": float(fail_count / req_count * 100) if req_count else 0.0,
        "lambda_rps": requests_s,
        "W_ms": avg_ms,
        "W_sec": avg_ms / 1000.0,
    }

def parse_history_csv(prefix: str) -> dict:
    """Cross-check metrics from the per-second history CSV."""
    try:
        df = pd.read_csv(f"{prefix}_stats_history.csv")
    except FileNotFoundError:
        return {}
    if df.empty:
        return {}
    return {
        "hist_observation_count": int(len(df)),
        "hist_mean_rps": float(df["Requests/s"].mean()),
        "hist_mean_W_ms": float(df["Total Average Response Time"].mean()),
    }


def fmt(n: float) -> str:
    return f"{n:,.4f}"


def size_label(name: str) -> str:
    return {
        "1kb.bin": "1 KB",
        "100kb.bin": "100 KB",
        "1mb.bin": "1 MB",
        "10mb.bin": "10 MB",
    }[name]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--users", type=int, default=200, help="concurrency L (default 200)")
    parser.add_argument("--run-time", type=str, default="60s", help="duration per file")
    parser.add_argument("--spawn-rate", type=int, default=200, help="users spawned per second")
    parser.add_argument("--host", default="http://127.0.0.1:3001")
    parser.add_argument("--workers", type=int, default=0,
                        help="locust worker processes (0=auto max(4, users//25))")
    parser.add_argument("--skip-server", action="store_true", help="assume server already running")
    parser.add_argument("--charts", action="store_true", help="run generate_charts.py afterwards")
    args = parser.parse_args()

    worker_count = args.workers or max(4, args.users // 25)

    RESULTS_DIR.mkdir(exist_ok=True)
    env = dict(os.environ)

    server_proc = None
    try:
        if not args.skip_server:
            if not server_alive(args.host):
                server_proc = start_server()
                wait_server(args.host)
            else:
                print("[server] already running, reusing it.")

        records = []
        for bench_file in BENCH_FILES:
            src = FILES_DIR / bench_file
            if not src.is_file():
                raise RuntimeError(f"missing {src}; run generate_files.py first")
            size = src.stat().st_size
            stem = bench_file.removesuffix(".bin")
            prefix = str(RESULTS_DIR / f"stats_{stem}")

            print(f"\n=== benchmark {bench_file} ({size} bytes) | "
                  f"{args.users} users x {args.run_time} "
                  f"({worker_count} locust worker{'s' if worker_count > 1 else ''}) ===")

            env["TARGET_FILE"] = bench_file
            base = locust_cmd_base()
            common = [
                "--headless",
                "-u", str(args.users),
                "-r", str(args.spawn_rate),
                "--run-time", args.run_time,
                "--host", args.host,
                "--csv", prefix,
                "--csv-full-history",
                "--skip-log-setup",
                "--loglevel", "WARNING",
                "--html", f"{prefix}_report.html",
            ]
            if worker_count > 1:
                base += ["--master", "--expect-workers", str(worker_count)] + common
                history = Path(f"{prefix}_stats_history.csv")
                run_distributed(base, worker_count, env, history)
            else:
                proc = run_locust(base + common, env=env)
                if proc.returncode != 0:
                    print(proc.stdout[-3000:], proc.stderr[-3000:], sep="\n")
                    raise RuntimeError(f"locust failed for {bench_file} (code {proc.returncode})")

            stats = parse_stats_csv(prefix)
            stats.update(parse_history_csv(prefix))

            L_predicted = stats["lambda_rps"] * stats["W_sec"]
            L_actual = float(args.users)
            deviation = abs(L_predicted - L_actual) / L_actual * 100.0

            record = {
                "file": bench_file,
                "size_label": size_label(bench_file),
                "size_bytes": size,
                "users": args.users,
                "run_time": args.run_time,
                "L_actual": L_actual,
                "lambda_rps": stats["lambda_rps"],
                "W_ms": stats["W_ms"],
                "W_sec": stats["W_sec"],
                "L_predicted": L_predicted,
                "deviation_percent": deviation,
                "request_count": stats["request_count"],
                "failure_count": stats["failure_count"],
                "error_rate_percent": stats["error_rate_percent"],
                "hist_observation_count": stats.get("hist_observation_count", 0),
                "hist_mean_rps": stats.get("hist_mean_rps", float("nan")),
                "hist_mean_W_ms": stats.get("hist_mean_W_ms", float("nan")),
            }
            records.append(record)

            print(f"  req={record['request_count']:<7} fail={record['failure_count']:<5} "
                  f"err={record['error_rate_percent']:.3f}%")
            print(f"  lambda = {record['lambda_rps']:.4f} req/s | "
                  f"W = {record['W_ms']:.4f} ms = {record['W_sec']:.4f} s")
            print(f"  L_predicted = lambda*W = {L_predicted:.4f} vs L_actual = {L_actual:.0f} "
                  f"| deviation = {deviation:.2f}%")

    finally:
        if server_proc is not None:
            print("\n[server] shutting down single-node server.")
            server_proc.terminate()
            try:
                server_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server_proc.kill()

    summary_path = RESULTS_DIR / "summary.json"
    summary_path.write_text(
        json.dumps({"interval_s_between_requests": LOCUST_INTERVAL_S, "benchmarks": records}, indent=2)
    )
    print(f"\n[summary] saved to {summary_path}")
    print_table(records)

    if args.charts:
        sys.exit(subprocess.run(
            [sys.executable, str(ROOT / "generate_charts.py")], cwd=str(ROOT)
        ).returncode)


def print_table(records: list[dict]) -> None:
    header = "| Ukuran File | L Aktual | Throughput (λ) | Latensi (W) | λ × W | Error Rate | Deviasi |"
    sep = "|" + "---|" * 7
    print("\n" + header + "\n" + sep)
    for r in records:
        print(
            f"| {r['size_label']} | {r['L_actual']:.0f} | {r['lambda_rps']:.2f} req/s | "
            f"{r['W_ms']:.2f} ms | {r['L_predicted']:.2f} | {r['error_rate_percent']:.4f}% | "
            f"{r['deviation_percent']:.2f}% |"
        )


if __name__ == "__main__":
    main()