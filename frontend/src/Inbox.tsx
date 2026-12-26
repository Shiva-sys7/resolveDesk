import { useEffect, useState } from "react";
import { Action, api, money, secs, Status, Step, Ticket, TicketRow, usd, usePoll, words } from "./api";

const FILTERS: [string, string][] = [
  ["", "All"],
  ["awaiting_approval", "Needs approval"],
  ["escalated", "Escalated"],
  ["resolved", "Resolved"],
];

export function Badge({ status }: { status: Status | Action["status"] }) {
  return <span className={`badge ${status}`}>{words(status)}</span>;
}

export function Inbox() {
  const [filter, setFilter] = useState("");
  const [picked, setPicked] = useState<number | null>(null);
  const [writing, setWriting] = useState(false);
  const { data, error, refresh } = usePoll<TicketRow[]>(
    `/tickets${filter && `?status=${filter}`}`,
    3000,
  );
  useEffect(() => {
    if (data?.length && picked === null) setPicked(data[0].id);
  }, [data, picked]);

  return (
    <div className="inbox">
      <section className="list" aria-label="Tickets">
        <div className="toolbar">
          <div className="filters" role="group" aria-label="Filter tickets">
            {FILTERS.map(([value, label]) => (
              <button key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>
                {label}
              </button>
            ))}
          </div>
          <button className="primary" onClick={() => setWriting(true)}>
            New ticket
          </button>
        </div>
        {error && <p className="error">{error.message}</p>}
        {data?.length === 0 && <p className="empty">No tickets here.</p>}
        <ul>
          {data?.map((t) => (
            <li key={t.id}>
              <button
                className="row"
                aria-current={picked === t.id}
                onClick={() => {
                  setPicked(t.id);
                  setWriting(false);
                }}
              >
                <span className="subject">{t.subject}</span>
                <Badge status={t.status} />
                <span className="from">{t.from_email}</span>
                <span className="num">#{t.id}</span>
              </button>
            </li>
          ))}
        </ul>
      </section>
      <section className="detail" aria-label="Ticket">
        {writing ? (
          <NewTicket
            onDone={(id) => {
              setWriting(false);
              setFilter("");
              if (id) setPicked(id);
              refresh();
            }}
          />
        ) : picked ? (
          <Detail key={picked} id={picked} onChange={refresh} />
        ) : (
          <p className="empty">Pick a ticket to see how it was handled.</p>
        )}
      </section>
    </div>
  );
}

function NewTicket({ onDone }: { onDone: (id?: number) => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function send(form: FormData) {
    setBusy(true);
    try {
      onDone((await api<{ id: number }>("/tickets", Object.fromEntries(form))).id);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return (
    <form
      className="compose"
      onSubmit={(e) => {
        e.preventDefault();
        send(new FormData(e.currentTarget));
      }}
    >
      <h2>New ticket</h2>
      <label>
        Customer email
        <input name="from_email" type="email" required defaultValue="demo@example.com" />
      </label>
      <label>
        Subject
        <input name="subject" required maxLength={300} />
      </label>
      <label>
        Message
        <textarea name="body" required rows={7} maxLength={10000} />
      </label>
      {error && <p className="error">{error}</p>}
      <div className="buttons">
        <button className="primary" disabled={busy}>
          Send to agent
        </button>
        <button type="button" onClick={() => onDone()}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function Detail({ id, onChange }: { id: number; onChange: () => void }) {
  const { data: t, error, refresh } = usePoll<Ticket>(`/tickets/${id}`, 3000);
  if (error) return <p className="error">{error.message}</p>;
  if (!t) return <p className="empty">Loading…</p>;
  const done = () => {
    refresh();
    onChange();
  };
  return (
    <article>
      <header>
        <h2>{t.subject}</h2>
        <Badge status={t.status} />
      </header>
      <p className="meta">
        {t.from_email}
        {t.intent && ` · ${words(t.intent)}`}
        {t.run && ` · ${t.run.model} · ${secs(t.run.seconds)} · ${usd(t.run.cost_usd)}`}
        {t.run && t.run.attempt > 1 && ` · attempt ${t.run.attempt}`}
      </p>
      <blockquote>{t.body}</blockquote>
      {t.actions.map((a) => (
        <ActionCard key={a.id} a={a} onDone={done} />
      ))}
      {t.escalation && (
        <div className="note">
          <h3>Why a person is needed</h3>
          <p>{t.escalation}</p>
        </div>
      )}
      {t.reply && (
        <div className="reply">
          <h3>Reply sent</h3>
          <p>{t.reply}</p>
          {t.citations.length > 0 && (
            <p className="meta">Based on: {t.citations.map(words).join(", ")}</p>
          )}
        </div>
      )}
      {t.followup && (
        <div className="reply">
          <h3>Follow-up sent</h3>
          <p>{t.followup}</p>
        </div>
      )}
      {t.steps.length > 0 && <Trace steps={t.steps} />}
    </article>
  );
}

function ActionCard({ a, onDone }: { a: Action; onDone: () => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function decide(decision: "approve" | "reject") {
    setBusy(true);
    try {
      await api(`/actions/${a.id}/decision`, { decision });
      setError("");
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
    onDone();
  }
  const what = {
    refund: `Refund ${a.amount_cents ? money(a.amount_cents) : ""}`.trim(),
    cancel_order: "Cancel order",
    change_address: "Change address",
  }[a.type];
  return (
    <div className={`action ${a.status}`}>
      <div>
        <h3>
          {what} on {a.order_id}
        </h3>
        <Badge status={a.status} />
      </div>
      <p>{a.explanation}</p>
      {a.params.address && <p>New address: {a.params.address}</p>}
      {a.params.reason && <p>Customer's reason: {words(a.params.reason).toLowerCase()}</p>}
      {a.status === "pending" && (
        <div className="buttons">
          <button className="primary" disabled={busy} onClick={() => decide("approve")}>
            Approve
          </button>
          <button disabled={busy} onClick={() => decide("reject")}>
            Reject
          </button>
        </div>
      )}
      {error && <p className="error">{error}</p>}
    </div>
  );
}

function Trace({ steps }: { steps: Step[] }) {
  return (
    <div className="trace">
      <h3>What the agent did</h3>
      <ol>
        {steps.map((s) => (
          <li key={s.id} className={s.kind}>
            <details>
              <summary>
                <span className="kind">{s.kind}</span>
                <code>{s.name}</code>
                <span className="num">{s.ms} ms</span>
              </summary>
              {s.input != null && <pre>{JSON.stringify(s.input, null, 2)}</pre>}
              <pre>{JSON.stringify(s.output, null, 2)}</pre>
            </details>
          </li>
        ))}
      </ol>
    </div>
  );
}
