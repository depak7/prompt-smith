import { api, type AgentOverview, type Approval, type Rollout } from "../api";
import { useAction } from "../lib/hooks";
import { eventSentence, pct, share, stamp } from "../lib/words";

export function ApprovalCard({ agent, approval, rollbackBar, onDone }: {
  agent: AgentOverview; approval: Approval; rollbackBar?: number; onDone: () => void;
}) {
  const { busy, run } = useAction();
  const trusted = agent.version_stats[agent.trusted];
  const target = approval.to_percent;
  const question = target >= 100 ? `Give ${approval.version} to every caller?`
    : target === 50 ? `Give ${approval.version} to half of your callers?`
    : `Give ${approval.version} to ${share(target)} of your callers?`;
  return (
    <section className="card approve" aria-labelledby={`approval-${approval.id}`}>
      <div className="eyebrow">Needs your approval</div>
      <h3 id={`approval-${approval.id}`}>{question}</h3>
      <p className="sub" style={{ color: "var(--ink-2)" }}>
        {approval.version} reaches {share(approval.from_percent)} of callers today and is doing well.
        {target >= 100 && ` After this it becomes the trusted version.`}
      </p>
      <div className="evidence">
        <div><span className="muted small">{approval.version} · being tried</span>
          <div className="big">{pct(approval.pass_rate)}</div>
          <span className="muted small">passed, last {approval.calls} calls</span></div>
        <div><span className="muted small">{agent.trusted} · trusted</span>
          <div className="big">{pct(trusted?.pass_rate ?? null)}</div>
          <span className="muted small">passed, last 24 hours</span></div>
      </div>
      <div className="btn-row">
        <button className="btn primary" disabled={busy}
          onClick={() => run(() => api.approve(approval.id), `${approval.version} now reaches ${share(target)} of callers.`).then(onDone)}>
          {target >= 100 ? "Give it to everyone" : `Move to ${share(target)}`}
        </button>
        <button className="btn" disabled={busy}
          onClick={() => run(() => api.notYet(approval.id), "Okay. It will ask again after a fresh run of good calls.").then(onDone)}>
          Not yet
        </button>
      </div>
      <p className="fineprint">
        Safety net: if {approval.version} drops below {pct(rollbackBar ?? 0.8)} at any point, its callers go back to {agent.trusted} automatically and you'll see why here.
      </p>
    </section>
  );
}

export function Stepper({ rollout }: { rollout: Rollout }) {
  const points = [0, ...rollout.steps];
  const nowIndex = rollout.status === "completed" ? points.length - 1 : points.indexOf(rollout.percent);
  const names = (p: number, i: number) => (i === 0 ? "Started" : p >= 100 ? "Everyone" : p === 50 ? "Half" : i === 1 ? "First callers" : "");
  const width = `${(100 / points.length) * (points.length - 1)}%`;
  const fill = nowIndex <= 0 ? "0%" : `${(100 / points.length) * nowIndex}%`;
  return (
    <div className="stepper" style={{ gridTemplateColumns: `repeat(${points.length}, 1fr)` }}>
      <div className="track" style={{ left: `${50 / points.length}%`, width }} />
      <div className="fill" style={{ left: `${50 / points.length}%`, width: fill }} />
      {points.map((p, i) => {
        const state = i < nowIndex || rollout.status === "completed" ? "done" : i === nowIndex && rollout.status === "active" ? "now" : "";
        return (
          <div key={p} className={`step ${state}`}>
            <div className="c">{state === "done" ? "✓" : state === "now" ? "●" : ""}</div>
            {state === "now" ? "Now" : names(p, i) || " "}
            <span className="pct">{share(p)}</span>
          </div>
        );
      })}
    </div>
  );
}

export function Timeline({ rollout }: { rollout: Rollout }) {
  return (
    <ul className="timeline">
      {[...rollout.events].reverse().map((e, i) => (
        <li key={i}><span className="t">{stamp(e.at)}</span><span>{eventSentence(e, rollout.version)}</span></li>
      ))}
    </ul>
  );
}
