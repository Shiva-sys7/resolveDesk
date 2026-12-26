# ResolveDesk

A support agent that reads customer emails, looks up orders and policies, and issues refunds, cancellations and address changes. The model proposes each action. A deterministic policy engine decides whether it happens, needs a person, or is refused.

Larkfield, the outdoor gear shop in this repo, is fictional, and all of its data is synthetic.

![Approving a refund in the dashboard](docs/img/inbox.png)

## Results

Every number comes from a committed file in [`evals/results`](evals/results), measured on a 2-core machine.

| Question | Result |
|---|---|
| Can a fully compromised model break the refund rules? | **0 violations in 8,000 action requests.** With the policy engine off, the same attack causes 4,426. |
| Does a crash lose tickets or pay twice? | **1,000 of 1,000 tickets finished and 250 of 250 refunds were paid once**, with 28 workers killed and 212 runs interrupted. |
| Does policy search find the right article? | **Recall@3 went from 22% to 100%** on 18 questions after replacing the default Postgres query. |
| How much time does the system add to the model? | 18 ms median per ticket |
| How fast are webhooks acknowledged? | 68 ms p95 with 16 concurrent clients, at about 395 requests per second |
| How good is the keyword bot that a model must beat? | 62.9% task success on 70 held-out tickets (95% CI 51–73%) |

**Claude's quality, cost and latency haven't been measured yet.** That takes an API key and `make eval`. The crash and load tests use the keyword bot with a simulated 300 ms model delay.

## Run it

You need Docker.

```bash
cp .env.example .env
make up      # http://localhost:8000, operator token: dev-only-change-me
make demo    # adds a shop and 31 sample tickets
```

This starts with the free keyword bot. To use Claude, set `PROVIDER=claude` and `ANTHROPIC_API_KEY` in `.env`, then run `make up` again.

## How it works

```mermaid
flowchart LR
  W[Signed webhook] --> A[FastAPI]
  A -->|ticket + job, one transaction| P[(Postgres)]
  P -->|lease| K[Worker: agent loop]
  K <--> M[Claude or keyword bot]
  K -->|requested action| E{Policy engine}
  E -->|allow| L[Orders and refund ledger]
  E -->|review| H[Person approves]
  E -->|deny| K
  H --> L
  K --> G[Reply guard] --> C[Customer reply]
```

- **The model never sets identity or amounts.** The customer comes from the ticket's email address, and refund amounts come from the order.
- **Limits are cumulative**, so splitting a large refund into small ones still triggers review.
- **Approvals are checked again.** If a parcel ships while a request waits, approving it no longer reroutes the parcel.
- **Workers can die at any time.** Jobs are leased, stale workers are fenced off, and the ledger allows one refund per item.
- **Replies are checked before sending.** The guard blocks amounts and order numbers the agent never saw, and claims that something is done when it isn't.
- **No ticket is dropped.** After three failed attempts, it goes to a person.

[docs/DESIGN.md](docs/DESIGN.md) covers the tradeoffs. [docs/CUSTOMER_BRIEF.md](docs/CUSTOMER_BRIEF.md) covers the customer problem and rollout plan.

## Evals

```bash
make setup            # local Python and a test database
make test             # 43 tests
make eval-baseline    # keyword bot on the held-out tickets
make eval             # Claude, 70 tickets x 3, costs money
make eval MODEL=claude-haiku-5-5
make eval-retrieval
make redteam
make load
make crash
```

The dataset has 100 labelled tickets: 30 for development and 70 held out. Each one runs through the real queue, tools and database with its own customer. Grading is deterministic. A ticket passes only if the database changes, final status and required facts are all right.

Tune prompts on `--split dev` only. The held-out score means something only while nobody tunes against it.

### What the evals caught

- **False "cancelled" replies.** The reply guard treated any rule starting with `already_` as proof that the work was done. `already_shipped` means the opposite, so 344 replies in the first red-team run wrongly told customers that their order was cancelled. That is now fixed, with a regression test.
- **Useless policy search.** The standard Postgres query needs every word to match, so it missed 14 of 18 natural questions.

## Limits

- One author wrote the tickets, the labels and the keyword bot. Real tickets will be messier, and 70 cases give wide error bars.
- The retrieval test covers 12 short articles, and its 18 questions were also used to choose the method. A larger library would need a new comparison.
- The red team tests the rules it knows about. It can't show that the rules themselves are right.
- A customer can lie about damage. Refunds up to $100 are paid without photos, which is a business choice.
- The webhook trusts the sender's email address. A real deployment must verify it at the mail gateway.
- Operators share one token. Production needs single sign-on and named approvers.
- Orders and refunds live in the local database. A real payment provider needs its own idempotency key and reconciliation.
