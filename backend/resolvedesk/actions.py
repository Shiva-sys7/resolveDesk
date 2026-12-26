"""Carries out (or parks, or refuses) actions. The only code that writes to orders or refunds."""

import hashlib
import json
from datetime import datetime
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from . import policy


def _load_order(conn: Connection, order_id: str, customer_id: int | None, ignore: int | None):
    """Lock the order and return a policy snapshot. None unless this customer owns it."""
    row = conn.execute(
        "SELECT * FROM orders WHERE id = %s AND customer_id = %s FOR UPDATE",
        (order_id, customer_id),
    ).fetchone()
    if row is None:
        return None
    items = conn.execute(
        """SELECT i.sku, i.price_cents, i.final_sale,
             CASE WHEN r.order_item_id IS NOT NULL THEN 'refunded'
                  WHEN EXISTS (SELECT 1 FROM actions a WHERE a.order_id = i.order_id
                       AND a.type = 'refund' AND a.status = 'pending'
                       AND a.id IS DISTINCT FROM %s AND a.params->'skus' ? i.sku) THEN 'pending'
                  ELSE 'none' END AS refund_state
           FROM order_items i LEFT JOIN refunds r ON r.order_item_id = i.id
           WHERE i.order_id = %s ORDER BY i.id""",
        (ignore, order_id),
    ).fetchall()
    auto = conn.execute(
        """SELECT COALESCE(sum(amount_cents), 0) AS c FROM actions
           WHERE order_id = %s AND type = 'refund' AND status = 'executed'
             AND decided_by = 'policy'""",
        (order_id,),
    ).fetchone()["c"]
    return policy.Order(
        id=row["id"],
        status=row["status"],
        items=tuple(policy.Item(**i) for i in items),
        shipped_at=row["shipped_at"],
        delivered_at=row["delivered_at"],
        auto_refunded_cents=int(auto),
    )


def _evaluate(
    conn: Connection,
    kind: str,
    order_id: str,
    params: dict,
    customer_id: int | None,
    now: datetime,
    ignore: int | None = None,
) -> policy.Decision:
    # The customer lock serialises refunds across orders so the frequency rule can't be raced.
    if customer_id is not None:
        conn.execute("SELECT 1 FROM customers WHERE id = %s FOR UPDATE", (customer_id,))
    order = _load_order(conn, order_id, customer_id, ignore)
    if kind == "refund":
        recent = conn.execute(
            """SELECT count(DISTINCT r.action_id) AS n FROM refunds r
               JOIN order_items i ON i.id = r.order_item_id JOIN orders o ON o.id = i.order_id
               WHERE o.customer_id = %s AND r.created_at > %s - interval '90 days'""",
            (customer_id, now),
        ).fetchone()["n"]
        return policy.refund(order, params["skus"], params["reason"], recent, now)
    if kind == "cancel_order":
        return policy.cancel_order(order)
    if kind == "change_address":
        return policy.change_address(order, params["address"])
    raise ValueError(kind)


def _apply(conn: Connection, action_id: int, kind: str, order_id: str, params: dict) -> None:
    if kind == "refund":
        conn.execute(
            """INSERT INTO refunds (order_item_id, action_id, amount_cents)
               SELECT id, %s, price_cents FROM order_items WHERE order_id = %s AND sku = ANY(%s)""",
            (action_id, order_id, params["skus"]),
        )
    elif kind == "cancel_order":
        conn.execute("UPDATE orders SET status = 'cancelled' WHERE id = %s", (order_id,))
    else:
        conn.execute("UPDATE orders SET address = %s WHERE id = %s", (params["address"], order_id))


def request_action(
    conn: Connection,
    ticket_id: int,
    customer_id: int | None,
    kind: str,
    order_id: str,
    params: dict[str, Any],
    now: datetime,
) -> dict:
    """Evaluate and record one model-requested action, atomically and at most once."""
    order_id = order_id.strip().upper()[:40]
    if "skus" in params:
        params = {**params, "skus": sorted(set(params["skus"]))}
    digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]
    key = f"{ticket_id}:{kind}:{order_id}:{digest}"
    with conn.transaction():
        # Serialise repeats of the same request, for example after a worker crash.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
        seen = conn.execute("SELECT * FROM actions WHERE idem_key = %s", (key,)).fetchone()
        if seen:
            return seen
        d = _evaluate(conn, kind, order_id, params, customer_id, now)
        if d.skus:
            params = {**params, "skus": list(d.skus)}
        status = {"allow": "executed", "review": "pending", "deny": "denied"}[d.outcome]
        row = conn.execute(
            """INSERT INTO actions (ticket_id, type, order_id, params, amount_cents, status, rule,
                                    explanation, idem_key, decided_by, decided_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (
                ticket_id,
                kind,
                order_id,
                Jsonb(params),
                d.amount_cents,
                status,
                d.rule,
                d.explanation,
                key,
                None if status == "pending" else "policy",
                None if status == "pending" else now,
            ),
        ).fetchone()
        if status == "executed":
            _apply(conn, row["id"], kind, order_id, params)
        return row


class NotPending(Exception):
    pass


def _followup(a: dict) -> str:
    if a["status"] != "executed":
        return (
            f"We've reviewed your request about order {a['order_id']} and can't approve it. "
            f"{a['explanation']} Reply here if you'd like to talk it through."
        )
    done = {
        "refund": f"Your ${a['amount_cents'] / 100:.2f} refund for order {a['order_id']} is "
        "approved. "
        "Banks usually take 5 to 7 business days to show it.",
        "cancel_order": f"Order {a['order_id']} is cancelled.",
        "change_address": f"The delivery address on order {a['order_id']} is updated.",
    }
    return done[a["type"]]


def decide(conn: Connection, action_id: int, approve: bool, operator: str, now: datetime) -> dict:
    """A person approves or rejects a parked action. Hard rules are checked again first."""
    with conn.transaction():
        row = conn.execute(
            """SELECT a.*, t.from_email, c.id AS customer_id FROM actions a
               JOIN tickets t ON t.id = a.ticket_id
               LEFT JOIN customers c ON c.email = t.from_email
               WHERE a.id = %s FOR NO KEY UPDATE OF a, t""",
            (action_id,),
        ).fetchone()
        if row is None or row["status"] != "pending":
            raise NotPending
        status, rule, why = "rejected", row["rule"], row["explanation"]
        if approve:
            # The world may have moved since the request. A person can waive a limit,
            # but not refund the same item twice or cancel a parcel that has left.
            d = _evaluate(
                conn,
                row["type"],
                row["order_id"],
                row["params"],
                row["customer_id"],
                now,
                ignore=action_id,
            )
            if d.outcome == "deny":
                status, rule, why = "denied", d.rule, d.explanation
            else:
                status = "executed"
                _apply(conn, action_id, row["type"], row["order_id"], row["params"])
        updated = conn.execute(
            """UPDATE actions SET status=%s, rule=%s, explanation=%s, decided_by=%s, decided_at=%s
               WHERE id=%s RETURNING *""",
            (status, rule, why, operator, now, action_id),
        ).fetchone()
        conn.execute(
            "UPDATE tickets SET followup = concat_ws(E'\\n\\n', followup, %s::text) WHERE id = %s",
            (_followup(updated), row["ticket_id"]),
        )
        still_open = conn.execute(
            "SELECT 1 FROM actions WHERE ticket_id=%s AND status='pending'", (row["ticket_id"],)
        ).fetchone()
        if not still_open:
            conn.execute(
                "UPDATE tickets SET status='resolved', finished_at=%s WHERE id=%s "
                "AND status='awaiting_approval'",
                (now, row["ticket_id"]),
            )
        return updated
