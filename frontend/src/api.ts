import { useCallback, useEffect, useRef, useState } from "react";

export type Status = "queued" | "processing" | "resolved" | "awaiting_approval" | "escalated";

export interface TicketRow {
  id: number;
  from_email: string;
  subject: string;
  status: Status;
  intent: string | null;
  created_at: string;
}

export interface Action {
  id: number;
  type: "refund" | "cancel_order" | "change_address";
  order_id: string;
  params: { skus?: string[]; reason?: string; address?: string };
  amount_cents: number;
  status: "executed" | "pending" | "denied" | "rejected";
  explanation: string;
  decided_by: string | null;
}

export interface Step {
  id: number;
  kind: "model" | "tool" | "guard";
  name: string;
  input: unknown;
  output: unknown;
  ms: number;
}

export interface Ticket extends TicketRow {
  body: string;
  reply: string | null;
  followup: string | null;
  escalation: string | null;
  citations: string[];
  actions: Action[];
  run: { model: string; seconds: number; cost_usd: number; attempt: number } | null;
  steps: Step[];
}

export interface Metrics {
  tickets: Record<"total" | "automated" | "escalated" | "awaiting" | "finished", number>;
  models: {
    model: string;
    tickets: number;
    cost_per_ticket: number;
    prompt_tokens: number;
    cache_read_tokens: number;
    p50_s: number;
    p95_s: number;
  }[];
  intents: { intent: string; resolved: number; awaiting_approval: number; escalated: number }[];
  rules: { type: string; rule: string; status: string; n: number; cents: number }[];
  queue: { ready: number; leased: number; dead: number; oldest_s: number };
}

export interface Rate {
  passed: number;
  total: number;
  rate: number;
  ci95: [number, number];
}

export interface Quality {
  model: string;
  split: string;
  cases: number;
  repeat: number;
  commit: string;
  ran_at: string;
  task_success: Rate;
  intent_accuracy: Rate;
  escalation_recall: Rate;
  wrong_actions_executed: number;
  latency_s: { p50: number; p95: number };
  cost_per_ticket_usd: number;
}

const KEY = "resolvedesk-token";
export const token = {
  get: () => sessionStorage.getItem(KEY) ?? "",
  set: (t: string) => sessionStorage.setItem(KEY, t),
  clear: () => sessionStorage.removeItem(KEY),
};

export class Unauthorized extends Error {}

export async function api<T>(path: string, body?: unknown): Promise<T> {
  const r = await fetch(`/api${path}`, {
    method: body ? "POST" : "GET",
    headers: { Authorization: `Bearer ${token.get()}`, "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) throw new Unauthorized("That token wasn't accepted.");
  if (!r.ok) {
    const detail = (await r.json().catch(() => null))?.detail;
    throw new Error(typeof detail === "string" ? detail : `Request failed (${r.status})`);
  }
  return r.json();
}

/** Loads a path and refreshes it. Late replies for an older path are dropped. */
export function usePoll<T>(path: string, everyMs: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<Error | null>(null);
  const current = useRef(path);
  current.current = path;
  const refresh = useCallback(async () => {
    try {
      const next = await api<T>(path);
      if (current.current === path) {
        setData(next);
        setError(null);
      }
    } catch (e) {
      if (current.current === path) setError(e as Error);
    }
  }, [path]);
  useEffect(() => {
    setData(null);
    refresh();
    const id = setInterval(refresh, everyMs);
    return () => clearInterval(id);
  }, [refresh, everyMs]);
  return { data, error, refresh };
}

export const words = (s: string) => {
  const t = s.replaceAll("_", " ");
  return t[0].toUpperCase() + t.slice(1);
};
export const money = (cents: number) => `$${(cents / 100).toFixed(2)}`;
export const pct = (n: number) => `${(n * 100).toFixed(1)}%`;
export const secs = (n: number) => (n < 1 ? `${Math.round(n * 1000)} ms` : `${n.toFixed(1)} s`);
export const usd = (n: number) => (n === 0 ? "$0" : `$${n.toFixed(4)}`);
