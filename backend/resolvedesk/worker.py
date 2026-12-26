"""Leases tickets from Postgres and runs the agent. Safe to run many copies and to kill any."""

import logging
import random
import signal
import threading

from psycopg import Connection
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from . import agent
from .config import Settings, settings
from .db import make_pool, migrate
from .pricing import Usage, cost_usd
from .providers import make_provider
from .providers.base import PermanentError, Provider
from .tools import Toolbox

log = logging.getLogger("resolvedesk.worker")


class LeaseLost(Exception):
    """Another worker owns this ticket now. Stop without writing anything."""


def claim(pool: ConnectionPool, lease_seconds: float) -> dict | None:
    with pool.connection() as conn:
        return conn.execute(
            """UPDATE jobs SET state = 'leased', attempts = attempts + 1,
                      lease_until = now() + make_interval(secs => %s)
               WHERE ticket_id = (
                 SELECT ticket_id FROM jobs
                 WHERE (state = 'ready' AND run_after <= now())
                    OR (state = 'leased' AND lease_until < now())
                 ORDER BY run_after FOR UPDATE SKIP LOCKED LIMIT 1)
               RETURNING ticket_id, attempts""",
            (lease_seconds,),
        ).fetchone()


def _hold(conn: Connection, job: dict, lease_seconds: float) -> None:
    """Extend the lease, or raise if it was lost. `attempts` is the fencing token."""
    cur = conn.execute(
        """UPDATE jobs SET lease_until = now() + make_interval(secs => %s)
           WHERE ticket_id = %s AND attempts = %s AND state = 'leased'""",
        (lease_seconds, job["ticket_id"], job["attempts"]),
    )
    if cur.rowcount == 0:
        raise LeaseLost


def process(pool: ConnectionPool, provider: Provider, job: dict, s: Settings) -> None:
    tid, attempt = job["ticket_id"], job["attempts"]
    if attempt > s.max_attempts:  # earlier attempts died without reporting back
        _fail(pool, job, None, "Worker crashed repeatedly", s, retry=False)
        return
    with pool.connection() as conn:
        _hold(conn, job, s.lease_seconds)
        conn.execute(
            "UPDATE runs SET status='superseded', ended_at=now() "
            "WHERE ticket_id=%s AND status='running'",
            (tid,),
        )
        ticket = conn.execute(
            "UPDATE tickets SET status='processing' WHERE id=%s RETURNING *", (tid,)
        ).fetchone()
        customer = conn.execute(
            "SELECT id FROM customers WHERE email=%s", (ticket["from_email"],)
        ).fetchone()
        prior = conn.execute(
            "SELECT * FROM actions WHERE ticket_id=%s ORDER BY id", (tid,)
        ).fetchall()
        run_id = conn.execute(
            "INSERT INTO runs (ticket_id, attempt, model) VALUES (%s,%s,%s) RETURNING id",
            (tid, attempt, provider.model),
        ).fetchone()["id"]

    def trace(kind: str, name: str, inp: object, out: object, ms: int, u: Usage) -> None:
        with pool.connection() as conn:
            _hold(conn, job, s.lease_seconds)
            conn.execute(
                "INSERT INTO steps (run_id, kind, name, input, output, ms) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (run_id, kind, name, Jsonb(inp), Jsonb(out), ms),
            )
            if kind == "model":
                conn.execute(
                    """UPDATE runs SET input_tokens = input_tokens + %s,
                         output_tokens = output_tokens + %s,
                         cache_read_tokens = cache_read_tokens + %s,
                         cache_write_tokens = cache_write_tokens + %s,
                         cost_usd = cost_usd + %s WHERE id = %s""",
                    (
                        u.input,
                        u.output,
                        u.cache_read,
                        u.cache_write,
                        cost_usd(provider.model, u),
                        run_id,
                    ),
                )

    box = Toolbox(
        pool,
        tid,
        customer["id"] if customer else None,
        fence=lambda conn: _hold(conn, job, s.lease_seconds),
        actions_taken=list(prior),
    )
    try:
        result = agent.run(provider, box, ticket["subject"], ticket["body"], trace)
        _finish(pool, job, run_id, result)
    except LeaseLost:
        log.warning("ticket %s attempt %s: lease lost, discarding", tid, attempt)
    except PermanentError as e:
        _fail(pool, job, run_id, str(e), s, retry=False)
    except Exception as e:  # noqa: BLE001 - anything else is worth another try
        log.exception("ticket %s attempt %s failed", tid, attempt)
        _fail(pool, job, run_id, f"{type(e).__name__}: {e}", s, retry=attempt < s.max_attempts)


def _finish(pool: ConnectionPool, job: dict, run_id: int, o: agent.Outcome) -> None:
    with pool.connection() as conn:
        cur = conn.execute(
            "UPDATE jobs SET state='done' WHERE ticket_id=%s AND attempts=%s AND state='leased'",
            (job["ticket_id"], job["attempts"]),
        )
        if cur.rowcount == 0:
            raise LeaseLost
        # Lock first, so an approval that lands right now can't be missed.
        conn.execute("SELECT 1 FROM tickets WHERE id=%s FOR NO KEY UPDATE", (job["ticket_id"],))
        pending = conn.execute(
            "SELECT 1 FROM actions WHERE ticket_id=%s AND status='pending'", (job["ticket_id"],)
        ).fetchone()
        status = "escalated" if o.escalation else "awaiting_approval" if pending else "resolved"
        conn.execute(
            """UPDATE tickets SET status=%s, intent=%s, reply=%s, citations=%s, escalation=%s,
                 finished_at=now() WHERE id=%s""",
            (status, o.intent, o.reply, o.citations, o.escalation, job["ticket_id"]),
        )
        conn.execute("UPDATE runs SET status='succeeded', ended_at=now() WHERE id=%s", (run_id,))


def _fail(
    pool: ConnectionPool, job: dict, run_id: int | None, error: str, s: Settings, retry: bool
) -> None:
    """Retry with backoff, or hand the ticket to a person. No ticket is ever dropped."""
    delay = min(60, 2 ** job["attempts"]) * random.uniform(0.5, 1.5)
    with pool.connection() as conn:
        cur = conn.execute(
            """UPDATE jobs SET state=%s, run_after=now() + make_interval(secs => %s), last_error=%s
               WHERE ticket_id=%s AND attempts=%s AND state='leased'""",
            ("ready" if retry else "dead", delay, error[:500], job["ticket_id"], job["attempts"]),
        )
        if cur.rowcount == 0:
            return
        conn.execute(
            "UPDATE runs SET status='failed', ended_at=now(), error=%s "
            "WHERE ticket_id=%s AND status='running'",
            (error[:500], job["ticket_id"]),
        )
        if retry:
            conn.execute("UPDATE tickets SET status='queued' WHERE id=%s", (job["ticket_id"],))
        else:
            conn.execute(
                "UPDATE tickets SET status='escalated', escalation=%s, reply=%s, finished_at=now() "
                "WHERE id=%s",
                (f"Agent failed: {error[:300]}", agent.SAFE_REPLY, job["ticket_id"]),
            )


def loop(pool: ConnectionPool, provider: Provider, s: Settings, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            job = claim(pool, s.lease_seconds)
            if job is None:
                stop.wait(0.2 + random.random() * 0.1)
                continue
            process(pool, provider, job, s)
        except Exception:  # noqa: BLE001 - for example a database restart
            log.exception("worker loop error")
            stop.wait(1)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = settings()
    migrate(s.database_url)
    pool = make_pool(s.database_url, max_size=s.worker_threads * 2)
    provider = make_provider(s)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    threads = [
        threading.Thread(target=loop, args=(pool, provider, s, stop))
        for _ in range(s.worker_threads)
    ]
    for t in threads:
        t.start()
    log.info("worker ready: model=%s threads=%s", provider.model, s.worker_threads)
    for t in threads:
        t.join()
    pool.close()


if __name__ == "__main__":
    main()
