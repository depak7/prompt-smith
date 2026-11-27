import { Link, useNavigate } from "react-router-dom";
import { api, type Check } from "../../api";
import { HearGrid, RoutingRules } from "../../components/Routing";
import { ApprovalCard } from "../../components/RolloutParts";
import { useResource } from "../../lib/hooks";
import { checkName, pct, rateTone, when } from "../../lib/words";
import type { TabProps } from "../Agent";

export function OverviewTab({ agent, colors, reload }: TabProps) {
  const rules = useResource(() => api.checks(agent.id), [agent.id]);
  const navigate = useNavigate();
  const openCall = (id: string) => navigate(`/agents/${agent.id}/calls?call=${encodeURIComponent(id)}`);
  return (
    <div className="grid-2">
      <div className="stack">
        <section className="card">
          <h3>Who hears what</h3>
          <p className="sub">Each square is 1 in 100 callers, coloured by the prompt version they hear.</p>
          <HearGrid agent={agent} colors={colors} />
          <RoutingRules agent={agent} />
        </section>
        <QualityToday agentId={agent.id} checks={agent.checks} />
      </div>
      <div className="stack">
        {agent.approval && (
          <ApprovalCard agent={agent} approval={agent.approval} rollbackBar={rules.data?.rollout.rollback_pass_rate} onDone={reload} />
        )}
        {agent.calls === 0 ? (
          <section className="card">
            <h3>Connect this agent's bot</h3>
            <p className="sub">Nothing has called {agent.endpoint} yet. Point the bot's language model address here; its calls show up within seconds.</p>
            <div className="btn-row" style={{ marginTop: 14 }}>
              <Link to={`/agents/${agent.id}/connect`} className="btn primary">See how to connect</Link>
            </div>
          </section>
        ) : (
        <section className="card">
          <h3>Recent problems</h3>
          <p className="sub">The latest calls that failed a check.</p>
          {agent.problems.length === 0
            ? <p className="muted small" style={{ marginBottom: 0 }}>Nothing failed recently.</p>
            : (
              <table style={{ marginTop: 12 }}>
                <thead><tr><th>Call</th><th>Version</th><th>Why</th></tr></thead>
                <tbody>
                  {agent.problems.map((c) => (
                    <tr key={c.call_id} className="clickable" onClick={() => openCall(c.call_id)}>
                      <td className="mono"><Link to={`/agents/${agent.id}/calls?call=${encodeURIComponent(c.call_id)}`}>{shortId(c.call_id)}</Link>
                        <div className="muted small">{when(c.ended_at)}</div></td>
                      <td><span className="vchip"><i className="sw" style={{ background: colors[c.variant] ?? "var(--line-strong)" }} />{c.variant}</span></td>
                      <td>{plainFailure(c.failures?.[0])}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
        </section>
        )}
      </div>
    </div>
  );
}

function QualityToday({ agentId, checks }: { agentId: string; checks: Check[] }) {
  return (
    <section className="card">
      <div className="card-head">
        <div>
          <h3>Quality in the last 24 hours</h3>
          <p className="sub">Every finished call is checked. A call passes only if it meets all of these.</p>
        </div>
        <Link to={`/agents/${agentId}/checks`} className="btn quiet">Edit</Link>
      </div>
      {checks.length === 0 ? (
        <div className="notice" style={{ marginTop: 14 }}>
          No quality checks yet, so every call counts as passed. <Link to={`/agents/${agentId}/checks`}>Add checks</Link> like
          "first word within 1.5 seconds" or ask an AI reviewer "did the agent solve the caller's problem?".
        </div>
      ) : checks.map((c) => {
        const tone = rateTone(c.pass_rate);
        return (
          <div className="check" key={c.metric ?? c.key}>
            <span className="what" title={c.help}>{c.kind === "automatic" ? checkName(c) : c.label}</span>
            <span className="rate">{pct(c.pass_rate)}</span>
            <span className="kind">{c.kind === "automatic" ? "Automatic" : "AI reviewer reads the transcript"} · {c.calls} calls</span>
            <span />
            <div className="bar"><i className={tone === "ok" ? "" : tone} style={{ width: `${(c.pass_rate ?? 0) * 100}%` }} /></div>
          </div>
        );
      })}
    </section>
  );
}

export const shortId = (id: string) => (id.length > 14 ? `${id.slice(0, 6)}…${id.slice(-5)}` : id);

/** Failure strings come from the evaluator ("ttft_p95_ms > 1500 (was 2300)" or "judge.resolved: reason"). */
export function plainFailure(f?: string | null): string {
  if (!f) return "";
  const judge = f.match(/^judge\.[a-z0-9_]+: (.*)$/);
  if (judge) return judge[1];
  const rule = f.match(/^([a-z0-9_]+) ([<>]=?) ([\d.]+) \(was ([\d.]+)\)$/);
  if (!rule) return f;
  const [, metric, , limit, was] = rule;
  const labels: Record<string, string> = {
    ttft_p95_ms: "First word was slow", ttft_p50_ms: "First word was slow", ttft_max_ms: "Slowest first word too slow",
    turn_p95_ms: "Replies took too long", error_turns: "A reply failed", interrupted_turns: "A reply was cut off",
    unspeakable_turns: "Said a link, list or emoji", max_reply_words: "A reply was too long", avg_reply_words: "Replies were too long",
  };
  const ms = metric.endsWith("_ms");
  const fmt = (v: string) => (ms ? (Number(v) >= 1000 ? `${Number(v) / 1000} s` : `${v} ms`) : v);
  return `${labels[metric] ?? metric}: ${fmt(was)} (limit ${fmt(limit)})`;
}
