import { useEffect, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, type Version } from "../../api";
import { useAction } from "../../lib/hooks";
import { share } from "../../lib/words";
import type { TabProps } from "../Agent";

export function VersionsTab({ agent, colors, reload }: TabProps) {
  const [editing, setEditing] = useState<Partial<Version> | null>(null);
  const rollout = agent.rollout?.status === "active" ? agent.rollout : null;
  const nextName = `v${agent.versions.length + 1}`;

  return (
    <div className="grid-2">
      <div className="stack">
        <div className="card-head">
          <div>
            <h2 style={{ margin: 0, font: "600 15px var(--sans)" }}>Prompt versions</h2>
            <p className="sub muted" style={{ margin: "2px 0 0", fontSize: 13.5 }}>
              Each version is a full prompt, plus optional model settings. Editing a version changes it for everyone who hears it.
            </p>
          </div>
          <button className="btn primary" onClick={() => setEditing({ version: nextName })}>New version</button>
        </div>
        {agent.versions.map((v) => (
          <section className="card version-card" key={v.version}>
            <div className="card-head">
              <div className="btn-row">
                <span className="vchip" style={{ fontSize: 14 }}><i className="sw" style={{ background: colors[v.version] }} /><b>{v.version}</b></span>
                {v.version === agent.trusted && <span className="tag accent">trusted</span>}
                {rollout?.version === v.version && <span className="tag warn">being tried</span>}
              </div>
              <div className="btn-row">
                <span className="mono">{share(v.share)} of callers</span>
                <button className="btn" onClick={() => setEditing(v)}>Edit</button>
              </div>
            </div>
            <pre className="prompt-text">{v.system_prompt || "No prompt set: callers hear the prompt that's in the bot's own code."}</pre>
            <div className="meta-row">
              <span>Model: <span className="mono">{v.model ?? "the bot's choice"}</span></span>
              <span>Temperature: <span className="mono">{v.temperature ?? "the bot's choice"}</span></span>
              <span>Max reply length: <span className="mono">{v.max_tokens ? `${v.max_tokens} tokens` : "the bot's choice"}</span></span>
            </div>
          </section>
        ))}
      </div>
      <div className="stack">
        <SplitEditor {...{ agent, colors, reload }} locked={!!rollout} />
        <LabelRules {...{ agent, colors, reload }} />
      </div>
      {editing && <VersionEditor agentId={agent.id} initial={editing} existing={agent.versions.map((v) => v.version)}
        onClose={() => setEditing(null)} onSaved={async () => { setEditing(null); await reload(); }} />}
    </div>
  );
}

function SplitEditor({ agent, colors, reload, locked }: TabProps & { locked: boolean }) {
  const initial = Object.fromEntries(agent.versions.map((v) => [v.version, v.share]));
  const [shares, setShares] = useState<Record<string, number>>(initial);
  const { busy, run } = useAction();
  useEffect(() => setShares(initial), [JSON.stringify(initial)]); // eslint-disable-line react-hooks/exhaustive-deps
  const total = Object.values(shares).reduce((s, v) => s + (Number(v) || 0), 0);
  const changed = JSON.stringify(shares) !== JSON.stringify(initial);

  return (
    <section className="card">
      <h2>Share of callers</h2>
      <p className="sub">Callers are split by caller ID, so each caller keeps hearing the same version.</p>
      {locked ? (
        <div className="notice warn" style={{ marginTop: 14 }}>
          A rollout is managing this split right now. <Link to={`/agents/${agent.id}/rollout`}>See the rollout</Link>, or stop it to change shares by hand.
        </div>
      ) : (
        <form onSubmit={(e: FormEvent) => { e.preventDefault(); void run(() => api.setSplit(agent.id, shares), "Split saved. Callers move over within a few seconds.").then(reload); }}>
          <div style={{ marginTop: 12 }}>
            {agent.versions.map((v) => (
              <div className="share-row" key={v.version}>
                <span className="vchip"><i className="sw" style={{ background: colors[v.version] }} />{v.version}</span>
                <div className="share-track"><i style={{ width: `${Math.min(100, shares[v.version] || 0)}%`, background: colors[v.version] }} /></div>
                <label className="sr-only" htmlFor={`share-${v.version}`}>{v.version} share</label>
                <input id={`share-${v.version}`} className="input mono" type="number" min={0} max={100} step={1}
                  value={shares[v.version] ?? 0} onChange={(e) => setShares({ ...shares, [v.version]: Number(e.target.value) })} />
              </div>
            ))}
          </div>
          <div className="btn-row" style={{ marginTop: 12, justifyContent: "space-between" }}>
            <span className={`small ${Math.abs(total - 100) < 0.01 ? "muted" : "bad-text"}`}>
              {Math.abs(total - 100) < 0.01 ? "Adds up to 100%." : `Adds up to ${share(total)}; it must be 100%.`}
            </span>
            <button className="btn primary" disabled={busy || !changed || Math.abs(total - 100) >= 0.01}>Save split</button>
          </div>
          <p className="fineprint">To try a new version safely, use a <Link to={`/agents/${agent.id}/rollout`}>rollout</Link> instead: it grows step by step and steps back on its own.</p>
        </form>
      )}
    </section>
  );
}

function LabelRules({ agent, colors, reload }: TabProps) {
  const [label, setLabel] = useState("");
  const [version, setVersion] = useState(agent.versions[0]?.version ?? "");
  const { busy, run } = useAction();
  const rules = Object.entries(agent.labels);

  return (
    <section className="card">
      <h2>Labelled callers</h2>
      <p className="sub">
        If your bot knows something about a caller, it can send a label (header <code>X-Label: vip</code>). Labelled callers
        always hear the version you choose here, whatever the split.
      </p>
      <div style={{ marginTop: 12 }}>
        {rules.length === 0 && <p className="muted small">No label rules yet.</p>}
        {rules.map(([l, v]) => (
          <div className="btn-row" key={l} style={{ justifyContent: "space-between", padding: "6px 0", borderBottom: "1px solid var(--line)" }}>
            <span>Callers labelled <code>{l}</code> hear <span className="vchip"><i className="sw" style={{ background: colors[v] }} />{v}</span></span>
            <button className="btn quiet" disabled={busy} onClick={() => run(() => api.removeLabel(agent.id, l), `Removed the rule for ${l}.`).then(reload)}>Remove</button>
          </div>
        ))}
      </div>
      <form className="inline-sentence" style={{ marginTop: 14 }}
        onSubmit={(e) => { e.preventDefault(); void run(() => api.setLabel(agent.id, label.trim(), version), `Callers labelled ${label.trim()} now hear ${version}.`).then(() => { setLabel(""); return reload(); }); }}>
        Callers labelled
        <label className="sr-only" htmlFor="label-name">Label</label>
        <input id="label-name" className="input mono" style={{ width: 120 }} placeholder="vip" value={label} onChange={(e) => setLabel(e.target.value)} />
        hear
        <label className="sr-only" htmlFor="label-version">Version</label>
        <select id="label-version" className="select" value={version} onChange={(e) => setVersion(e.target.value)}>
          {agent.versions.map((v) => <option key={v.version}>{v.version}</option>)}
        </select>
        <button className="btn" disabled={busy || !label.trim()}>Add rule</button>
      </form>
    </section>
  );
}

function VersionEditor({ agentId, initial, existing, onClose, onSaved }: {
  agentId: string; initial: Partial<Version>; existing: string[]; onClose: () => void; onSaved: () => Promise<void>;
}) {
  const isNew = !existing.includes(initial.version ?? "");
  const [name, setName] = useState(initial.version ?? "");
  const [prompt, setPrompt] = useState(initial.system_prompt ?? "");
  const [model, setModel] = useState(initial.model ?? "");
  const [temperature, setTemperature] = useState(initial.temperature?.toString() ?? "");
  const [maxTokens, setMaxTokens] = useState(initial.max_tokens?.toString() ?? "");
  const { busy, run } = useAction();
  const clash = isNew && existing.includes(name.trim());

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const ok = await run(() => api.saveVersion(agentId, name.trim(), {
      system_prompt: prompt.trim() || undefined, model: model.trim() || undefined,
      temperature: temperature === "" ? undefined : Number(temperature), max_tokens: maxTokens === "" ? undefined : Number(maxTokens),
    }), isNew ? `${name.trim()} saved. It reaches no callers until you give it a share or start a rollout.` : `${name.trim()} updated.`);
    if (ok) await onSaved();
  }

  return (
    <div className="scrim" onClick={onClose}>
      <form className="panel form" role="dialog" aria-modal="true" aria-labelledby="editor-title" onClick={(e) => e.stopPropagation()} onSubmit={submit}>
        <div className="panel-head">
          <h2 id="editor-title">{isNew ? "New prompt version" : `Edit ${initial.version}`}</h2>
          <button type="button" className="btn quiet" onClick={onClose} aria-label="Close">Close</button>
        </div>
        {isNew ? (
          <label className="field">Version name
            <input className="input mono" value={name} onChange={(e) => setName(e.target.value)} required aria-invalid={clash} />
            <span className="hint">{clash ? "That name is taken; editing it would change the existing version." : "Short and descriptive, like v4-warmer-greeting."}</span>
          </label>
        ) : (
          <div className="notice warn">Saving changes {initial.version} for every caller who hears it, starting with their next call.</div>
        )}
        <label className="field">Prompt
          <textarea className="textarea mono" style={{ minHeight: 260 }} value={prompt} onChange={(e) => setPrompt(e.target.value)}
            placeholder="You are a friendly receptionist… Keep replies to one or two short spoken sentences." />
          <span className="hint">You can use <code>{"{{agent_id}}"}</code>, <code>{"{{user_id}}"}</code> and <code>{"{{label}}"}</code>; they're filled in for each call.</span>
        </label>
        <div className="form-row">
          <label className="field">Model <input className="input mono" value={model} onChange={(e) => setModel(e.target.value)} placeholder="bot's choice" /></label>
          <label className="field">Temperature <input className="input mono" type="number" min={0} max={2} step={0.1} value={temperature} onChange={(e) => setTemperature(e.target.value)} placeholder="bot's choice" /></label>
          <label className="field">Max reply tokens <input className="input mono" type="number" min={1} value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} placeholder="bot's choice" /></label>
        </div>
        <div className="btn-row">
          <button className="btn primary" disabled={busy || !name.trim() || clash}>{busy ? "Saving…" : isNew ? "Save version" : "Save changes"}</button>
          <button className="btn quiet" type="button" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </div>
  );
}
