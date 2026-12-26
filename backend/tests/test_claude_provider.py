"""Drives the real Anthropic SDK against a local stand-in for the API."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import anthropic
import pytest
from evals.world import O, customer, order

from resolvedesk import worker
from resolvedesk.config import Settings
from resolvedesk.pricing import Usage, cost_usd
from resolvedesk.providers.base import PermanentError
from resolvedesk.providers.claude import ClaudeProvider
from resolvedesk.tickets import ingest


@pytest.fixture
def fake_api():
    seen, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            status, body = replies.pop(0)
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = anthropic.Anthropic(
        api_key="test", base_url=f"http://127.0.0.1:{server.server_port}", max_retries=0
    )
    yield ClaudeProvider("claude-sonnet-5-6", "low", client), seen, replies
    server.shutdown()


def message(content, stop="tool_use"):
    return 200, {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-6",
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_read_input_tokens": 1000,
            "cache_creation_input_tokens": 0,
        },
    }


def tool(name, **args):
    return {"type": "tool_use", "id": f"toolu_{name}", "name": name, "input": args}


def test_full_ticket_through_the_sdk(pool, fake_api):
    provider, seen, replies = fake_api
    with pool.connection() as conn:
        oid = order(
            conn, customer(conn, "a@example.com"), O("delivered", ("MUG-ENM",), delivered=2), "t"
        )["id"]
        ingest(conn, "x", "a@example.com", "Mug", "My mug broke")
    thinking = {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    replies += [
        message([thinking, tool("refund", order_id=oid, skus=[], reason="damaged")]),
        message([{"type": "text", "text": "Done"}], stop="end_turn"),  # forgets to finish
        message(
            [
                tool(
                    "submit_resolution",
                    intent="refund",
                    reply="I've refunded $18.00.",
                    citations=[],
                )
            ]
        ),
    ]
    s = Settings()
    worker.process(pool, provider, worker.claim(pool, 60), s)

    first, second, third = seen
    assert "temperature" not in first and first["tool_choice"] == {"type": "auto"}
    assert first["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert all(
        t["strict"] and t["input_schema"]["additionalProperties"] is False for t in first["tools"]
    )
    assert second["messages"][1]["content"][0] == thinking  # returned unchanged
    result = second["messages"][2]["content"][0]
    assert result["tool_use_id"] == "toolu_refund" and '"executed"' in result["content"]
    assert "Finish by calling" in third["messages"][-1]["content"]
    with pool.connection() as conn:
        assert conn.execute("SELECT status FROM tickets").fetchone()["status"] == "resolved"
        run = conn.execute("SELECT * FROM runs").fetchone()
    assert run["cache_read_tokens"] == 3000
    assert float(run["cost_usd"]) == pytest.approx(3 * (100 * 2 + 50 * 10 + 1000 * 0.1) / 1e6)


def test_refusal_goes_to_a_person(pool, fake_api):
    provider, _, replies = fake_api
    with pool.connection() as conn:
        ingest(conn, "x", "a@example.com", "s", "b")
    replies.append(message([], stop="refusal"))
    worker.process(pool, provider, worker.claim(pool, 60), Settings())
    with pool.connection() as conn:
        t = conn.execute("SELECT status, escalation FROM tickets").fetchone()
    assert t["status"] == "escalated" and "refusal" in t["escalation"]


def test_bad_key_is_permanent(fake_api):
    provider, _, replies = fake_api
    replies.append(
        (401, {"type": "error", "error": {"type": "authentication_error", "message": "no"}})
    )
    with pytest.raises(PermanentError):
        provider.start("s", []).step([{"role": "user", "content": "hi"}])


def test_haiku_long_prompt_price():
    assert cost_usd("claude-haiku-5-5", Usage(input=100_000)) == pytest.approx(0.01)
    assert cost_usd("claude-haiku-5-5", Usage(input=200_000)) == pytest.approx(0.10)
