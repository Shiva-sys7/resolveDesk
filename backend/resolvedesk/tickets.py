from psycopg import Connection

from .redact import redact_cards


def ingest(conn: Connection, external_id: str, email: str, subject: str, body: str) -> dict:
    """Store a ticket and queue it in one transaction. Redelivered webhooks are no-ops."""
    with conn.transaction():
        row = conn.execute(
            """INSERT INTO tickets (external_id, from_email, subject, body) VALUES (%s,%s,%s,%s)
               ON CONFLICT (external_id) DO NOTHING RETURNING id""",
            (external_id, email.strip().lower(), redact_cards(subject), redact_cards(body)),
        ).fetchone()
        if row is None:
            existing = conn.execute(
                "SELECT id FROM tickets WHERE external_id=%s", (external_id,)
            ).fetchone()
            return {"id": existing["id"], "duplicate": True}
        conn.execute("INSERT INTO jobs (ticket_id) VALUES (%s)", (row["id"],))
        return {"id": row["id"], "duplicate": False}
