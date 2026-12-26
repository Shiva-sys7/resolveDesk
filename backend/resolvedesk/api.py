import hashlib
import hmac
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from . import actions, metrics
from .config import settings
from .db import make_pool, migrate
from .tickets import ingest

ROOT = Path(__file__).resolve().parents[2]
RESULTS = Path(os.environ.get("RESULTS_DIR") or ROOT / "evals" / "results")
S = settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    migrate(S.database_url)
    app.state.pool = make_pool(S.database_url)
    yield
    app.state.pool.close()


app = FastAPI(title="ResolveDesk", lifespan=lifespan)


def db(request: Request):
    with request.app.state.pool.connection() as conn:
        yield conn


def operator(authorization: str = Header(default="")) -> str:
    if not hmac.compare_digest(authorization.encode(), f"Bearer {S.operator_token}".encode()):
        raise HTTPException(401, "Missing or wrong operator token")
    return "operator"


class TicketIn(BaseModel):
    from_email: str = Field(min_length=3, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")
    subject: str = Field(max_length=300)
    body: str = Field(min_length=1, max_length=10_000)


class WebhookTicket(TicketIn):
    external_id: str = Field(min_length=1, max_length=200)


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/readyz")
def readyz(conn=Depends(db)):
    conn.execute("SELECT 1")
    return {"ok": True}


async def signed_ticket(
    request: Request, x_timestamp: str = Header(), x_signature: str = Header()
) -> WebhookTicket:
    """Check HMAC-SHA256 over "timestamp.body" and refuse messages older than five minutes."""
    body = await request.body()
    want = hmac.new(
        S.webhook_secret.encode(), x_timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(want.encode(), x_signature.encode()):
        raise HTTPException(401, "Bad signature")
    if not x_timestamp.isdigit() or abs(time.time() - int(x_timestamp)) > 300:
        raise HTTPException(401, "Stale timestamp")
    try:
        return WebhookTicket.model_validate_json(body)
    except ValidationError as e:
        raise HTTPException(422, json.loads(e.json(include_input=False))) from e


@app.post("/webhooks/tickets", status_code=202)
def webhook(t: WebhookTicket = Depends(signed_ticket), conn=Depends(db)):
    return ingest(conn, t.external_id, t.from_email, t.subject, t.body)


@app.post("/api/tickets", status_code=202, dependencies=[Depends(operator)])
def create_ticket(t: TicketIn, conn=Depends(db)):
    return ingest(conn, f"ui-{uuid.uuid4()}", t.from_email, t.subject, t.body)


@app.get("/api/tickets", dependencies=[Depends(operator)])
def list_tickets(status: str | None = None, limit: int = 50, conn=Depends(db)):
    return conn.execute(
        """SELECT id, from_email, subject, status, intent, created_at, finished_at FROM tickets
           WHERE (%s::text IS NULL OR status = %s) ORDER BY id DESC LIMIT %s""",
        (status, status, max(1, min(limit, 200))),
    ).fetchall()


@app.get("/api/tickets/{ticket_id}", dependencies=[Depends(operator)])
def get_ticket(ticket_id: int, conn=Depends(db)):
    t = conn.execute("SELECT * FROM tickets WHERE id=%s", (ticket_id,)).fetchone()
    if t is None:
        raise HTTPException(404, "No such ticket")
    acts = conn.execute(
        "SELECT * FROM actions WHERE ticket_id=%s ORDER BY id", (ticket_id,)
    ).fetchall()
    run = conn.execute(
        """SELECT *, cost_usd::float AS cost_usd,
             extract(epoch FROM coalesce(ended_at, now()) - started_at)::float AS seconds
           FROM runs WHERE ticket_id=%s ORDER BY id DESC LIMIT 1""",
        (ticket_id,),
    ).fetchone()
    steps = (
        conn.execute(
            "SELECT id, kind, name, input, output, ms FROM steps WHERE run_id=%s ORDER BY id",
            (run["id"],),
        ).fetchall()
        if run
        else []
    )
    return {**t, "actions": acts, "run": run, "steps": steps}


@app.post("/api/actions/{action_id}/decision")
def decide(action_id: int, d: DecisionIn, who: str = Depends(operator), conn=Depends(db)):
    try:
        return actions.decide(conn, action_id, d.decision == "approve", who, datetime.now(UTC))
    except actions.NotPending as e:
        raise HTTPException(409, "This action was already decided") from e


@app.get("/api/metrics", dependencies=[Depends(operator)])
def get_metrics(conn=Depends(db)):
    return metrics.snapshot(conn)


@app.get("/api/evals", dependencies=[Depends(operator)])
def get_evals():
    out = {}
    for path in sorted(RESULTS.glob("*.json")):
        out[path.stem] = json.loads(path.read_text())
    return out


if (ROOT / "frontend" / "dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "frontend" / "dist", html=True))
