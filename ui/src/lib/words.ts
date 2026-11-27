// The words the product speaks. DESIGN.md: plain language, never "flag", "cohort", "variant", "weight".
import type { AgentOverview, Check, RolloutEvent } from "../api";

export const pct = (rate: number | null | undefined, digits = 0): string =>
  rate == null ? "–" : `${(rate * 100).toFixed(digits)}%`;

export const share = (value: number): string => `${Number(value.toFixed(1))}%`;

export function duration(ms: number | null | undefined): string {
  if (ms == null) return "–";
  return ms >= 1000 ? `${Number((ms / 1000).toFixed(1))} s` : `${Math.round(ms)} ms`;
}

export function amount(value: number, unit?: string): string {
  if (unit === "ms") return duration(value);
  if (unit === "s") return `${Number(value.toFixed(1))} s`;
  if (unit === "words") return `${value} word${value === 1 ? "" : "s"}`;
  return String(value);
}

export function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  const mins = Math.round((Date.now() - date.getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours} h ago`;
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric" }) + " " +
    date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

export function stamp(iso: string): string {
  const date = new Date(iso);
  const today = new Date().toDateString() === date.toDateString();
  const time = date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return today ? `Today ${time}` : `${date.toLocaleDateString(undefined, { weekday: "short", day: "numeric" })} ${time}`;
}

export const agentName = (id: string): string => id.replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

export const HEALTH_WORD = { ok: "Healthy.", warn: "Needs attention.", bad: "Failing.", idle: "No calls yet." } as const;

/** The one-line answer to "is this agent OK, and what are callers hearing?" */
export function statusParts(o: AgentOverview): { lead: string; tone: string; text: string } {
  const lead = HEALTH_WORD[o.health];
  const tone = { ok: "ok-text", warn: "warn-text", bad: "bad-text", idle: "" }[o.health];
  const hours = o.window_hours === 24 ? "the last 24 hours" : `the last ${o.window_hours} hours`;
  let text: string;
  if (o.health === "idle") {
    text = o.calls > 0
      ? `${o.calls} call${o.calls === 1 ? "" : "s"} in ${hours}, none checked yet.`
      : `Point a bot at this agent to see how its calls go.`;
  } else {
    text = `${pct(o.pass_rate)} of ${o.calls.toLocaleString()} calls in ${hours} passed every check.`;
  }
  const r = o.rollout;
  if (r?.status === "active") {
    text += ` A new version, ${r.version}, is being tried on ${share(r.percent)} of callers`;
    text += o.approval ? ", and it's ready for the next step." : ".";
  } else if (r?.status === "rolled_back" && Date.now() - new Date(r.events.at(-1)?.at ?? 0).getTime() < 86_400_000) {
    text += ` ${r.version} was stepped back ${when(r.events.at(-1)?.at)}; its callers went back to ${r.trusted}.`;
  }
  return { lead, tone, text };
}

const OP_WORD: Record<string, string> = { ">": "above", ">=": "at or above", "<": "below", "<=": "at or below" };

/** "Time to first word at most 1.5 s", "No replies with links, lists or emoji". */
export function checkName(c: Pick<Check, "label" | "op" | "value" | "unit">): string {
  if (c.op === ">" && c.value === 0) return `No ${c.label.charAt(0).toLowerCase()}${c.label.slice(1)}`;
  if (c.op === ">" || c.op === ">=") return `${c.label} at most ${amount(c.value ?? 0, c.unit)}`;
  return `${c.label} at least ${amount(c.value ?? 0, c.unit)}`;
}

export const OPS = Object.entries(OP_WORD).map(([op, word]) => ({ op, word }));

/** A rollout timeline entry as a sentence. */
export function eventSentence(e: RolloutEvent, version: string): string {
  const d = e.detail as Record<string, number | string>;
  switch (e.event) {
    case "started":
      return `Rollout started: ${version} reaches ${share(Number(d.percent))} of callers. ${d.trusted} stays the trusted version.`;
    case "ready":
      return `Ready for ${share(Number(d.percent))}. Passed ${pct(Number(d.pass_rate))} of its last ${d.calls} calls.`;
    case "grown":
      return `You moved ${version} to ${share(Number(d.percent))} of callers.`;
    case "not_yet":
      return `You chose "not yet". It needs a fresh run of good calls before asking again.`;
    case "stepped_back":
      return `Stepped back automatically: passed only ${pct(Number(d.pass_rate))} of its last ${d.calls} calls (the bar is ${pct(Number(d.bar))}). Its callers went back to ${d.callers_back_to}.`;
    case "stopped":
      return `You stopped the rollout. Its callers went back to ${d.callers_back_to}.`;
    case "completed":
      return `${d.trusted} now reaches every caller and is the trusted version.`;
    default:
      return e.event;
  }
}

export function rateTone(rate: number | null): "ok" | "warn" | "bad" | "" {
  if (rate == null) return "";
  return rate >= 0.9 ? "ok" : rate >= 0.75 ? "warn" : "bad";
}
