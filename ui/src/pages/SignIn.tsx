import { useState, type FormEvent } from "react";
import { api, ApiError } from "../api";
import { BrandMark } from "../components/Shell";

export function SignIn({ onSignedIn }: { onSignedIn: (key: string) => void }) {
  const [key, setKey] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.session(key.trim());
      onSignedIn(key.trim());
    } catch (err) {
      setError(err instanceof ApiError && err.status === 401
        ? "That key doesn't match. Check PROMPTSMITH_ADMIN_API_KEY in your deployment settings."
        : err instanceof ApiError && err.status === 404
          ? "The admin console is turned off on this gateway. Set PROMPTSMITH_ADMIN_API_KEY and restart it."
          : `Couldn't reach PromptSmith: ${(err as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="signin">
      <div className="signin-left">
        <div className="brand" style={{ padding: 0 }}><BrandMark />PromptSmith</div>
        <div className="quote">Know what every agent is saying. Change it safely.</div>
        <ul>
          <li>See which prompt each caller hears</li>
          <li>Try new prompts on a few callers first</li>
          <li>Bad versions step back on their own</li>
        </ul>
      </div>
      <div className="signin-right">
        <form className="signin-form" onSubmit={submit}>
          <h1>Sign in</h1>
          <p className="hint" style={{ margin: 0 }}>Use the admin key your team set when deploying PromptSmith. You'll stay signed in on this browser.</p>
          <label className="field">Admin key
            <input className="input mono" type="password" autoComplete="current-password" autoFocus required
              value={key} onChange={(e) => setKey(e.target.value)} aria-invalid={!!error} />
          </label>
          {error && <div className="notice bad" role="alert">{error}</div>}
          <p className="hint" style={{ margin: 0 }}>Can't find it? It's <code>PROMPTSMITH_ADMIN_API_KEY</code> in your deployment settings.</p>
          <button className="btn primary" type="submit" disabled={busy || !key.trim()} style={{ justifyContent: "center" }}>
            {busy ? "Checking…" : "Sign in"}
          </button>
        </form>
      </div>
    </div>
  );
}
