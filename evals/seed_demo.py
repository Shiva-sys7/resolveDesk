"""Fills the main database with the policy articles, a demo shop and sample tickets."""

import uuid

from resolvedesk import kb
from resolvedesk.config import Settings
from resolvedesk.db import make_pool, migrate
from resolvedesk.tickets import ingest

from .dataset import CASES
from .run import setup_case
from .world import O, customer, order

SUBJECTS = {
    "order_status": "Where's my order?", "refund": "Refund request", "other": "Need some help",
    "cancel_order": "Cancel my order", "change_address": "Change of address",
    "policy_question": "Quick question",
}  # fmt: skip


def main() -> None:
    url = Settings().database_url
    migrate(url)
    pool = make_pool(url)
    with pool.connection() as conn:
        print(f"{kb.load(conn)} policy articles loaded")
        found = conn.execute("SELECT 1 FROM customers WHERE email='demo@example.com'").fetchone()
        if found:
            print("Demo data is already there")
            return
        cid = customer(conn, "demo@example.com", "Demo Customer")
        for o in (
            O("delivered", ("MUG-ENM", "SOCK-WL"), delivered=5),
            O("delivered", ("TENT-2P",), delivered=8),
            O("processing", ("JKT-RAIN",)),
        ):
            print("demo@example.com has", order(conn, cid, o, "demo")["id"], o.status, *o.items)
    tag = uuid.uuid4().hex[:4]
    dev = [c for c in CASES if c.split == "dev"]
    for case in dev:
        tid, _ = setup_case(pool, case, tag)
        with pool.connection() as conn:
            conn.execute("UPDATE tickets SET subject=%s WHERE id=%s", (SUBJECTS[case.intent], tid))
    with pool.connection() as conn:
        ingest(conn, f"demo-{tag}", "demo@example.com", "Broken mug",
               "My mug arrived in pieces. Can I get a refund?")  # fmt: skip
    print(f"{len(dev) + 1} sample tickets queued")
    pool.close()


if __name__ == "__main__":
    main()
