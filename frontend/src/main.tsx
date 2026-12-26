import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, token, Unauthorized } from "./api";
import { Inbox } from "./Inbox";
import { Evals, Live } from "./Reports";
import "./style.css";

const TABS = { inbox: ["Inbox", Inbox], metrics: ["Metrics", Live], evals: ["Evals", Evals] } as const;
type Tab = keyof typeof TABS;
const fromHash = (): Tab => {
  const h = location.hash.slice(1);
  return h in TABS ? (h as Tab) : "inbox";
};

function SignIn({ onDone }: { onDone: () => void }) {
  const [error, setError] = useState("");
  async function submit(value: string) {
    token.set(value);
    try {
      await api("/tickets?limit=1");
      onDone();
    } catch (e) {
      if (e instanceof Unauthorized) token.clear();
      setError((e as Error).message);
    }
  }
  return (
    <form
      className="signin"
      onSubmit={(e) => {
        e.preventDefault();
        submit(String(new FormData(e.currentTarget).get("token")));
      }}
    >
      <h1>ResolveDesk</h1>
      <label>
        Operator token
        <input name="token" type="password" required autoFocus />
      </label>
      {error && <p className="error">{error}</p>}
      <button className="primary">Sign in</button>
    </form>
  );
}

function App() {
  const [signedIn, setSignedIn] = useState(token.get() !== "");
  const [tab, setTab] = useState<Tab>(fromHash);
  useEffect(() => {
    const sync = () => setTab(fromHash());
    addEventListener("hashchange", sync);
    return () => removeEventListener("hashchange", sync);
  }, []);
  if (!signedIn) return <SignIn onDone={() => setSignedIn(true)} />;
  const Page = TABS[tab][1];
  return (
    <>
      <nav>
        <h1>ResolveDesk</h1>
        {(Object.keys(TABS) as Tab[]).map((t) => (
          <a key={t} href={`#${t}`} aria-current={t === tab ? "page" : undefined}>
            {TABS[t][0]}
          </a>
        ))}
        <button
          onClick={() => {
            token.clear();
            setSignedIn(false);
          }}
        >
          Sign out
        </button>
      </nav>
      <main>
        <Page />
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
