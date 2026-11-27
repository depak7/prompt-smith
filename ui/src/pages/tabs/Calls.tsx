import { useSearchParams } from "react-router-dom";
import { api } from "../../api";
import { useResource } from "../../lib/hooks";
import { duration, when } from "../../lib/words";
import type { TabProps } from "../Agent";
import { plainFailure, shortId } from "./Overview";

export function CallsTab({ agent, colors }: TabProps) {
  const [params, setParams] = useSearchParams();
  const failedOnly = params.get("all") !== "1";
  const selected = params.get("call");
  const calls = useResource(() => api.calls(agent.id, failedOnly), [agent.id, failedOnly], 15_000);
  const select = (id: string | null) => {
    const next = new URLSearchParams(params);
    if (id) next.set("call", id); else next.delete("call");
    setParams(next, { replace: true });
  };

  return (
    <div className="grid-2">
      <section className="card">
        <div className="card-head">
          <div>
            <h2>{failedOnly ? "Calls that failed a check" : "Recent checked calls"}</h2>
            <p className="sub">Calls appear here a few seconds after they end. Select one to read it.</p>
          </div>
          <div className="btn-row" role="group" aria-label="Which calls">
            <button className={`btn${failedOnly ? " primary" : ""}`} onClick={() => setParams({})}>Failed</button>
            <button className={`btn${!failedOnly ? " primary" : ""}`} onClick={() => setParams({ all: "1" })}>All</button>
          </div>
        </div>
        {calls.data && calls.data.length === 0 && (
          <p className="muted" style={{ marginBottom: 0 }}>{failedOnly ? "No failed calls." : "No checked calls yet."}</p>
        )}
        {calls.data && calls.data.length > 0 && (
          <div className="table-wrap" style={{ marginTop: 12 }}>
            <table>
              <thead><tr><th>Call</th><th>Version</th><th>Result</th><th className="r">Ended</th></tr></thead>
              <tbody>
                {calls.data.map((c) => (
                  <tr key={c.call_id} className={`clickable${selected === c.call_id ? " selected" : ""}`} onClick={() => select(c.call_id)}
                    tabIndex={0} onKeyDown={(e) => e.key === "Enter" && select(c.call_id)}>
                    <td className="mono">{shortId(c.call_id)}{c.label && <div><span className="tag">{c.label}</span></div>}</td>
                    <td><span className="vchip"><i className="sw" style={{ background: colors[c.variant] ?? "var(--line-strong)" }} />{c.variant}</span></td>
                    <td>{c.passed ? <span className="tag ok">Passed</span> : <span className="tag bad">Failed</span>}
                      {!c.passed && <div className="small" style={{ marginTop: 4 }}>{plainFailure(c.failures?.[0])}</div>}</td>
                    <td className="r muted small">{when(c.ended_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
      <div className="stack">{selected ? <CallDetail callId={selected} colors={colors} /> :
        <section className="card"><p className="muted" style={{ margin: 0 }}>Select a call to see what was said and why it passed or failed.</p></section>}
      </div>
    </div>
  );
}

function CallDetail({ callId, colors }: { callId: string; colors: Record<string, string> }) {
  const { data: c, error } = useResource(() => api.call(callId), [callId]);
  const catalog = useResource(() => api.catalog(), []);
  if (error) return <div className="notice bad">{error.message}</div>;
  if (!c) return <div className="skeleton" style={{ height: 300 }} />;
  const reviewer = c.metrics.filter((m) => m.name.startsWith("judge."));
  const checks = c.metrics.filter((m) => !m.name.startsWith("judge.") && m.passed !== null);
  return (
    <section className="card" aria-label={`Call ${c.call_id}`}>
      <div className="card-head">
        <div>
          <h2 className="mono" style={{ fontSize: 13 }}>{c.call_id}</h2>
          <p className="sub">
            <span className="vchip"><i className="sw" style={{ background: colors[c.variant] ?? "var(--line-strong)" }} />{c.variant}</span>
            {c.user_id && <> · caller <span className="mono">{c.user_id}</span></>}
            {c.label && <> · label <code>{c.label}</code></>}
            {" · "}{c.end_reason === "idle" ? "ended after going quiet" : c.end_reason === "explicit" ? "ended by the bot" : "still open"}
          </p>
        </div>
        {c.evaluated_at ? (c.passed ? <span className="tag ok">Passed</span> : <span className="tag bad">Failed</span>) : <span className="tag">Not checked yet</span>}
      </div>
      {c.failures && c.failures.length > 0 && (
        <div className="notice bad" style={{ marginTop: 12 }}>{c.failures.map((f) => <div key={f}>{plainFailure(f)}</div>)}</div>
      )}
      <h3 style={{ marginTop: 18 }}>What was said</h3>
      <div className="transcript" style={{ marginTop: 8 }}>
        {c.turns.map((t, i) => (
          <div key={i}>
            {t.user_text && <div><span className="who">Caller</span>{t.user_text}</div>}
            <div style={{ marginTop: 6 }}><span className="who">Agent · first word after {duration(t.ttft_ms)}</span>
              {t.status >= 400 ? <span className="bad-text">The language model returned an error ({t.status}); the caller heard nothing.</span>
                : t.response_text || <span className="muted">[called a tool]</span>}
              {t.error && t.status < 400 && <span className="warn-text"> [cut off]</span>}
            </div>
          </div>
        ))}
      </div>
      {reviewer.length > 0 && (
        <>
          <h3 style={{ marginTop: 18 }}>AI reviewer</h3>
          {reviewer.map((m) => (
            <div className="check" key={m.name}>
              <span className="what">{m.detail || m.name}</span>
              <span className={m.passed ? "ok-text" : "bad-text"}>{m.passed ? "Yes" : "No"}</span>
            </div>
          ))}
        </>
      )}
      {c.judge_error && <p className="warn-text small">The AI reviewer couldn't review this call: {c.judge_error}</p>}
      {checks.length > 0 && (
        <>
          <h3 style={{ marginTop: 18 }}>Automatic checks</h3>
          {checks.map((m) => (
            <div className="check" key={m.name}>
              <span className="what">{catalog.data?.[m.name]?.label ?? m.name}</span>
              <span className={m.passed ? "ok-text" : "bad-text"}>{m.passed ? "ok" : "failed"} · {m.name.endsWith("_ms") ? duration(m.value) : m.value}</span>
            </div>
          ))}
        </>
      )}
    </section>
  );
}
