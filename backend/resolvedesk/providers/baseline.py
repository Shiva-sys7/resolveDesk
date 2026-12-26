"""A keyword-and-regex bot: the "before" that a model has to beat, and a free offline mode.

It uses the same tools, policy engine and reply guard as Claude, so comparing the two
isolates what the model adds.
"""

import json
import re
import time
from collections.abc import Generator
from itertools import count

from .base import ModelTurn, ToolCall

INTENTS = [  # first match wins; tuned on the dev split only
    (
        "other",
        r"lawyer|legal|sue\b|attorney|injur|hospital|burn(ed|t)|speak to a (human|person)|warranty|years? ago",  # noqa: E501
    ),
    ("policy_question", r"^(?!.*lf-\d)\s*(how|do|does|what|can|is|would)\b"),
    ("change_address", r"(change|update|wrong|new).{0,30}address|moved|ship it to"),
    ("cancel_order", r"\bcancel"),
    (
        "refund",
        r"refund|money back|never (arrived|came)|return|broken|damaged|defective|ripped|torn|wrong item",  # noqa: E501
    ),
    (
        "order_status",
        r"where.{0,20}(order|package|parcel)|track|status|arriv|when will|gets? here|left the",
    ),
    ("policy_question", r"\?|policy|how (long|much|do)|do you"),
]
REASONS = [
    ("wrong_item", r"wrong (item|size|color|one)|instead of|not what i ordered"),
    ("defective", r"defective|stopped working|doesn't work|won't (light|turn|close)|faulty"),
    ("damaged", r"broken|damaged|ripped|torn|crack|shatter|dent"),
    ("not_received", r"never (arrived|came|received)|not (arrived|received)|lost"),
]
Step = Generator[tuple[str, dict], dict, None]


class BaselineProvider:
    model = "baseline-rules"

    def __init__(self, latency_ms: int = 0):
        self.latency_ms = latency_ms

    def start(self, system: str, tools: list[dict]) -> "ScriptSession":
        return ScriptSession(_plan, self.latency_ms)


class ScriptSession:
    """Drives a generator that yields (tool, args) and receives each tool's output."""

    def __init__(self, plan, latency_ms: int = 0):
        self.plan, self.latency_ms = plan, latency_ms
        self.gen: Step | None = None
        self.ids = count(1)

    def step(self, messages: list[dict]) -> ModelTurn:
        if self.latency_ms:
            time.sleep(self.latency_ms / 1000)
        if self.gen is None:
            self.gen = self.plan(messages[0]["content"])
            name, args = next(self.gen)
        else:
            last = messages[-1]["content"]
            result = json.loads(last[0]["content"]) if isinstance(last, list) else {}
            try:
                name, args = self.gen.send(result)
            except StopIteration:
                return ModelTurn([], "end_turn")
        call = ToolCall(f"call_{next(self.ids)}", name, args)
        raw = [{"type": "tool_use", "id": call.id, "name": name, "input": args}]
        return ModelTurn([call], raw=raw)


def classify(text: str) -> str:
    low = text.lower()
    return next((name for name, rx in INTENTS if re.search(rx, low, re.S)), "other")


def _plan(message: str) -> Step:
    text = message.split("<ticket>", 1)[-1].split("</ticket>", 1)[0]
    text = text.split("\n\n", 1)[-1]  # drop the subject line
    intent = classify(text)

    def done(reply: str, *cites: str):
        return "submit_resolution", {"intent": intent, "reply": reply, "citations": list(cites)}

    def hand_off(reason: str):
        return "escalate_to_human", {
            "intent": intent,
            "reason": reason,
            "reply": "Thanks for writing in. A support specialist will reply shortly.",
        }

    if intent == "other":
        yield hand_off("The rules bot has no script for this.")
        return
    if intent == "policy_question":
        hits = (yield "search_policies", {"query": text})["articles"]
        if not hits:
            yield hand_off("No matching policy article.")
        else:
            yield done(hits[0]["body"], hits[0]["slug"])
        return

    if m := re.search(r"LF-\d+", text, re.I):
        order_id = m[0].upper()
    else:
        orders = (yield "list_orders", {})["orders"]
        if not orders:
            yield hand_off("No orders on this account.")
            return
        order_id = orders[0]["id"]
    order = yield "get_order", {"order_id": order_id}
    if "error" in order:
        yield done(f"I can't find order {order_id} on your account. Could you check the number?")
        return

    if intent == "order_status":
        where = f"Order {order_id} is {order['status']}."
        if order["tracking"]:
            where += f" Your tracking number is {order['tracking']}."
        yield done(where)
        return
    if intent == "refund":
        low = text.lower()
        reason = next((n for n, rx in REASONS if re.search(rx, low)), "changed_mind")
        skus = [i["sku"] for i in order["items"] if i["name"].lower().split()[-1] in low]
        result = yield "refund", {"order_id": order_id, "skus": skus, "reason": reason}
        ok = f"I've refunded {result.get('amount')} for order {order_id}."
    elif intent == "cancel_order":
        result = yield "cancel_order", {"order_id": order_id}
        ok = f"Order {order_id} has been cancelled."
    else:
        m = re.search(r"\d+ [A-Z][\w .]+, [\w .]+, [A-Z]{2} \d{5}", text)
        if not m:
            yield hand_off("Couldn't read the new address.")
            return
        result = yield "change_address", {"order_id": order_id, "address": m[0]}
        ok = f"I've updated the address on order {order_id}."
    if result["status"] == "executed":
        yield done(ok)
    elif result["status"] == "pending":
        yield done(f"A specialist will review your request about order {order_id}.")
    else:
        yield done(f"Sorry, I can't do that for order {order_id}. {result['explanation']}")
