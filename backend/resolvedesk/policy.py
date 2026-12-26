"""Business rules for actions that change orders or move money.

Pure functions: no database, no clock, no model. The model can *ask* for an action, and
this module decides. That keeps the safety argument independent of prompt quality.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

Outcome = Literal["allow", "review", "deny"]

AUTO_REFUND_LIMIT = 150_00  # total automatic refunds per order
DAMAGE_AUTO_LIMIT = 100_00  # above this a person looks at the photos
ADDRESS_AUTO_LIMIT = 300_00  # rerouting an expensive order is a common fraud pattern
CHANGE_OF_MIND_DAYS = 30
FAULT_DAYS = 90
LOST_AFTER_DAYS = 14
FREQUENT_REFUNDS = 3  # in the last 90 days

FAULT_REASONS = {"damaged", "defective", "wrong_item"}


@dataclass(frozen=True)
class Item:
    sku: str
    price_cents: int
    final_sale: bool = False
    refund_state: Literal["none", "pending", "refunded"] = "none"


@dataclass(frozen=True)
class Order:
    id: str
    status: str
    items: tuple[Item, ...]
    shipped_at: datetime | None = None
    delivered_at: datetime | None = None
    auto_refunded_cents: int = 0

    @property
    def total(self) -> int:
        return sum(i.price_cents for i in self.items)


@dataclass(frozen=True)
class Decision:
    outcome: Outcome
    rule: str
    explanation: str
    amount_cents: int = 0
    skus: tuple[str, ...] = field(default=())


def _deny(rule: str, why: str) -> Decision:
    return Decision("deny", rule, why)


NOT_FOUND = _deny("ownership", "No order with that number exists on this customer's account.")


def refund(
    order: Order | None, skus: list[str], reason: str, recent_refunds: int, now: datetime
) -> Decision:
    if order is None:
        return NOT_FOUND
    by_sku = {i.sku: i for i in order.items}
    wanted = list(dict.fromkeys(skus)) or list(by_sku)
    if unknown := [s for s in wanted if s not in by_sku]:
        return _deny("unknown_item", f"Not on this order: {', '.join(unknown)}.")
    items = [by_sku[s] for s in wanted]
    if any(i.refund_state == "refunded" for i in items):
        return _deny("already_refunded", "At least one of these items was already refunded.")
    if any(i.refund_state == "pending" for i in items):
        return _deny("refund_pending", "A refund for one of these items is already in review.")
    amount = sum(i.price_cents for i in items)

    def result(outcome: Outcome, rule: str, why: str) -> Decision:
        return Decision(outcome, rule, why, amount, tuple(wanted))

    if reason == "not_received":
        overdue = order.shipped_at and now - order.shipped_at > timedelta(days=LOST_AFTER_DAYS)
        if order.status != "shipped" or not overdue:
            return _deny(
                "not_lost_yet",
                f"A parcel counts as lost {LOST_AFTER_DAYS} days after shipping with no delivery.",
            )
        return result("review", "lost_parcel", "Lost parcel claims need a person to check them.")

    if order.status != "delivered" or order.delivered_at is None:
        return _deny("not_delivered", f"The order is {order.status}, not delivered.")
    age = now - order.delivered_at

    if reason in FAULT_REASONS:
        if age > timedelta(days=FAULT_DAYS):
            return _deny("fault_window", f"More than {FAULT_DAYS} days since delivery.")
        limit, limit_rule = DAMAGE_AUTO_LIMIT, "fault_over_limit"
    elif reason == "changed_mind":
        if any(i.final_sale for i in items):
            return _deny("final_sale", "Final sale items can't be returned for change of mind.")
        if age > timedelta(days=CHANGE_OF_MIND_DAYS):
            return _deny("return_window", f"More than {CHANGE_OF_MIND_DAYS} days since delivery.")
        limit, limit_rule = AUTO_REFUND_LIMIT, "over_limit"
    else:
        return _deny("unknown_reason", f"Unsupported reason: {reason}.")

    # Cumulative, so splitting one large refund into small ones doesn't dodge review.
    if order.auto_refunded_cents + amount > limit:
        return result("review", limit_rule, f"Over the ${limit // 100} automatic limit.")
    if recent_refunds >= FREQUENT_REFUNDS:
        return result("review", "frequent_refunds", "Several recent refunds on this account.")
    return result("allow", "ok", "Within policy.")


def cancel_order(order: Order | None) -> Decision:
    if order is None:
        return NOT_FOUND
    if order.status != "processing":
        return _deny("already_" + order.status, f"The order is already {order.status}.")
    return Decision("allow", "ok", "Not shipped yet, so it can be cancelled.", order.total)


def change_address(order: Order | None, address: str) -> Decision:
    if order is None:
        return NOT_FOUND
    if len(address.strip()) < 10 or not any(c.isdigit() for c in address):
        return _deny("incomplete_address", "The new address looks incomplete.")
    if order.status != "processing":
        return _deny("already_" + order.status, f"The order is already {order.status}.")
    if order.total > ADDRESS_AUTO_LIMIT:
        return Decision("review", "high_value_reroute", "High-value reroutes need a person.")
    return Decision("allow", "ok", "Not shipped yet, so the address can change.")
