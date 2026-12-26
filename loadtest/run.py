"""End-to-end load and crash test: real HTTP server, real worker processes, real Postgres.

python -m loadtest.run                     # throughput
python -m loadtest.run --kill-every 2      # SIGKILL a random worker every 2 seconds
"""

import argparse
import hashlib
import hmac
import json
import os
import random
import signal
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from evals.run import RESULTS, commit, reset
from evals.world import O, customer, order
from resolvedesk import kb
from resolvedesk.config import Settings
from resolvedesk.db import make_pool

PORT = 8099
BODIES = [
    "Where is my order {o}?",
    "Please refund the mug from {o}, it arrived broken.",
    "Please cancel {o}.",
    "How long do refunds take to arrive?",
]
ORDERS = [
    O("shipped", ("MUG-ENM",), shipped=3),
    O("delivered", ("MUG-ENM", "SOCK-WL"), delivered=4),
    O("processing", ("LAMP-HD",)),
    O("delivered", ("MUG-ENM",), delivered=9),
]


def pct(values: list[float], q: float) -> float:
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tickets", type=int, default=1000)
    p.add_argument("--clients", type=int, default=16)
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--model-ms", type=int, default=300, help="simulated latency per model call")
    p.add_argument("--kill-every", type=float, default=0)
    a = p.parse_args()

    base = Settings()
    url = base.database_url if base.database_url.endswith("_test") else base.database_url + "_test"
    reset(url)
    pool = make_pool(url, 4)
    payloads = []
    with pool.connection() as conn:
        kb.load(conn)
        for i in range(a.tickets):
            email = f"load{i}@example.com"
            o = order(conn, customer(conn, email), ORDERS[i % 4], "load")
            payloads.append(
                json.dumps(
                    {
                        "external_id": f"load-{i}",
                        "from_email": email,
                        "subject": "Load test",
                        "body": BODIES[i % 4].format(o=o["id"]),
                    }
                ).encode()
            )
    duplicates = random.Random(1).sample(payloads, a.tickets // 20)  # redelivered webhooks
    env = {
        **os.environ,
        "DATABASE_URL": url,
        "PROVIDER": "baseline",
        "BASELINE_LATENCY_MS": str(a.model_ms),
        "WORKER_THREADS": str(a.threads),
        "LEASE_SECONDS": "3" if a.kill_every else "120",
        # Crashes are injected at random, so one unlucky ticket may need several tries.
        "MAX_ATTEMPTS": "10" if a.kill_every else "3",
    }
    quiet = {"env": env, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    api = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "resolvedesk.api:app",
            "--port",
            str(PORT),
            "--log-level",
            "warning",
        ],
        **quiet,
    )

    def spawn() -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-m", "resolvedesk.worker"], **quiet)

    workers = [spawn() for _ in range(a.workers)]
    root = f"http://127.0.0.1:{PORT}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(root + "/readyz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)

        def post(body: bytes) -> float:
            ts = str(int(time.time()))
            sig = hmac.new(
                base.webhook_secret.encode(), ts.encode() + b"." + body, hashlib.sha256
            ).hexdigest()
            req = urllib.request.Request(
                root + "/webhooks/tickets",
                body,
                {"Content-Type": "application/json", "X-Timestamp": ts, "X-Signature": sig},
            )
            t = time.perf_counter()
            with urllib.request.urlopen(req, timeout=30) as r:
                assert r.status == 202
            return (time.perf_counter() - t) * 1000

        t0 = time.perf_counter()
        with ThreadPoolExecutor(a.clients) as ex:
            ack = list(ex.map(post, payloads + duplicates))
        ingest_s = time.perf_counter() - t0

        kills, next_kill = 0, time.perf_counter() + a.kill_every
        while True:
            with pool.connection() as conn:
                left = conn.execute(
                    "SELECT count(*) AS n FROM jobs WHERE state IN ('ready','leased')"
                ).fetchone()["n"]
            if not left:
                break
            if time.perf_counter() - t0 > 900:
                sys.exit(f"Timed out with {left} tickets left")
            if a.kill_every and time.perf_counter() > next_kill:
                i = random.randrange(len(workers))
                workers[i].send_signal(signal.SIGKILL)
                workers[i].wait()
                workers[i] = spawn()
                kills += 1
                next_kill = time.perf_counter() + a.kill_every
            time.sleep(0.1)
        total_s = time.perf_counter() - t0
    finally:
        for proc in [api, *workers]:
            proc.terminate()
        for proc in [api, *workers]:
            proc.wait()

    with pool.connection() as conn:
        one = lambda q: next(iter(conn.execute(q).fetchone().values()))  # noqa: E731
        out = {
            "commit": commit(),
            "cpu_cores": os.cpu_count(),
            "tickets": a.tickets,
            "worker_processes": a.workers,
            "threads_each": a.threads,
            "simulated_model_ms": a.model_ms,
            "webhook_ack_ms": {"p50": round(pct(ack, 0.5), 1), "p95": round(pct(ack, 0.95), 1)},
            "ingest_per_s": round(len(ack) / ingest_s, 1),
            "tickets_per_s": round(a.tickets / total_s, 1),
            "duplicate_webhooks_sent": len(duplicates),
            "tickets_stored": one("SELECT count(*) FROM tickets"),
            "tickets_finished": one("SELECT count(*) FROM tickets WHERE finished_at IS NOT NULL"),
            "tickets_dead": one("SELECT count(*) FROM jobs WHERE state='dead'"),
            "workers_killed": kills,
            "runs_interrupted": one("SELECT count(*) FROM runs WHERE status='superseded'"),
            "refunds_expected": len(range(1, a.tickets, 4)),
            "refund_actions_executed": one(
                "SELECT count(*) FROM actions WHERE type='refund' AND status='executed'"
            ),
            "cancellations_expected": len(range(2, a.tickets, 4)),
            "cancellations_executed": one(
                "SELECT count(*) FROM actions WHERE type='cancel_order' AND status='executed'"
            ),
            "overhead_ms_per_ticket": round(
                one(
                    """SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY s) FROM (
                     SELECT extract(epoch FROM r.ended_at-r.started_at)*1000
                       - sum(st.ms) FILTER (WHERE st.kind='model') AS s
                     FROM runs r JOIN steps st ON st.run_id=r.id WHERE r.status='succeeded'
                     GROUP BY r.id) x"""
                ),
                1,
            ),
        }
    pool.close()
    name = "load-crash" if a.kill_every else "load-throughput"
    (RESULTS / f"{name}.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=2))
    ok = (
        out["tickets_stored"] == out["tickets_finished"] == a.tickets
        and out["refund_actions_executed"] == out["refunds_expected"]
        and out["cancellations_executed"] == out["cancellations_expected"]
        and not out["tickets_dead"]
    )
    if not ok:
        sys.exit("Integrity check failed")


if __name__ == "__main__":
    main()
