import { useState } from "react";
import { useToast } from "../../lib/hooks";

const SNIPPETS = (base: string) => ({
  "OpenAI SDK": `from openai import OpenAI

client = OpenAI(base_url="${base}", api_key="<your LLM key>")
client.chat.completions.create(
    model="gpt-4o-mini",
    messages=messages,
    stream=True,
    extra_headers={"X-Call-Id": call_id, "X-User-Id": caller_phone},
)`,
  "LiveKit Agents": `from livekit.plugins import openai

llm = openai.LLM(
    model="gpt-4o-mini",
    base_url="${base}",
    # pass X-Call-Id / X-User-Id per call if your setup allows extra headers
)`,
  "Pipecat": `from pipecat.services.openai.llm import OpenAILLMService

llm = OpenAILLMService(
    model="gpt-4o-mini",
    base_url="${base}",
)`,
  "curl": `curl ${base}/chat/completions \\
  -H "Content-Type: application/json" \\
  -H "X-Call-Id: call-123" -H "X-User-Id: +15551234567" \\
  -d '{"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "Hi"}]}'`,
});

export function ConnectTab({ agentId }: { agentId?: string }) {
  const id = agentId ?? "<agent-id>";
  const base = `${window.location.origin}/agents/${id}/v1`;
  const snippets = SNIPPETS(base);
  const [lang, setLang] = useState<keyof typeof snippets>("OpenAI SDK");
  const toast = useToast();
  const copy = (text: string) => navigator.clipboard?.writeText(text).then(() => toast("Copied."));

  return (
    <div className="grid-2">
      <div className="stack">
        <section className="card">
          <h2>1. Point the bot at PromptSmith</h2>
          <p className="sub">Change one setting in the bot: its language model address. Speech, voice and phone setup stay exactly as they are.</p>
          <div className="btn-row" style={{ marginTop: 14 }}>
            <code style={{ padding: "8px 10px", fontSize: 13 }}>{base}</code>
            <button className="btn" onClick={() => copy(base)}>Copy</button>
          </div>
          {!agentId && <p className="hint">Replace <code>&lt;agent-id&gt;</code> with an agent's ID, for example <code>appointments</code>.</p>}
        </section>
        <section className="card">
          <h2>2. Tell PromptSmith who's calling</h2>
          <p className="sub">Send these with each request. Only the caller ID really matters; the rest are optional.</p>
          <table style={{ marginTop: 12 }}>
            <thead><tr><th>Header</th><th>What it does</th></tr></thead>
            <tbody>
              <tr><td className="mono">X-User-Id</td><td><b>Recommended.</b> The caller (e.g. their phone number). A returning caller always hears the same version.</td></tr>
              <tr><td className="mono">X-Call-Id</td><td>One ID per phone call. Keeps the same version for the whole call and lets PromptSmith check the call when it ends.</td></tr>
              <tr><td className="mono">X-Label</td><td>Optional, e.g. <code>vip</code>. Labelled callers hear the version you choose for that label.</td></tr>
            </tbody>
          </table>
        </section>
        <section className="card">
          <h2>3. Say when the call ends</h2>
          <p className="sub">Optional. Without it, a call counts as ended after 2 minutes of silence, and is checked then.</p>
          <code style={{ display: "block", padding: "10px 12px", marginTop: 12, overflowX: "auto" }}>POST {base}/calls/&lt;call-id&gt;/end</code>
        </section>
      </div>
      <section className="card">
        <h2>Example</h2>
        <div className="btn-row" style={{ margin: "12px 0" }} role="tablist">
          {(Object.keys(snippets) as (keyof typeof snippets)[]).map((k) => (
            <button key={k} role="tab" aria-selected={lang === k} className={`btn${lang === k ? " primary" : ""}`} onClick={() => setLang(k)}>{k}</button>
          ))}
        </div>
        <pre className="prompt-text" style={{ maxHeight: "none" }}>{snippets[lang]}</pre>
        <button className="btn" style={{ marginTop: 10 }} onClick={() => copy(snippets[lang])}>Copy example</button>
      </section>
    </div>
  );
}

export function ConnectPage() {
  return (
    <>
      <div className="crumbs">Connect a bot</div>
      <h1 className="page-title" style={{ marginTop: 6 }}>Connect a bot</h1>
      <p className="page-desc">Any bot that talks to an OpenAI-compatible model works: LiveKit, Pipecat, Vapi, or your own.</p>
      <div style={{ marginTop: 24 }}><ConnectTab /></div>
    </>
  );
}
