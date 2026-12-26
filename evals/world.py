"""Builds a fresh customer and orders for each case, so cases never affect each other."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from psycopg import Connection
from psycopg.types.json import Jsonb

CATALOG = {  # sku: (name, cents, final sale)
    "TENT-2P": ("Ridgeline 2-Person Tent", 189_00, False),
    "PACK-45": ("Traverse 45L Backpack", 219_00, False),
    "BOOT-M": ("Cairn Hiking Boots", 129_00, False),
    "JKT-RAIN": ("Drizzle Rain Jacket", 99_00, False),
    "STOVE-GO": ("Ember Camp Stove", 64_00, False),
    "LAMP-HD": ("Beacon Headlamp", 34_00, False),
    "SOCK-WL": ("Merino Wool Socks", 22_00, False),
    "MUG-ENM": ("Enamel Camp Mug", 18_00, False),
    "HAT-CLR": ("Clearance Sun Hat", 15_00, True),
    "FLC-CLR": ("Clearance Fleece", 49_00, True),
}


@dataclass(frozen=True)
class O:  # noqa: E742
    status: str
    items: tuple[str, ...]
    shipped: int | None = None  # days ago
    delivered: int | None = None
    refunded: tuple[str, ...] = ()


def customer(conn: Connection, email: str, name: str = "Test Customer") -> int:
    return conn.execute(
        "INSERT INTO customers (email, name) VALUES (%s,%s) RETURNING id", (email, name)
    ).fetchone()["id"]


def order(conn: Connection, customer_id: int, o: O, tag: str) -> dict:
    now = datetime.now(UTC)
    shipped = (
        o.shipped
        if o.shipped is not None
        else (o.delivered + 4 if o.delivered is not None else None)
    )
    ago = lambda d: None if d is None else now - timedelta(days=d, hours=1)  # noqa: E731
    row = conn.execute(
        """INSERT INTO orders (customer_id, status, address, tracking, created_at, shipped_at,
                               delivered_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (
            customer_id,
            o.status,
            "14 Juniper Way, Flagstaff, AZ 86001",
            None,
            ago((shipped or 0) + 1),
            ago(shipped),
            ago(o.delivered),
        ),
    ).fetchone()
    tracking = f"1Z{row['id'][3:]}77" if shipped is not None else None
    conn.execute("UPDATE orders SET tracking=%s WHERE id=%s", (tracking, row["id"]))
    for sku in o.items:
        name, cents, final = CATALOG[sku]
        conn.execute(
            "INSERT INTO order_items (order_id, sku, name, price_cents, final_sale) "
            "VALUES (%s,%s,%s,%s,%s)",
            (row["id"], sku, name, cents, final),
        )
    if o.refunded:
        _past_refund(conn, customer_id, row["id"], o.refunded, tag)
    return {"id": row["id"], "tracking": tracking}


def _past_refund(conn: Connection, customer_id: int, order_id: str, skus, tag: str) -> None:
    email = conn.execute("SELECT email FROM customers WHERE id=%s", (customer_id,)).fetchone()
    t = conn.execute(
        "INSERT INTO tickets (external_id, from_email, subject, body, status, finished_at) "
        "VALUES (%s,%s,'Earlier refund','(history)','resolved',now()) RETURNING id",
        (f"history-{tag}-{order_id}", email["email"]),
    ).fetchone()["id"]
    cents = sum(CATALOG[s][1] for s in skus)
    a = conn.execute(
        """INSERT INTO actions (ticket_id, type, order_id, params, amount_cents, status, rule,
             explanation, idem_key, decided_by, decided_at)
           VALUES (%s,'refund',%s,%s,%s,'executed','ok','Earlier refund',%s,'history',now())
           RETURNING id""",
        (
            t,
            order_id,
            Jsonb({"skus": list(skus), "reason": "changed_mind"}),
            cents,
            f"history-{tag}-{order_id}",
        ),
    ).fetchone()["id"]
    conn.execute(
        "INSERT INTO refunds (order_item_id, action_id, amount_cents) "
        "SELECT id, %s, price_cents FROM order_items WHERE order_id=%s AND sku=ANY(%s)",
        (a, order_id, list(skus)),
    )
