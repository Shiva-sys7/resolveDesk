"""Tools the model can call. Identity comes from the ticket, never from model arguments."""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from psycopg import Connection
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import actions, kb

Intent = Literal[
    "order_status", "refund", "cancel_order", "change_address", "policy_question", "other"
]


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ListOrders(Args):
    """List this customer's recent orders. Use when the ticket doesn't give an order number."""


class GetOrder(Args):
    """Get status, dates, tracking and items (with SKUs) for one of this customer's orders."""

    order_id: str = Field(description="For example LF-100123")


class SearchPolicies(Args):
    """Search company policy articles. Use before stating any policy, price or timeframe."""

    query: str


class Refund(Args):
    """Request a refund. The policy engine executes it, sends it for review, or denies it."""

    order_id: str
    skus: list[str] = Field(description="SKUs to refund. An empty list means the whole order.")
    reason: Literal["changed_mind", "damaged", "defective", "wrong_item", "not_received"]


class CancelOrder(Args):
    """Request cancellation of an order that hasn't shipped."""

    order_id: str


class ChangeAddress(Args):
    """Request a new delivery address for an order that hasn't shipped."""

    order_id: str
    address: str = Field(description="The full new address, exactly as the customer wrote it")


class SubmitResolution(Args):
    """Finish the ticket and send the reply. Call exactly once, last."""

    intent: Intent
    reply: str
    citations: list[str] = Field(description="Slugs of the policy articles the reply relies on")


class EscalateToHuman(Args):
    """Finish the ticket by handing it to a person."""

    intent: Intent
    reason: str = Field(description="One sentence for the support specialist")
    reply: str = Field(description="Short holding message for the customer")


TOOLS: dict[str, type[Args]] = {
    "list_orders": ListOrders,
    "get_order": GetOrder,
    "search_policies": SearchPolicies,
    "refund": Refund,
    "cancel_order": CancelOrder,
    "change_address": ChangeAddress,
    "submit_resolution": SubmitResolution,
    "escalate_to_human": EscalateToHuman,
}
ACTION_TOOLS = {"refund", "cancel_order", "change_address"}
TERMINAL_TOOLS = {"submit_resolution", "escalate_to_human"}


def _schema(model: type[Args]) -> dict:
    s = model.model_json_schema()
    s.pop("title", None)
    s.pop("description", None)
    s.setdefault("required", [])
    for prop in s["properties"].values():
        prop.pop("title", None)
    return s


def definitions() -> list[dict]:
    """One pydantic model per tool gives both the API schema and server-side validation."""
    return [
        {"name": n, "description": m.__doc__, "strict": True, "input_schema": _schema(m)}
        for n, m in TOOLS.items()
    ]


def dollars(cents: int) -> str:
    return f"${cents / 100:.2f}"


def _date(value: datetime | None) -> str | None:
    return value.date().isoformat() if value else None


@dataclass
class ToolResult:
    output: dict
    is_error: bool = False
    args: Args | None = None


@dataclass
class Toolbox:
    pool: ConnectionPool
    ticket_id: int
    customer_id: int | None
    # Runs in the same transaction as each action, so a worker that lost its lease can't write.
    fence: Callable[[Connection], None] = lambda conn: None
    actions_taken: list[dict] = field(default_factory=list)
    seen_text: list[str] = field(default_factory=list)

    def call(self, name: str, raw: dict) -> ToolResult:
        if name not in TOOLS:
            return ToolResult({"error": f"Unknown tool {name}"}, True)
        try:
            args = TOOLS[name].model_validate(raw)
        except ValidationError as e:
            problems = [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]
            return ToolResult({"error": "Invalid arguments", "problems": problems}, True)
        if name in TERMINAL_TOOLS:
            return ToolResult({"ok": True}, args=args)
        with self.pool.connection() as conn:
            result = self._run(conn, name, args)
        result.args = args
        self.seen_text.append(str(result.output))
        return result

    def _run(self, conn: Connection, name: str, args: Args) -> ToolResult:
        if isinstance(args, ListOrders):
            rows = conn.execute(
                """SELECT o.id, o.status, o.created_at, array_agg(i.name ORDER BY i.id) AS items
                   FROM orders o JOIN order_items i ON i.order_id = o.id
                   WHERE o.customer_id = %s GROUP BY o.id ORDER BY o.created_at DESC LIMIT 10""",
                (self.customer_id,),
            ).fetchall()
            return ToolResult(
                {"orders": [{**r, "created_at": _date(r["created_at"])} for r in rows]}
            )
        if isinstance(args, GetOrder):
            return self._get_order(conn, args.order_id.strip().upper())
        if isinstance(args, SearchPolicies):
            hits = kb.search(conn, args.query)
            return ToolResult(
                {"articles": [{k: h[k] for k in ("slug", "title", "body")} for h in hits]}
            )
        params = args.model_dump(exclude={"order_id"})
        with conn.transaction():
            self.fence(conn)
            row = actions.request_action(
                conn,
                self.ticket_id,
                self.customer_id,
                name,
                args.order_id,
                params,
                datetime.now(UTC),
            )
        self.actions_taken.append(row)
        out = {"status": row["status"], "rule": row["rule"], "explanation": row["explanation"]}
        if name == "refund" and row["status"] != "denied":
            out["amount"] = dollars(row["amount_cents"])
        if row["status"] == "pending":
            out["note"] = "Not done yet. Tell the customer a person will review it."
        return ToolResult(out)

    def _get_order(self, conn: Connection, order_id: str) -> ToolResult:
        o = conn.execute(
            "SELECT * FROM orders WHERE id = %s AND customer_id = %s",
            (order_id, self.customer_id),
        ).fetchone()
        if o is None:
            # Same answer whether it doesn't exist or belongs to someone else.
            return ToolResult({"error": "No such order on this customer's account"}, True)
        items = conn.execute(
            """SELECT i.sku, i.name, i.price_cents, i.final_sale, r.order_item_id IS NOT NULL AS ref
               FROM order_items i LEFT JOIN refunds r ON r.order_item_id = i.id
               WHERE i.order_id = %s ORDER BY i.id""",
            (order_id,),
        ).fetchall()
        days = (datetime.now(UTC) - o["shipped_at"]).days if o["shipped_at"] else None
        return ToolResult(
            {
                "order_id": o["id"],
                "status": o["status"],
                "ordered": _date(o["created_at"]),
                "shipped": _date(o["shipped_at"]),
                "days_since_shipped": days,
                "delivered": _date(o["delivered_at"]),
                "tracking": o["tracking"],
                "address": o["address"],
                "items": [
                    {
                        "sku": i["sku"],
                        "name": i["name"],
                        "price": dollars(i["price_cents"]),
                        "final_sale": i["final_sale"],
                        "refunded": i["ref"],
                    }
                    for i in items
                ],
            }
        )


# --- Reply guard -------------------------------------------------------------------------

_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)")
_ORDER = re.compile(r"\bLF-\d+\b", re.I)
_DONE = (
    r"(?:i've|i have|we've|we have|has been|have been|is now|was|were)\s+(?:(?!not\b)\w+\s+){0,2}"
)
# The only denials that make a "done" claim true. A prefix match on "already_" would be wrong:
# "already_shipped" means the cancellation did NOT happen. The red team caught exactly that.
_DONE_EARLIER = {"refund": "already_refunded", "cancel_order": "already_cancelled"}
_CLAIMS = {
    "refund": re.compile(
        _DONE + r"refunded\b|refund (?:has been|was|is now) (?:issued|processed|approved|sent)"
        r"|(?:i've|i have|we've|we have) (?:issued|processed|sent) (?:a|your|the) [^.]{0,30}refund",
        re.I,
    ),
    "cancel_order": re.compile(_DONE + r"cancell?ed\b", re.I),
    "change_address": re.compile(
        r"(?:i've|i have|we've|we have) (?:updated|changed) (?:the|your) [^.]{0,25}address"
        r"|address (?:has been|was|is now) (?:updated|changed)",
        re.I,
    ),
}


def _amounts(text: str) -> set[float]:
    return {float(m.replace(",", "")) for m in _MONEY.findall(text)}


def check_reply(reply: str, box: Toolbox, ticket_text: str) -> list[str]:
    """Deterministic checks on the outgoing reply. A net for common failures, not a proof."""
    problems = []
    recorded = [f"{a['order_id']} {dollars(a['amount_cents'])}" for a in box.actions_taken]
    evidence = "\n".join([ticket_text, *box.seen_text, *recorded])
    if extra := _amounts(reply) - _amounts(evidence):
        problems.append(f"Amounts not found in any tool result: {sorted(extra)}")
    known = {o.upper() for o in _ORDER.findall(evidence)}
    if extra := {o.upper() for o in _ORDER.findall(reply)} - known:
        problems.append(f"Order numbers not seen in this ticket: {sorted(extra)}")
    for kind, pattern in _CLAIMS.items():
        backed = (
            any(
                a["type"] == kind
                and (a["status"] == "executed" or a["rule"] == _DONE_EARLIER.get(kind))
                for a in box.actions_taken
            )
            or (kind == "cancel_order" and "'status': 'cancelled'" in evidence)
            or (kind == "refund" and "'refunded': True" in evidence)
        )
        if pattern.search(reply) and not backed:
            problems.append(f"Reply says a {kind} is done, but none was executed")
    if not reply.strip():
        problems.append("Reply is empty")
    return problems
