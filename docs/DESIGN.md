# Design decisions

## Rules live in code, not in the prompt

A prompt can lower the chance of a bad refund. It can't guarantee anything, because ticket text is written by strangers. `policy.py` is a set of pure functions with no database, clock or model, so every boundary can be tested directly.

**Cost:** a policy change needs a code change. If the support team edits rules often, move the limits into a table with an approval history.

## Postgres is the queue

The ticket and its job are written in one transaction, so there is no gap where a ticket exists but never runs. Workers claim jobs with `FOR UPDATE SKIP LOCKED`.

**Cost:** polling adds up to 0.3 seconds, and very high volume would strain the database. In the load test, two worker processes handled 20 tickets per second, about 1.7 million a day. I would look at a dedicated queue well before that point, but not at launch.

## Retries can't pay twice

There are three layers, because each one covers a gap in the others:

1. **Idempotency key** per ticket, action and arguments. A repeated request returns the first result.
2. **Fencing token.** Each lease has an attempt number, checked in the same transaction as the action. A worker that lost its lease can't write.
3. **Primary key on the refunded item.** If a model asks again with different arguments, the database still refuses.

A retried run also tells the model what was already done, so the reply stays accurate.

## No forced tool calls

Claude Sonnet 5.6 rejects a forced `tool_choice` and sampling parameters such as `temperature`. The loop uses `auto`, strict tool schemas and one reminder if the model ends without a resolution. After that, a person gets the ticket.

Thinking blocks go back unchanged. The system prompt and tools form a stable cached prefix, and ticket text comes after it.

## The reply guard is a net, not a proof

It uses patterns to catch invented amounts, unknown order numbers and false claims of completion. A creative phrasing can get past it. Money is still safe, because money depends on the policy engine and not on the reply.

## Why keep a keyword bot

It answers "what does the model add?" with a number, runs free in CI, and lets the crash and load tests repeat exactly. It fails on tickets that imply a request without naming it (1 of 10) and on tickets with two requests (0 of 4). Those are the cases where a model should earn its cost.

## What I would build next

1. Run Claude on the held-out set, three times per ticket, and compare Sonnet with Haiku on cost per *successful* ticket.
2. Shadow mode: the agent drafts, people send, and the difference becomes new eval cases.
3. Named operators and an audit export.
