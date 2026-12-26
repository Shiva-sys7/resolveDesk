# Customer brief: Larkfield

*Larkfield is fictional. This is the document I would write before building for a real customer. Items marked "ask" are open questions, not findings.*

## The problem

Support staff spend their time on requests with a clear answer in the order system or a policy page. The unusual tickets, such as injuries or legal threats, wait in the same queue.

## What the customer needs to be true

| Requirement | How the system meets it |
|---|---|
| No refund outside policy | Policy engine, checked by the red-team audit |
| People decide the expensive cases | Approval queue with the reason shown |
| Urgent tickets reach a person | Escalation rules, measured as escalation recall |
| Every decision can be explained | Full trace of model steps, tools and rules |
| Card numbers never reach the model | Removed before the ticket is stored |

## Ask in the first week

1. How many tickets arrive per day, and what share is each type?
2. What does one ticket cost today, and how long does a customer wait?
3. Which mistakes are embarrassing, and which are unacceptable?
4. Who owns the refund limits, and how often do they change?
5. Can we have 200 past tickets with their real outcomes for the eval set?

## Rollout

Each step needs the one before it to hold for two weeks. The customer should agree to these thresholds before launch.

| Step | What the agent does | Move on when |
|---|---|---|
| 1. Shadow | Drafts only | 90% of drafts are sent without a factual edit |
| 2. Questions | Answers order status and policy questions | Reopened tickets are no higher than for staff |
| 3. Small actions | Refunds up to $25, cancellations | No refund outside policy in the weekly audit |
| 4. Full limits | The limits in `policy.py` | Reviewed monthly |

To stop at any point, stop the worker. New tickets stay safely in the queue. Approvals still work, because the API runs separately.

## How we would know it worked

- **Main measure:** share of tickets resolved without a person *and* not reopened within 7 days
- **Must not get worse:** customer satisfaction, refund cost per order, time to reach a person on urgent tickets
