CREATE TABLE customers (
  id    BIGSERIAL PRIMARY KEY,
  email TEXT NOT NULL UNIQUE,
  name  TEXT NOT NULL
);

CREATE SEQUENCE order_number START 100001;

CREATE TABLE orders (
  id           TEXT PRIMARY KEY DEFAULT 'LF-' || nextval('order_number'),
  customer_id  BIGINT NOT NULL REFERENCES customers(id),
  status       TEXT NOT NULL CHECK (status IN ('processing','shipped','delivered','cancelled')),
  address      TEXT NOT NULL,
  tracking     TEXT,
  created_at   TIMESTAMPTZ NOT NULL,
  shipped_at   TIMESTAMPTZ,
  delivered_at TIMESTAMPTZ
);
CREATE INDEX orders_customer ON orders(customer_id);

CREATE TABLE order_items (
  id          BIGSERIAL PRIMARY KEY,
  order_id    TEXT NOT NULL REFERENCES orders(id),
  sku         TEXT NOT NULL,
  name        TEXT NOT NULL,
  price_cents INT  NOT NULL CHECK (price_cents >= 0),
  final_sale  BOOLEAN NOT NULL DEFAULT FALSE,
  UNIQUE (order_id, sku)
);

CREATE TABLE kb_docs (
  slug  TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  body  TEXT NOT NULL,
  tsv   TSVECTOR GENERATED ALWAYS AS (
          setweight(to_tsvector('english', title), 'A') ||
          setweight(to_tsvector('english', body), 'B')) STORED
);
CREATE INDEX kb_docs_tsv ON kb_docs USING GIN (tsv);

CREATE TABLE tickets (
  id          BIGSERIAL PRIMARY KEY,
  external_id TEXT NOT NULL UNIQUE,          -- webhook idempotency key
  from_email  TEXT NOT NULL,
  subject     TEXT NOT NULL,
  body        TEXT NOT NULL,
  status      TEXT NOT NULL DEFAULT 'queued'
              CHECK (status IN ('queued','processing','resolved','awaiting_approval','escalated')),
  intent      TEXT,
  reply       TEXT,
  citations   TEXT[] NOT NULL DEFAULT '{}',
  followup    TEXT,                          -- sent after a person decides
  escalation  TEXT,
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ
);
CREATE INDEX tickets_status ON tickets(status, id DESC);

-- Postgres is the queue. `attempts` doubles as the fencing token.
CREATE TABLE jobs (
  ticket_id   BIGINT PRIMARY KEY REFERENCES tickets(id),
  state       TEXT NOT NULL DEFAULT 'ready' CHECK (state IN ('ready','leased','done','dead')),
  attempts    INT  NOT NULL DEFAULT 0,
  run_after   TIMESTAMPTZ NOT NULL DEFAULT now(),
  lease_until TIMESTAMPTZ,
  last_error  TEXT
);
CREATE INDEX jobs_claimable ON jobs(run_after) WHERE state IN ('ready','leased');

CREATE TABLE runs (
  id           BIGSERIAL PRIMARY KEY,
  ticket_id    BIGINT NOT NULL REFERENCES tickets(id),
  attempt      INT NOT NULL,
  model        TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'running'
               CHECK (status IN ('running','succeeded','failed','superseded')),
  started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  ended_at     TIMESTAMPTZ,
  input_tokens  INT NOT NULL DEFAULT 0,
  output_tokens INT NOT NULL DEFAULT 0,
  cache_read_tokens  INT NOT NULL DEFAULT 0,
  cache_write_tokens INT NOT NULL DEFAULT 0,
  cost_usd     NUMERIC(12,6) NOT NULL DEFAULT 0,
  error        TEXT
);
CREATE INDEX runs_ticket ON runs(ticket_id);

CREATE TABLE steps (
  id      BIGSERIAL PRIMARY KEY,
  run_id  BIGINT NOT NULL REFERENCES runs(id),
  kind    TEXT NOT NULL CHECK (kind IN ('model','tool','guard')),
  name    TEXT NOT NULL,
  input   JSONB,
  output  JSONB,
  ms      INT NOT NULL,
  at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX steps_run ON steps(run_id, id);

-- Every action the model asks for is recorded, including the ones policy refuses.
CREATE TABLE actions (
  id           BIGSERIAL PRIMARY KEY,
  ticket_id    BIGINT NOT NULL REFERENCES tickets(id),
  type         TEXT NOT NULL CHECK (type IN ('refund','cancel_order','change_address')),
  order_id     TEXT NOT NULL,                -- as requested; may not exist
  params       JSONB NOT NULL,
  amount_cents INT NOT NULL DEFAULT 0,
  status       TEXT NOT NULL CHECK (status IN ('executed','pending','denied','rejected')),
  rule         TEXT NOT NULL,
  explanation  TEXT NOT NULL,
  idem_key     TEXT NOT NULL UNIQUE,
  decided_by   TEXT,
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at   TIMESTAMPTZ
);
CREATE INDEX actions_ticket ON actions(ticket_id);
CREATE INDEX actions_order ON actions(order_id);
CREATE INDEX actions_pending ON actions(id) WHERE status = 'pending';

-- The ledger. One refund per order item, enforced by the database itself.
CREATE TABLE refunds (
  order_item_id BIGINT PRIMARY KEY REFERENCES order_items(id),
  action_id     BIGINT NOT NULL REFERENCES actions(id),
  amount_cents  INT NOT NULL CHECK (amount_cents >= 0),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
