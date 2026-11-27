import type { AgentOverview } from "../api";
import { share } from "../lib/words";

/** Spread `counts` over 100 cells so each version's squares are evenly interleaved. */
function cells(shares: { version: string; share: number }[]): string[] {
  const total = shares.reduce((s, v) => s + v.share, 0) || 1;
  // largest remainder so the squares add up to exactly 100
  const exact = shares.map((v) => ({ v: v.version, n: (v.share / total) * 100 }));
  const counts = exact.map((e) => ({ v: e.v, n: Math.floor(e.n), r: e.n - Math.floor(e.n) }));
  let left = 100 - counts.reduce((s, c) => s + c.n, 0);
  [...counts].sort((a, b) => b.r - a.r).forEach((c) => { if (left > 0) { c.n += 1; left -= 1; } });
  // interleave: place each version at evenly spaced positions, smallest share first
  const out: string[] = new Array(100).fill("");
  const order = counts.filter((c) => c.n > 0).sort((a, b) => a.n - b.n);
  for (const c of order.slice(0, -1)) {
    const free = out.map((x, i) => (x ? -1 : i)).filter((i) => i >= 0);
    for (let k = 0; k < c.n; k++) out[free[Math.floor(((k + 0.5) * free.length) / c.n)]] = c.v;
  }
  const rest = order.at(-1)?.v ?? "";
  return out.map((x) => x || rest);
}

export function HearGrid({ agent, colors }: { agent: AgentOverview; colors: Record<string, string> }) {
  const live = agent.versions.filter((v) => v.share > 0);
  const grid = cells(live);
  const rollout = agent.rollout?.status === "active" ? agent.rollout : null;
  return (
    <>
      <div className="hear" role="img" aria-label={live.map((v) => `${v.version}: ${share(v.share)} of callers`).join(", ")}>
        {grid.map((v, i) => <i key={i} style={{ background: colors[v] ?? "var(--line-strong)" }} />)}
      </div>
      <div className="legend">
        {live.map((v) => (
          <span key={v.version}>
            <i className="sw" style={{ background: colors[v.version] }} />
            {v.version}
            {v.version === agent.trusted && <span className="muted">{"\u00b7\u00a0trusted"}</span>}
            {rollout?.version === v.version && <span className="muted">{"\u00b7\u00a0being tried"}</span>}
            <span className="pct">{share(v.share)}</span>
          </span>
        ))}
      </div>
    </>
  );
}

export function RoutingRules({ agent }: { agent: AgentOverview }) {
  const labels = Object.entries(agent.labels);
  return (
    <div className="rules">
      <div className="muted small">How each caller is routed, in order</div>
      <div className="rule"><span className="n">1</span><span>
        <b>Same call, same version.</b> Every turn of a call uses the version it started with, even if you change things mid-call.
      </span></div>
      <div className="rule"><span className="n">2</span><span>
        <b>Labelled callers.</b>{" "}
        {labels.length
          ? <>Callers your bot labels go to the version you chose: {labels.map(([l, v], i) => (
              <span key={l}>{i ? ", " : ""}<code>{l}</code> → {v}</span>))}.</>
          : <>None set up. Your bot can send a label like <code>vip</code> and you choose which version those callers hear.</>}
      </span></div>
      <div className="rule"><span className="n">3</span><span>
        <b>Everyone else is split by caller ID.</b> A returning caller always lands on the same version, so their experience stays consistent.
      </span></div>
    </div>
  );
}
