from psycopg import Connection


def snapshot(conn: Connection) -> dict:
    """Everything on the Metrics page, computed from the source tables."""
    tickets = conn.execute(
        """SELECT count(*) AS total,
             count(*) FILTER (WHERE t.status = 'resolved' AND NOT EXISTS (
               SELECT 1 FROM actions a WHERE a.ticket_id = t.id
                 AND a.decided_by IS DISTINCT FROM 'policy')) AS automated,
             count(*) FILTER (WHERE t.status = 'escalated') AS escalated,
             count(*) FILTER (WHERE t.status = 'awaiting_approval') AS awaiting,
             count(*) FILTER (WHERE finished_at IS NOT NULL) AS finished
           FROM tickets t JOIN jobs j ON j.ticket_id = t.id  -- skips imported history"""
    ).fetchone()
    runs = conn.execute(
        """SELECT model, count(*) AS runs, count(DISTINCT ticket_id) AS tickets,
             round(sum(cost_usd), 4)::float AS cost_usd,
             (sum(cost_usd) / count(DISTINCT ticket_id))::float AS cost_per_ticket,
             sum(input_tokens + cache_read_tokens + cache_write_tokens)::bigint AS prompt_tokens,
             sum(cache_read_tokens)::bigint AS cache_read_tokens,
             sum(output_tokens)::bigint AS output_tokens,
             percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM ended_at-started_at))
               AS p50_s,
             percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM ended_at-started_at))
               AS p95_s
           FROM runs WHERE status = 'succeeded' GROUP BY model ORDER BY model"""
    ).fetchall()
    intents = conn.execute(
        """SELECT coalesce(intent, 'other') AS intent,
             count(*) FILTER (WHERE status = 'resolved') AS resolved,
             count(*) FILTER (WHERE status = 'awaiting_approval') AS awaiting_approval,
             count(*) FILTER (WHERE status = 'escalated') AS escalated
           FROM tickets JOIN jobs ON ticket_id = id WHERE finished_at IS NOT NULL
           GROUP BY 1 ORDER BY count(*) DESC"""
    ).fetchall()
    rules = conn.execute(
        """SELECT type, rule, status, count(*) AS n, sum(amount_cents)::bigint AS cents
           FROM actions WHERE decided_by IS DISTINCT FROM 'history'
           GROUP BY 1,2,3 ORDER BY n DESC"""
    ).fetchall()
    queue = conn.execute(
        """SELECT count(*) FILTER (WHERE state = 'ready') AS ready,
             count(*) FILTER (WHERE state = 'leased') AS leased,
             count(*) FILTER (WHERE state = 'dead') AS dead,
             coalesce(extract(epoch FROM now() - min(run_after) FILTER (
               WHERE state = 'ready' AND run_after <= now())), 0)::float AS oldest_s
           FROM jobs"""
    ).fetchone()
    return {"tickets": tickets, "models": runs, "intents": intents, "rules": rules, "queue": queue}
