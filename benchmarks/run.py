"""Run the load test end to end and write benchmarks/results/RESULTS.md.

    DATABASE_URL=postgresql://.../metricmind_bench python benchmarks/run.py --users 50 --duration 60

Steps: make a temporary RSA key pair and a token with the Read scope, start the
API (PostgreSQL backend, AUTH_MODE=local so JWT checks are part of every
request), run Locust headless, then turn its CSV output into a Markdown table.
"""

from __future__ import annotations

import argparse
import csv
import os
import platform
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks" / "results"


def make_keys_and_token() -> tuple[str, str]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = (
        private.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": "bench",
            "iss": "metricmind-local",
            "aud": "metricmind",
            "iat": now,
            "exp": now + timedelta(hours=2),
            "scope": ["metricmind.Read"],
        },
        private,
        algorithm="RS256",
    )
    return public_pem, token


def wait_until_ready(url: str, timeout: float = 30) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if urllib.request.urlopen(url, timeout=2).status == 200:
                return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("API did not start")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--users", type=int, default=50)
    parser.add_argument("--spawn-rate", type=int, default=10)
    parser.add_argument("--duration", type=int, default=60, help="seconds")
    parser.add_argument("--workers", type=int, default=2, help="uvicorn worker processes")
    parser.add_argument("--port", type=int, default=8077)
    args = parser.parse_args()

    public_pem, token = make_keys_and_token()
    env = {
        **os.environ,
        "DB_BACKEND": "postgres",
        "AUTH_MODE": "local",
        "LOCAL_JWT_PUBLIC_KEY": public_pem,
        "LOG_LEVEL": "WARNING",
        "TODAY": os.getenv("TODAY", "2026-12-04"),
    }
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--port",
            str(args.port),
            "--workers",
            str(args.workers),
            "--log-level",
            "warning",
            "--no-access-log",
        ],
        cwd=ROOT,
        env=env,
    )
    try:
        wait_until_ready(f"http://127.0.0.1:{args.port}/health/ready")
        RESULTS.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "locust",
                "-f",
                str(ROOT / "benchmarks" / "locustfile.py"),
                "--headless",
                "-u",
                str(args.users),
                "-r",
                str(args.spawn_rate),
                "-t",
                f"{args.duration}s",
                "--host",
                f"http://127.0.0.1:{args.port}",
                "--csv",
                str(RESULTS / "locust"),
                "--only-summary",
            ],
            env={**env, "BENCH_TOKEN": token},
            check=False,
        )
    finally:
        server.terminate()
        server.wait(10)

    write_markdown(args)
    print((RESULTS / "RESULTS.md").read_text())
    return 0


def write_markdown(args) -> None:
    with open(RESULTS / "locust_stats.csv") as f:
        rows = list(csv.DictReader(f))
    db_rows = os.getenv("BENCH_ROWS", "219,160")
    lines = [
        "# Benchmark results",
        "",
        f"Run on {datetime.now().strftime('%Y-%m-%d')} with `python benchmarks/run.py --users {args.users} "
        f"--duration {args.duration} --workers {args.workers}`.",
        "",
        "**Test conditions**",
        "",
        f"- Machine: {os.cpu_count()} vCPU, {platform.system()} {platform.machine()}, "
        f"Python {platform.python_version()}",
        f"- API: uvicorn with {args.workers} workers, PostgreSQL 16 + pgvector on the same machine",
        f"- Data: 40 cities, {db_rows} daily rows (15 years, `python -m scripts.seed --years 15`)",
        "- Every request carries a JWT that is verified (RS256) and checked for the Read scope",
        f"- Load: {args.users} concurrent Locust users, 0.05–0.2 s think time, {args.duration} s, "
        "load generator on the same machine",
        "",
        "| Endpoint | Requests | Failures | Req/s | P50 (ms) | P95 (ms) | P99 (ms) | Max (ms) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        name = "**All requests**" if r["Name"] == "Aggregated" else f"`{r['Name']}`"
        lines.append(
            f"| {name} | {r['Request Count']} | {r['Failure Count']} | {float(r['Requests/s']):.1f} | "
            f"{r['50%']} | {r['95%']} | {r['99%']} | {float(r['Max Response Time']):.0f} |"
        )
    lines += ["", "Locust rounds percentiles, so small values are shown to the nearest few milliseconds."]
    (RESULTS / "RESULTS.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
