import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { api, type AgentSummary } from "../api";
import { useResource } from "../lib/hooks";
import { agentName, pct } from "../lib/words";

export function BrandMark() {
  return <span className="brand-mark" aria-hidden="true" />;
}

/** Shared agent list, refreshed every 20 s so health dots and approvals stay current. */
export function useAgents() {
  return useResource(() => api.agents(), [], 20_000);
}

export function Shell({ onSignOut }: { onSignOut: () => void }) {
  const agents = useAgents();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const current = pathname.match(/^\/agents\/([^/]+)/)?.[1] ?? "";
  const list = agents.data ?? [];

  return (
    <div className="shell">
      <aside className="side" aria-label="Agents">
        <NavLink to="/" className="brand"><BrandMark />PromptSmith</NavLink>
        <div className="side-label">Agents</div>
        {agents.loading && !agents.data && [0, 1, 2].map((i) => <div key={i} className="skeleton" style={{ height: 32, margin: "4px 8px" }} />)}
        {list.map((a) => <AgentLink key={a.id} agent={a} />)}
        {agents.data && list.length === 0 && <p className="muted small" style={{ padding: "4px 8px" }}>No agents yet.</p>}
        <NavLink to="/new" className="side-action">+ Add an agent</NavLink>
        <div className="side-foot">
          <NavLink to="/connect" className="side-action">How to connect a bot</NavLink>
          <button className="linkish" onClick={onSignOut}>Sign out</button>
        </div>
      </aside>

      <div>
        <div className="mobile-bar">
          <BrandMark />
          <label className="sr-only" htmlFor="agent-switch">Agent</label>
          <select id="agent-switch" className="select" value={current}
            onChange={(e) => navigate(e.target.value === "__new" ? "/new" : `/agents/${e.target.value}`)}>
            <option value="" disabled>Choose an agent</option>
            {list.map((a) => <option key={a.id} value={a.id}>{agentName(a.id)}{a.approvals_waiting ? " · needs approval" : ""}</option>)}
            <option value="__new">+ Add an agent</option>
          </select>
          <button className="btn quiet" onClick={onSignOut}>Sign out</button>
        </div>
        <main className="main">
          <Outlet context={{ reloadAgents: agents.reload }} />
        </main>
      </div>
    </div>
  );
}

function AgentLink({ agent }: { agent: AgentSummary }) {
  const title = agent.health === "idle" ? "No checked calls in the last 24 hours"
    : `${pct(agent.pass_rate)} of calls passed in the last 24 hours`;
  return (
    <NavLink to={`/agents/${agent.id}`} className={({ isActive }) => `agent-link${isActive ? " active" : ""}`} title={title}>
      <span className={`dot ${agent.health}`} aria-hidden="true" />
      <span className="name">{agentName(agent.id)}</span>
      {agent.approvals_waiting > 0
        ? <span className="badge" aria-label={`${agent.approvals_waiting} waiting for approval`}>{agent.approvals_waiting}</span>
        : <span className="meta">{agent.health === "idle" ? "–" : pct(agent.pass_rate)}</span>}
    </NavLink>
  );
}
