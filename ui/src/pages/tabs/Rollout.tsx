import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../../api";
import { ApprovalCard, Stepper, Timeline } from "../../components/RolloutParts";
import { useAction, useResource } from "../../lib/hooks";
import { pct, share, when } from "../../lib/words";
import type { TabProps } from "../Agent";

export function RolloutTab({ agent, colors, reload }: TabProps) {
  const rules = useResource(() => api.checks(agent.id), [agent.id]);
  const history = useResource(() => api.rollouts(agent.id), [agent.id, agent.rollout?.status, agent.rollout?.percent]);
  const { busy, run } = useAction();
  const active = agent.rollout?.status === "active" ? agent.rollout : null;
  const r = rules.data?.rollout;
  const candidates = agent.versions.filter((v) => v.share === 0 && v.version !== agent.trusted);
  const [choice, setChoice] = useState("");
  const pick = choice || candidates[0]?.version || "";
  const past = (history.data ?? []).filter((x) => x.id !== active?.id);

  return (
    <div className="grid-2">
      <div className="stack">
        {active ? (
          <section className="card">
            <div className="card-head">
              <div>
                <h2>{active.version} is being tried</h2>
                <p className="sub">It grows one step at a time. You approve each step; it steps back on its own if quality drops.</p>
              </div>
              <button className="btn danger" disabled={busy}
                onClick={() => window.confirm(`Stop the rollout? Everyone hearing ${active.version} goes back to ${active.trusted}.`) &&
                  run(() => api.stopRollout(agent.id), `Stopped. Callers went back to ${active.trusted}.`).then(reload)}>
                Stop rollout
              </button>
            </div>
            <Stepper rollout={active} />
            <Timeline rollout={active} />
          </section>
        ) : (
          <section className="card">
            <h2>Try a new version safely</h2>
            <p className="sub">
              The new version starts with a few callers and grows step by step{r ? ` (${r.steps.map((s) => share(s)).join(" → ")})` : ""}.
              {" "}{agent.trusted} keeps everyone else until the new version reaches all callers.
            </p>
            {candidates.length === 0 ? (
              <div className="notice" style={{ marginTop: 14 }}>
                There's no new version to try. <Link to={`/agents/${agent.id}/versions`}>Create a prompt version</Link> first;
                new versions reach no callers until you roll them out.
              </div>
            ) : (
              <div className="inline-sentence" style={{ marginTop: 16 }}>
                Try
                <label className="sr-only" htmlFor="rollout-version">Version</label>
                <select id="rollout-version" className="select" value={pick} onChange={(e) => setChoice(e.target.value)}>
                  {candidates.map((v) => <option key={v.version}>{v.version}</option>)}
                </select>
                on {r ? share(r.steps[0]) : "a few"} of callers
                <button className="btn primary" disabled={busy || !pick}
                  onClick={() => run(() => api.startRollout(agent.id, pick), `${pick} now reaches ${r ? share(r.steps[0]) : "its first share"} of callers.`).then(reload)}>
                  Start rollout
                </button>
              </div>
            )}
          </section>
        )}
        <section className="card">
          <h2>Past rollouts</h2>
          {past.length === 0 ? <p className="muted small" style={{ marginBottom: 0 }}>None yet.</p> : (
            <table style={{ marginTop: 12 }}>
              <thead><tr><th>Version</th><th>Outcome</th><th className="r">Reached</th><th className="r">Started</th></tr></thead>
              <tbody>
                {past.map((x) => (
                  <tr key={x.id}>
                    <td><span className="vchip"><i className="sw" style={{ background: colors[x.version] ?? "var(--line-strong)" }} />{x.version}</span></td>
                    <td>{x.status === "completed"
                      ? <span className="tag ok">Now trusted</span>
                      : <span className="tag bad">{x.events.at(-1)?.event === "stopped" ? "Stopped by you" : "Stepped back automatically"}</span>}</td>
                    <td className="r mono">{share(Math.max(0, ...x.events.map((e) => Number((e.detail as { percent?: number }).percent ?? 0))))}</td>
                    <td className="r muted small">{when(x.started_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      </div>
      <div className="stack">
        {agent.approval && <ApprovalCard agent={agent} approval={agent.approval} rollbackBar={r?.rollback_pass_rate} onDone={reload} />}
        <section className="card">
          <h2>Rules for this agent</h2>
          <p className="sub">Change these on <Link to={`/agents/${agent.id}/checks`}>Quality checks</Link>.</p>
          {r && (
            <div className="rules" style={{ borderTop: 0, paddingTop: 4 }}>
              <div className="rule"><span className="n">↓</span><span><b>Step back</b> when the new version passes fewer than <b>{pct(r.rollback_pass_rate)}</b> of its last <b>{r.rollback_min_calls}</b> calls. Its callers return to the trusted version immediately.</span></div>
              <div className="rule"><span className="n">↑</span><span><b>Ask you to go further</b> when it passes at least <b>{pct(r.promote_pass_rate)}</b> of <b>{r.promote_min_calls}</b> calls at the current step.</span></div>
              <div className="rule"><span className="n">‖</span><span>Nothing grows without your approval.</span></div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
