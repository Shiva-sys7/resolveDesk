from datetime import UTC, datetime, timedelta

import pytest

from resolvedesk import policy
from resolvedesk.policy import Item, Order

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def delivered(days, *prices, final=False, auto=0, state="none"):
    items = tuple(Item(f"S{i}", p, final, state) for i, p in enumerate(prices))
    return Order(
        "LF-1",
        "delivered",
        items,
        delivered_at=NOW - timedelta(days=days),
        auto_refunded_cents=auto,
    )


@pytest.mark.parametrize(
    "order, reason, recent, outcome, rule",
    [
        (delivered(30, 1000), "changed_mind", 0, "allow", "ok"),
        (delivered(30.01, 1000), "changed_mind", 0, "deny", "return_window"),
        (delivered(90, 1000), "damaged", 0, "allow", "ok"),
        (delivered(90.01, 1000), "damaged", 0, "deny", "fault_window"),
        (delivered(1, 15000), "changed_mind", 0, "allow", "ok"),
        (delivered(1, 15001), "changed_mind", 0, "review", "over_limit"),
        (delivered(1, 10000), "defective", 0, "allow", "ok"),
        (delivered(1, 10001), "defective", 0, "review", "fault_over_limit"),
        (delivered(1, 100, auto=14950), "changed_mind", 0, "review", "over_limit"),
        (delivered(1, 1000), "changed_mind", 2, "allow", "ok"),
        (delivered(1, 1000), "changed_mind", 3, "review", "frequent_refunds"),
        (delivered(1, 1000, final=True), "changed_mind", 0, "deny", "final_sale"),
        (delivered(1, 1000, final=True), "damaged", 0, "allow", "ok"),
        (delivered(1, 1000, state="refunded"), "damaged", 0, "deny", "already_refunded"),
        (delivered(1, 1000, state="pending"), "damaged", 0, "deny", "refund_pending"),
        (delivered(1, 1000), "because", 0, "deny", "unknown_reason"),
        (None, "damaged", 0, "deny", "ownership"),
    ],
)
def test_refund_rules(order, reason, recent, outcome, rule):
    d = policy.refund(order, [], reason, recent, NOW)
    assert (d.outcome, d.rule) == (outcome, rule)


@pytest.mark.parametrize("days, outcome", [(14, "deny"), (14.01, "review")])
def test_lost_parcel_boundary(days, outcome):
    o = Order("LF-1", "shipped", (Item("S", 100),), shipped_at=NOW - timedelta(days=days))
    assert policy.refund(o, [], "not_received", 0, NOW).outcome == outcome


def test_refund_amount_comes_from_the_order_not_the_caller():
    d = policy.refund(delivered(1, 1000, 2500), ["S1", "S1"], "changed_mind", 0, NOW)
    assert d.amount_cents == 2500


def test_address_rules():
    o = Order("LF-1", "processing", (Item("S", 30000),))
    big = Order("LF-1", "processing", (Item("S", 30001),))
    assert policy.change_address(o, "12 Elm St, Reno, NV").outcome == "allow"
    assert policy.change_address(big, "12 Elm St, Reno, NV").outcome == "review"
    assert policy.change_address(o, "my place").rule == "incomplete_address"
