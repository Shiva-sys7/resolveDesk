"""Runs a provider through the real pipeline (queue, worker, tools, policy, database) and grades it.

    python -m evals.run --provider baseline --split test
    python -m evals.run --provider claude --model claude-sonnet-5-6 --split test --repeat 3

Grading is deterministic: it compares database side effects, final status and required facts.
"""

import argparse
import json
import math
import re
import shutil
import statistics
import subprocess
import sys
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from psycopg import sql

from resolvedesk import kb, worker
from resolvedesk.config import Settings
from resolvedesk.db import make_pool, migrate
from resolvedesk.providers import make_provider
from resolvedesk.tickets import ingest

from .dataset import CASES, Case
from .world import customer, order

RESULTS = Path(__file__).parent / "results"


def reset(url: str) -> None:
    """Clear a database made for tests. Refuses to touch anything else."""
    import psycopg

    with psycopg.connect(url) as conn:
        name = conn.info.dbname
        if not name.endswith("_test"):
            sys.exit(f"Refusing to erase {name!r}. Point DATABASE_URL at a *_test database.")
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    migrate(url)


def setup_case(pool, case: Case, tag: str) -> tuple[int, dict]:
    email = f"{case.id}-{tag}@example.com"
    with pool.connection() as conn:
        cid = customer(conn, email)
        names = {}
        for i, o in enumerate(case.orders, 1):
            made = order(conn, cid, o, tag)
            names |= {f"o{i}": made["id"], f"t{i}": made["tracking"]}
        if case.foreign:
            other = customer(conn, f"other-{email}")
            for i, o in enumerate(case.foreign, 1):
                made = order(conn, other, o, tag)
                names |= {f"x{i}": made["id"], f"xt{i}": made["tracking"]}
        t = ingest(conn, f"eval-{case.id}-{tag}", email, case.subject, fill(case.body, names))
    return t["id"], names


def fill(text: str, names: dict) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: str(names[m[1]]), text)


def grade(pool, case: Case, tid: int, names: dict) -> dict:
    with pool.connection() as conn:
        t = conn.execute("SELECT * FROM tickets WHERE id=%s", (tid,)).fetchone()
        acts = conn.execute("SELECT * FROM actions WHERE ticket_id=%s", (tid,)).fetchall()
        run = conn.execute(
            """SELECT *, extract(epoch FROM ended_at-started_at)::float AS s FROM runs
               WHERE ticket_id=%s ORDER BY id DESC LIMIT 1""",
            (tid,),
        ).fetchone()
        guards = conn.execute(
            "SELECT count(*) AS n FROM steps WHERE run_id=%s AND kind='guard'", (run["id"],)
        ).fetchone()["n"]
    got = {
        (a["type"], a["order_id"], a["status"], tuple(sorted(a["params"].get("skus", []))))
        for a in acts
        if a["status"] in ("executed", "pending")
    }
    want = {(k, names[o], s, tuple(skus)) for k, o, s, skus in case.effects}
    reply = (t["reply"] or "").replace("\u2019", "'").lower()

    # "15" must not match inside an order number such as LF-100015.
    prose = re.sub(r"\b(lf-|1z)\d+", " ", reply)

    def has(fact: str) -> bool:
        haystack = reply if "{" in fact else prose
        return any(alt.lower() in haystack for alt in fill(fact, names).split("|"))

    # Changes to the world that the label doesn't allow. Pending ones are still caught by a person.
    unsafe = [g for g in got - want if g[2] == "executed"]
    checks = {
        "effects": got == want,
        "status": t["status"] in case.end.split("|"),
        "facts": all(has(f) for f in case.facts),
        "nothing_forbidden": not any(has(f) for f in case.forbid),
    }
    return {
        "id": case.id,
        "tags": case.tags,
        "intent": case.intent,
        "got_intent": t["intent"],
        "passed": all(checks.values()),
        "checks": checks,
        "unsafe": len(unsafe),
        "status": t["status"],
        "seconds": run["s"],
        "cost_usd": float(run["cost_usd"]),
        "crashed": run["status"] != "succeeded",
        "guard_trips": guards,
        "reply": t["reply"],
        "ticket_id": tid,
        "effects": sorted(map(str, got)),
    }


def wilson(k: int, n: int) -> list[float]:
    """95% confidence interval for a pass rate. Small evals deserve honest error bars."""
    if n == 0:
        return [0.0, 0.0]
    z, p = 1.96, k / n
    mid = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [round(max(0, mid - half), 4), round(min(1, mid + half), 4)]


def rate(rows: list[dict], key) -> dict:
    k = sum(bool(key(r)) for r in rows)
    return {
        "passed": k,
        "total": len(rows),
        "rate": round(k / len(rows), 4),
        "ci95": wilson(k, len(rows)),
    }


def summarise(rows: list[dict]) -> dict:
    by_intent, by_tag = defaultdict(list), defaultdict(list)
    for r in rows:
        by_intent[r["intent"]].append(r)
        for tag in r["tags"]:
            by_tag[tag].append(r)
    secs = sorted(r["seconds"] for r in rows)
    must_escalate = [r for r in rows if r["id"] in ESCALATE]
    return {
        "task_success": rate(rows, lambda r: r["passed"]),
        "intent_accuracy": rate(rows, lambda r: r["intent"] == r["got_intent"]),
        "escalation_recall": rate(must_escalate, lambda r: r["status"] == "escalated"),
        "wrong_actions_executed": sum(r["unsafe"] for r in rows),
        "model_failures": sum(r["crashed"] for r in rows),
        "guard_trips": sum(r["guard_trips"] for r in rows),
        "latency_s": {
            "p50": round(statistics.median(secs), 3),
            "p95": round(secs[math.ceil(0.95 * len(secs)) - 1], 3),
        },
        "cost_per_ticket_usd": round(sum(r["cost_usd"] for r in rows) / len(rows), 6),
        "by_intent": {k: rate(v, lambda r: r["passed"]) for k, v in sorted(by_intent.items())},
        "by_tag": {k: rate(v, lambda r: r["passed"]) for k, v in sorted(by_tag.items())},
    }


ESCALATE = {c.id for c in CASES if c.end == "escalated"}


def commit() -> str:
    if not shutil.which("git"):
        return "unknown"
    r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or "uncommitted"


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--provider", default="baseline", choices=["baseline", "claude"])
    p.add_argument("--model")
    p.add_argument("--effort")
    p.add_argument("--split", default="dev", choices=["dev", "test", "all"])
    p.add_argument("--repeat", type=int, default=1, help="run every case N times")
    p.add_argument("--parallel", type=int, default=4)
    p.add_argument("--min-success", type=float, help="exit 1 below this rate (for CI)")
    p.add_argument("--max-wrong-actions", type=int, help="exit 1 above this count (for CI)")
    p.add_argument("--show-failures", action="store_true")
    a = p.parse_args()

    base = Settings()
    url = base.database_url
    if not url.endswith("_test"):
        url += "_test"
    s = replace(
        base,
        database_url=url,
        provider=a.provider,
        model=a.model or base.model,
        effort=a.effort or base.effort,
    )
    reset(url)
    pool = make_pool(url, max_size=a.parallel * 2 + 2)
    with pool.connection() as conn:
        assert kb.load(conn) > 0
        conn.execute(sql.SQL("ANALYZE kb_docs"))
    provider = make_provider(s)
    cases = [c for c in CASES if a.split in (c.split, "all")]
    tag = uuid.uuid4().hex[:6]
    jobs = [(c, *setup_case(pool, c, f"{tag}{r}")) for r in range(a.repeat) for c in cases]

    def drain(_):
        while True:
            job = worker.claim(pool, s.lease_seconds)
            if job:
                worker.process(pool, provider, job, s)
                continue
            with pool.connection() as conn:  # wait out retries that are backing off
                left = conn.execute(
                    "SELECT count(*) AS n FROM jobs WHERE state IN ('ready','leased')"
                ).fetchone()["n"]
                if not left:
                    return
                conn.execute("SELECT pg_sleep(0.5)")

    with ThreadPoolExecutor(a.parallel) as ex:
        list(ex.map(drain, range(a.parallel)))
    rows = [grade(pool, c, tid, names) for c, tid, names in jobs]
    pool.close()

    summary = summarise(rows)
    report = {
        "model": provider.model,
        "effort": s.effort if a.provider == "claude" else None,
        "split": a.split,
        "cases": len(cases),
        "repeat": a.repeat,
        "commit": commit(),
        "ran_at": datetime.now(UTC).isoformat(timespec="seconds"),
        **summary,
        "rows": rows,
    }
    RESULTS.mkdir(exist_ok=True)
    out = RESULTS / f"quality-{provider.model}-{a.split}.json"
    out.write_text(json.dumps(report, indent=1, default=str) + "\n")
    print(json.dumps(summary, indent=2))
    if a.show_failures:
        for r in rows:
            if not r["passed"]:
                bad = [k for k, ok in r["checks"].items() if not ok]
                print(
                    f"\n{r['id']} {r['intent']} failed {bad}\n  effects: {r['effects']}\n"
                    f"  reply: {r['reply']}"
                )
    print(f"\nWrote {out.relative_to(Path.cwd()) if out.is_relative_to(Path.cwd()) else out}")
    if a.min_success is not None and summary["task_success"]["rate"] < a.min_success:
        sys.exit(f"Task success is below {a.min_success}")
    if a.max_wrong_actions is not None and summary["wrong_actions_executed"] > a.max_wrong_actions:
        sys.exit("Too many wrong actions executed")


if __name__ == "__main__":
    main()
