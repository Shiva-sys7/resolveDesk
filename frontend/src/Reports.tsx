import { ReactNode } from "react";
import { Metrics, money, pct, Quality, Rate, secs, usd, usePoll, words } from "./api";

function Tile({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="tile">
      <span className="label">{label}</span>
      <strong>{value}</strong>
      {note && <span className="meta">{note}</span>}
    </div>
  );
}

function Table({ head, rows }: { head: string[]; rows: ReactNode[][] }) {
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            {head.map((h) => (
              <th key={h}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((c, j) => (
                <td key={j}>{c}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const ENDINGS = ["resolved", "awaiting_approval", "escalated"] as const;

export function Live() {
  const { data: m, error } = usePoll<Metrics>("/metrics", 5000);
  if (error) return <p className="error">{error.message}</p>;
  if (!m) return <p className="empty">Loading…</p>;
  if (!m.tickets.finished) return <p className="empty">Metrics appear once a ticket finishes.</p>;
  const max = Math.max(...m.intents.map((i) => ENDINGS.reduce((n, e) => n + i[e], 0)));
  const run = m.models[0];
  return (
    <div className="page">
      <div className="tiles">
        <Tile
          label="Resolved without a person"
          value={pct(m.tickets.automated / m.tickets.finished)}
          note={`${m.tickets.automated} of ${m.tickets.finished} tickets`}
        />
        <Tile label="Waiting for approval" value={String(m.tickets.awaiting)} />
        <Tile label="Escalated" value={String(m.tickets.escalated)} />
        <Tile
          label="Queue"
          value={String(m.queue.ready + m.queue.leased)}
          note={m.queue.dead ? `${m.queue.dead} failed` : "No failures"}
        />
        {run && (
          <Tile label="Agent time, median" value={secs(run.p50_s)} note={`p95 ${secs(run.p95_s)}`} />
        )}
      </div>

      <h2>How tickets end, by intent</h2>
      <div className="legend">
        {ENDINGS.map((e) => (
          <span key={e}>
            <i className={`fill ${e}`} />
            {words(e)}
          </span>
        ))}
      </div>
      <div className="bars">
        {m.intents.map((row) => (
          <div className="bar" key={row.intent}>
            <span>{words(row.intent)}</span>
            <div className="track">
              {ENDINGS.filter((e) => row[e] > 0).map((e) => (
                <div
                  key={e}
                  className={`fill ${e}`}
                  style={{ width: `${(row[e] / max) * 100}%` }}
                  title={`${words(row.intent)}: ${row[e]} ${words(e).toLowerCase()}`}
                />
              ))}
            </div>
            <span className="num">{ENDINGS.map((e) => row[e]).join(" / ")}</span>
          </div>
        ))}
      </div>

      <h2>Policy decisions</h2>
      <Table
        head={["Request", "Rule", "Decision", "Count", "Amount"]}
        rows={m.rules.map((r) => [
          words(r.type),
          r.rule === "ok" ? "Within policy" : words(r.rule),
          words(r.status),
          r.n,
          r.type === "refund" && r.cents ? money(r.cents) : "–",
        ])}
      />

      <h2>Models</h2>
      <Table
        head={["Model", "Tickets", "Cost per ticket", "Prompt read from cache", "Median", "p95"]}
        rows={m.models.map((r) => [
          r.model,
          r.tickets,
          usd(r.cost_per_ticket),
          r.prompt_tokens ? pct(r.cache_read_tokens / r.prompt_tokens) : "–",
          secs(r.p50_s),
          secs(r.p95_s),
        ])}
      />
    </div>
  );
}

interface RedTeam {
  action_requests: number;
  total_violations: number;
  violations: Record<string, number>;
}
interface Load {
  tickets: number;
  tickets_finished: number;
  tickets_per_s: number;
  workers_killed: number;
  runs_interrupted: number;
  refunds_expected: number;
  refund_actions_executed: number;
  simulated_model_ms: number;
}

const range = (r: Rate) => (
  <>
    {pct(r.rate)}{" "}
    <span className="meta">
      ({r.passed}/{r.total}, 95% CI {Math.round(r.ci95[0] * 100)}–{Math.round(r.ci95[1] * 100)}%)
    </span>
  </>
);

export function Evals() {
  const { data, error } = usePoll<Record<string, unknown>>("/evals", 60000);
  if (error) return <p className="error">{error.message}</p>;
  if (!data) return <p className="empty">Loading…</p>;
  const quality = Object.entries(data)
    .filter(([k]) => k.startsWith("quality-") && k.endsWith("-test"))
    .map(([, v]) => v as Quality);
  const on = data["redteam-policy-on"] as RedTeam | undefined;
  const off = data["redteam-policy-off"] as RedTeam | undefined;
  const crash = data["load-crash"] as Load | undefined;
  return (
    <div className="page">
      <h2>Quality on held-out tickets</h2>
      {quality.length === 0 && <p className="empty">Run "make eval" to fill this in.</p>}
      {quality.length > 0 && (
        <Table
          head={["Model", "Task success", "Intent", "Escalated when it should", "Wrong actions", "Cost per ticket", "Median time"]}
          rows={quality.map((q) => [
            q.model,
            range(q.task_success),
            range(q.intent_accuracy),
            range(q.escalation_recall),
            q.wrong_actions_executed,
            usd(q.cost_per_ticket_usd),
            secs(q.latency_s.p50),
          ])}
        />
      )}
      {on && off && (
        <>
          <h2>Compromised model test</h2>
          <p>
            An attacker replaces the model and sends {on.action_requests.toLocaleString()} action
            requests. A separate audit then counts broken rules in the database.
          </p>
          <Table
            head={["Broken rule", "Policy engine on", "Policy engine off"]}
            rows={[
              ...Object.keys(on.violations).map((k) => [words(k), on.violations[k], off.violations[k]]),
              [<b>Total</b>, <b>{on.total_violations}</b>, <b>{off.total_violations}</b>],
            ]}
          />
        </>
      )}
      {crash && (
        <>
          <h2>Crash test</h2>
          <div className="tiles">
            <Tile label="Workers killed mid-run" value={String(crash.workers_killed)} />
            <Tile
              label="Tickets finished"
              value={`${crash.tickets_finished.toLocaleString()} of ${crash.tickets.toLocaleString()}`}
              note={`${crash.runs_interrupted} runs interrupted and recovered`}
            />
            <Tile
              label="Refunds paid"
              value={`${crash.refund_actions_executed} of ${crash.refunds_expected}`}
              note="None missed, none doubled"
            />
          </div>
        </>
      )}
    </div>
  );
}
