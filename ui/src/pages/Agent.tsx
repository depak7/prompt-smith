import { NavLink, Route, Routes, useParams } from "react-router-dom";
import { api, ApiError, type AgentOverview } from "../api";
import { useResource, versionColors } from "../lib/hooks";
import { agentName, statusParts } from "../lib/words";
import { CallsTab } from "./tabs/Calls";
import { ChecksTab } from "./tabs/Checks";
import { ConnectTab } from "./tabs/Connect";
import { OverviewTab } from "./tabs/Overview";
import { RolloutTab } from "./tabs/Rollout";
import { VersionsTab } from "./tabs/Versions";

export interface TabProps {
  agent: AgentOverview;
  colors: Record<string, string>;
  reload: () => Promise<void>;
}

export function AgentPage() {
  const { agentId = "" } = useParams();
  const { data: agent, error, reload } = useResource(() => api.agent(agentId), [agentId], 15_000);

  if (error && !agent) {
    return error instanceof ApiError && error.status === 404
      ? <div className="notice">There's no agent called <b>{agentId}</b>. It may have been renamed or never added.</div>
      : <div className="notice bad">{error.message}</div>;
  }
  if (!agent) return <AgentSkeleton />;

  const colors = versionColors(agent.versions.map((v) => v.version));
  const status = statusParts(agent);
  const props: TabProps = { agent, colors, reload };
  const tab = (to: string, label: string, extra?: React.ReactNode) => (
    <NavLink to={to} end className={({ isActive }) => (isActive ? "active" : "")}>{label}{extra}</NavLink>
  );

  return (
    <>
      <div className="crumbs">Agents / {agentName(agent.id)}</div>
      <div className="page-head">
        <div>
          <h1 className="page-title">{agentName(agent.id)}</h1>
          {agent.description && <p className="page-desc">{agent.description}</p>}
          <p className="status-line" aria-live="polite"><b className={status.tone}>{status.lead}</b> {status.text}</p>
        </div>
        <span className="chip" title="The address this agent's bot uses">{agent.endpoint}</span>
      </div>
      <nav className="tabs" aria-label="Agent sections">
        {tab(`/agents/${agent.id}`, "Overview")}
        {tab(`/agents/${agent.id}/versions`, "Prompt versions")}
        {tab(`/agents/${agent.id}/rollout`, "Rollout", agent.approval ? <span className="pill">1</span> : null)}
        {tab(`/agents/${agent.id}/checks`, "Quality checks")}
        {tab(`/agents/${agent.id}/calls`, "Calls")}
        {tab(`/agents/${agent.id}/connect`, "Connect")}
      </nav>
      <Routes>
        <Route index element={<OverviewTab {...props} />} />
        <Route path="versions" element={<VersionsTab {...props} />} />
        <Route path="rollout" element={<RolloutTab {...props} />} />
        <Route path="checks" element={<ChecksTab {...props} />} />
        <Route path="calls" element={<CallsTab {...props} />} />
        <Route path="connect" element={<ConnectTab agentId={agent.id} />} />
      </Routes>
    </>
  );
}

function AgentSkeleton() {
  return (
    <div aria-busy="true">
      <div className="skeleton" style={{ height: 40, width: 260, marginTop: 24 }} />
      <div className="skeleton" style={{ height: 28, width: "70%", marginTop: 16 }} />
      <div className="skeleton" style={{ height: 300, marginTop: 40 }} />
    </div>
  );
}
