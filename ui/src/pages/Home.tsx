import { Link, Navigate } from "react-router-dom";
import { useAgents } from "../components/Shell";

/** Opens the agent that most needs attention; explains agents when there are none. */
export function Home() {
  const { data, error } = useAgents();
  if (error) return <div className="notice bad">{error.message}</div>;
  if (!data) return <div className="skeleton" style={{ height: 120 }} />;
  if (data.length) {
    const rank = { bad: 0, warn: 1, ok: 2, idle: 3 } as const;
    const first = [...data].sort((a, b) => b.approvals_waiting - a.approvals_waiting || rank[a.health] - rank[b.health])[0];
    return <Navigate to={`/agents/${first.id}`} replace />;
  }
  return (
    <section className="card empty" style={{ maxWidth: 720 }}>
      <h2>Add your first agent</h2>
      <p style={{ marginTop: 0 }}>
        An <b>agent</b> is one of your voice bots, for example <i>Billing</i> or <i>Appointments</i>. Each agent has its own
        prompt versions, and PromptSmith decides which version each caller hears, checks every call, and lets you try
        new versions on a few callers before everyone.
      </p>
      <ol style={{ paddingLeft: 18, color: "var(--ink-2)" }}>
        <li>Add an agent with the prompt it uses today.</li>
        <li>Point that bot at its PromptSmith address. That's a one-line change in the bot.</li>
        <li>Watch its calls here, and try new prompts safely.</li>
      </ol>
      <div className="btn-row" style={{ marginTop: 18 }}>
        <Link to="/new" className="btn primary">Add an agent</Link>
        <Link to="/connect" className="btn">How connecting a bot works</Link>
      </div>
    </section>
  );
}
