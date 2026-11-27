import { useState, type FormEvent } from "react";
import { useNavigate, useOutletContext } from "react-router-dom";
import { api } from "../api";
import { useAction } from "../lib/hooks";

const ID_RULE = /^[a-z0-9][a-z0-9_-]{0,62}$/;

export function NewAgent() {
  const navigate = useNavigate();
  const { reloadAgents } = useOutletContext<{ reloadAgents: () => void }>();
  const { busy, run } = useAction();
  const [id, setId] = useState("");
  const [description, setDescription] = useState("");
  const [prompt, setPrompt] = useState("");
  const [model, setModel] = useState("");
  const slug = id.trim().toLowerCase();
  const validId = ID_RULE.test(slug);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const ok = await run(() => api.createAgent({
      id: slug, description: description.trim(), system_prompt: prompt.trim() || undefined, model: model.trim() || undefined,
    }), `${slug} is ready. Point its bot at /agents/${slug}/v1.`);
    if (ok) {
      reloadAgents();
      navigate(`/agents/${slug}/connect`);
    }
  }

  return (
    <>
      <div className="crumbs">Agents / New</div>
      <h1 className="page-title" style={{ marginTop: 6 }}>Add an agent</h1>
      <p className="page-desc">One agent per voice bot. You can add more prompt versions later.</p>
      <form className="card form" style={{ marginTop: 24, maxWidth: 760 }} onSubmit={submit}>
        <label className="field">Agent ID
          <input className="input mono" value={id} onChange={(e) => setId(e.target.value)} placeholder="appointments" required
            aria-invalid={!!id && !validId} />
          <span className="hint">
            {id && !validId ? "Use lower-case letters, digits, '-' or '_', starting with a letter or digit."
              : <>Your bot will use <code>/agents/{slug || "appointments"}/v1</code> as its address.</>}
          </span>
        </label>
        <label className="field">What does it do? <span className="hint">Optional. Shown under the agent's name.</span>
          <input className="input" value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Books and moves dental appointments" />
        </label>
        <label className="field">Its prompt today
          <textarea className="textarea mono" value={prompt} onChange={(e) => setPrompt(e.target.value)}
            placeholder="You are a friendly receptionist for Bright Smile Dental. Keep replies to one or two short spoken sentences." />
          <span className="hint">This becomes version v1 and every caller hears it. Leave it empty to keep the prompt that's in the bot's code.</span>
        </label>
        <label className="field">Model <span className="hint">Optional. Leave empty to use the model the bot asks for.</span>
          <input className="input mono" value={model} onChange={(e) => setModel(e.target.value)} placeholder="gpt-4o-mini" />
        </label>
        <div className="btn-row">
          <button className="btn primary" type="submit" disabled={busy || !validId}>{busy ? "Adding…" : "Add agent"}</button>
          <button className="btn quiet" type="button" onClick={() => navigate(-1)}>Cancel</button>
        </div>
      </form>
    </>
  );
}
