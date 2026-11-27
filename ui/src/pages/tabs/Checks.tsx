import { useEffect, useState, type FormEvent } from "react";
import { api, type ChecksConfig } from "../../api";
import { useAction, useResource } from "../../lib/hooks";
import { OPS } from "../../lib/words";
import type { TabProps } from "../Agent";

const SUGGESTED = [
  { metric: "ttft_p95_ms", op: ">", value: 1500 },
  { metric: "unspeakable_turns", op: ">", value: 0 },
  { metric: "error_turns", op: ">", value: 0 },
];

export function ChecksTab({ agent, reload }: TabProps) {
  const catalog = useResource(() => api.catalog(), []);
  const saved = useResource(() => api.checks(agent.id), [agent.id]);
  const [form, setForm] = useState<ChecksConfig | null>(null);
  const { busy, run } = useAction();
  useEffect(() => { if (saved.data) setForm(structuredClone(saved.data)); }, [saved.data]);

  if (saved.error) return <div className="notice bad">{saved.error.message}</div>;
  if (!form || !catalog.data) return <div className="skeleton" style={{ height: 320 }} />;
  const cat = catalog.data;
  const set = (patch: Partial<ChecksConfig>) => setForm({ ...form, ...patch });
  const setRule = (patch: Partial<ChecksConfig["rollout"]>) => set({ rollout: { ...form.rollout, ...patch } });
  const dirty = JSON.stringify(form) !== JSON.stringify(saved.data);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (await run(() => api.saveChecks(agent.id, form!), "Quality checks saved. They apply to calls that end from now on.")) {
      await saved.reload();
      await reload();
    }
  }

  return (
    <form className="stack checks-page" onSubmit={submit}>
      <div className="stack">
        <section className="card">
          <h2>Automatic checks</h2>
          <p className="sub">Measured on every call, instantly, at no cost. A call fails if any of these happens.</p>
          <div style={{ display: "grid", gap: 10, marginTop: 14 }}>
            {form.thresholds.length === 0 && (
              <div className="notice">
                No automatic checks yet.{" "}
                <button type="button" className="btn" style={{ marginLeft: 6 }} onClick={() => set({ thresholds: SUGGESTED })}>Add the recommended three</button>
              </div>
            )}
            {form.thresholds.map((t, i) => {
              const entry = cat[t.metric];
              const update = (patch: Partial<typeof t>) => set({ thresholds: form.thresholds.map((x, j) => (j === i ? { ...x, ...patch } : x)) });
              return (
                <div key={i} className="inline-sentence threshold-row">
                  <span>Fail the call when</span>
                  <select className="select" aria-label="What to measure" value={t.metric} onChange={(e) => update({ metric: e.target.value })}>
                    {Object.entries(cat).map(([k, c]) => <option key={k} value={k}>{c.label.toLowerCase()}</option>)}
                  </select>
                  is
                  <select className="select" aria-label="Comparison" value={t.op} onChange={(e) => update({ op: e.target.value })}>
                    {OPS.map((o) => <option key={o.op} value={o.op}>{o.word}</option>)}
                  </select>
                  <input className="input mono narrow" type="number" step="any" aria-label="Limit" value={t.value}
                    onChange={(e) => update({ value: Number(e.target.value) })} />
                  <span className="muted">{entry?.unit === "ms" ? "ms" : entry?.unit}</span>
                  <button type="button" className="btn quiet push-right" onClick={() => set({ thresholds: form.thresholds.filter((_, j) => j !== i) })}>Remove</button>
                  {entry?.help && <span className="hint" style={{ flexBasis: "100%" }}>{entry.help}</span>}
                </div>
              );
            })}
          </div>
          <button type="button" className="btn" style={{ marginTop: 12 }}
            onClick={() => set({ thresholds: [...form.thresholds, { metric: "ttft_p95_ms", op: ">", value: 1500 }] })}>
            Add a check
          </button>
        </section>

        <section className="card">
          <h2>AI reviewer</h2>
          <p className="sub">After each call, an AI reads the transcript and answers these Yes/No questions. A "No" fails the call.</p>
          <div style={{ display: "grid", gap: 10, marginTop: 14 }}>
            {form.criteria.length === 0 && <p className="muted small" style={{ margin: 0 }}>No questions yet. Try "Did the agent solve what the caller asked for?"</p>}
            {form.criteria.map((c, i) => (
              <div key={i} className="inline-sentence">
                <input className="input" style={{ flex: 1, minWidth: 260 }} aria-label="Question" value={c.question}
                  placeholder="Did the agent confirm the appointment date and time?"
                  onChange={(e) => set({ criteria: form.criteria.map((x, j) => (j === i ? { ...x, question: e.target.value } : x)) })} />
                <button type="button" className="btn quiet" onClick={() => set({ criteria: form.criteria.filter((_, j) => j !== i) })}>Remove</button>
              </div>
            ))}
          </div>
          <button type="button" className="btn" style={{ marginTop: 12 }}
            onClick={() => set({ criteria: [...form.criteria, { key: `q${Date.now().toString(36)}`, question: "" }] })}>Add a question</button>
          <hr className="divider" />
          <div className="inline-sentence">
            Review
            <input className="input mono narrow" type="number" min={0} max={100} aria-label="Percent of calls reviewed"
              value={form.judge_sample_percent} onChange={(e) => set({ judge_sample_percent: Number(e.target.value) })} />
            % of calls
          </div>
          <p className="hint" style={{ marginBottom: 0 }}>Each review is one request to your AI model. 100% gives the fastest, surest rollout decisions; lower it to save cost at high volume.</p>
        </section>
      </div>

      <div className="stack">
        <section className="card">
          <h2>Rollout rules</h2>
          <p className="sub">How a new version is grown and when it steps back.</p>
          <div className="form" style={{ marginTop: 14 }}>
            <label className="field">Steps, as a share of callers
              <input className="input mono" value={form.rollout.steps.join(", ")}
                onChange={(e) => setRule({ steps: e.target.value.split(",").map((s) => Number(s.trim())).filter((n) => !Number.isNaN(n) && n > 0) })} />
              <span className="hint">Increasing percentages ending at 100, e.g. 5, 25, 50, 100.</span>
            </label>
            <div className="inline-sentence">
              Step back when it passes fewer than
              <input className="input mono narrow" type="number" min={0} max={100} aria-label="Step-back pass rate"
                value={Math.round(form.rollout.rollback_pass_rate * 100)} onChange={(e) => setRule({ rollback_pass_rate: Number(e.target.value) / 100 })} />
              % of its last
              <input className="input mono narrow" type="number" min={1} aria-label="Step-back sample size"
                value={form.rollout.rollback_min_calls} onChange={(e) => setRule({ rollback_min_calls: Number(e.target.value) })} />
              calls
            </div>
            <div className="inline-sentence">
              Ask me to go further when it passes at least
              <input className="input mono narrow" type="number" min={0} max={100} aria-label="Growth pass rate"
                value={Math.round(form.rollout.promote_pass_rate * 100)} onChange={(e) => setRule({ promote_pass_rate: Number(e.target.value) / 100 })} />
              % of
              <input className="input mono narrow" type="number" min={1} aria-label="Growth sample size"
                value={form.rollout.promote_min_calls} onChange={(e) => setRule({ promote_min_calls: Number(e.target.value) })} />
              calls
            </div>
          </div>
        </section>
        <div className="btn-row save-bar">
          <span className="muted small">{dirty ? "You have unsaved changes." : "Everything is saved."}</span>
          <button className="btn primary" disabled={busy || !dirty}>{busy ? "Saving…" : "Save quality checks"}</button>
          {dirty && <button type="button" className="btn quiet" onClick={() => setForm(structuredClone(saved.data!))}>Discard changes</button>}
        </div>
      </div>
    </form>
  );
}
