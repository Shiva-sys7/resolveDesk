import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient

from resolvedesk.api import app
from resolvedesk.config import DEV_SECRET, Settings

AUTH = {"Authorization": f"Bearer {DEV_SECRET}"}
TICKET = {"external_id": "z1", "from_email": "a@example.com", "subject": "s", "body": "hello"}


@pytest.fixture
def client(pool):
    with TestClient(app) as c:
        yield c


def signed(client, body: bytes, ts=None, secret=DEV_SECRET):
    ts = str(int(ts or time.time()))
    sig = hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return client.post(
        "/webhooks/tickets", content=body, headers={"X-Timestamp": ts, "X-Signature": sig}
    )


def test_webhook_signature_replay_and_duplicates(client):
    body = json.dumps(TICKET).encode()
    assert signed(client, body, secret="wrong").status_code == 401
    assert signed(client, body, ts=time.time() - 600).status_code == 401
    assert signed(client, b'{"external_id": "z1"}').status_code == 422
    first, again = signed(client, body), signed(client, body)
    assert first.status_code == 202 and not first.json()["duplicate"]
    assert again.json() == {"id": first.json()["id"], "duplicate": True}


@pytest.mark.parametrize("path", ["/api/tickets", "/api/tickets/1", "/api/metrics", "/api/evals"])
def test_reads_need_a_token(client, path):
    assert client.get(path).status_code == 401


def test_decision_needs_a_token(client):
    assert client.post("/api/actions/1/decision", json={"decision": "approve"}).status_code == 401
    r = client.post("/api/actions/1/decision", json={"decision": "approve"}, headers=AUTH)
    assert r.status_code == 409


def test_ticket_detail_and_metrics(client):
    tid = client.post("/api/tickets", json=TICKET, headers=AUTH).json()["id"]
    assert client.get(f"/api/tickets/{tid}", headers=AUTH).json()["status"] == "queued"
    assert client.get("/api/metrics", headers=AUTH).json()["queue"]["ready"] == 1


def test_production_refuses_default_secrets():
    with pytest.raises(RuntimeError):
        Settings(env="production").check()
