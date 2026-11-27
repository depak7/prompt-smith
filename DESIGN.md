# Design System: PromptSmith

## Product Context
- **What this is:** A self-hosted console for teams running voice AI agents. It controls which prompt each agent uses, checks every call, and rolls new prompts out safely.
- **Who it's for:** Engineers, and the product and ops people who own voice agents. It is opened daily, and urgently when something might be wrong.
- **Space:** Feature flags and rollouts (LaunchDarkly, Statsig), LLM prompt management (Langfuse), voice-agent platforms (Vapi, Retell).
- **Project type:** Web app (operations console), served by the gateway at `/ui`.
- **The one thing to remember:** *Calm control.* "I always know what my agents are saying, and nothing changes without me."

## Principles
1. **Answer the operator's question first.** Every agent page opens with one plain sentence: is it healthy, what are callers hearing, does anything need me? Numbers come second.
2. **The product explains itself.** Every number says what it measures ("passed, last 214 calls"). Every automatic behaviour is stated where it happens ("if v4 drops below 80%, its callers go back to v3 automatically").
3. **Risky actions are deliberate and reversible.** Nothing grows without approval. Show the evidence next to the button.
4. **Plain words.** Never show internal terms:

| Never in the UI | Say instead |
|---|---|
| flag, variant | prompt version |
| weight, allocation, percentage split | share of callers |
| cohort, segment, trait | label |
| baseline | trusted version |
| threshold, metric | quality check |
| judge, LLM-as-a-judge | AI reviewer |
| targeting key | caller ID |

## Aesthetic Direction
- **Direction:** Calm instrument panel. Industrial clarity, softened with warm neutrals and a single serif voice.
- **Decoration:** Minimal. Typography and spacing do the work: no gradients, blobs, illustrations or icon-in-circle grids.
- **Mood:** A quiet, well-run control room. Status is obvious at a glance; nothing shouts unless it needs you.
- **Signature visuals:**
  - **Who hears what:** a grid of 100 squares, one per 1 in 100 callers, coloured by version, with the 3 routing rules written underneath.
  - **The rollout stepper:** Started → 5% → 25% → 50% → 100%.
- **Reference research:** launchdarkly.com, langfuse.com, statsig.com and vapi.ai. They are loud-dark, dense-technical or generic SaaS. PromptSmith deliberately differs from all three: sentences before numbers, warm neutrals, teal.

## Typography
- **Status voice:** **Instrument Serif** (400). Used **only** for agent names, page titles and the one-line status sentence. Never for controls, tables or body copy.
- **Interface:** **Instrument Sans** (400/500/600), for all UI text, labels, buttons and body.
- **Data:** **Geist Mono** (400/500) with `font-variant-numeric: tabular-nums`, for IDs, numbers, percentages, durations, endpoints and prompt text.
- **Loading:** Google Fonts `family=Geist+Mono:wght@400;500&family=Instrument+Sans:wght@400;500;600&family=Instrument+Serif`. In the built app these are self-hosted (bundled), so self-hosted installs work offline.
- **Scale (px):**

| Style | Font | Size / line height |
|---|---|---|
| page title | serif | 40 / 1.05 |
| status sentence | serif | 22 / 1.35 |
| card title | sans 600 | 15 |
| body | sans | 15 / 1.55 |
| secondary | sans | 13.5 |
| label / eyebrow | sans 500, uppercase, +0.08em | 11–12 |
| data | mono | 13 |
| big number | mono 500 | 22 |

## Color
- **Approach:** Restrained. One accent (teal) plus warm neutrals. Status colors are used only for status.

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#F7F6F3` | `#141413` | page |
| `--surface` | `#FFFFFF` | `#1C1C1A` | cards, sidebar |
| `--sunken` | `#F0EEE9` | `#181816` | code, transcripts, tracks |
| `--ink` | `#1B1B18` | `#EDEBE6` | primary text |
| `--ink-2` | `#44433E` | `#CFCCC4` | secondary text |
| `--muted` | `#6B6A63` | `#9A988F` | captions, labels |
| `--line` | `#E6E4DE` | `#2C2B28` | borders |
| `--line-strong` | `#D6D3CB` | `#3A3935` | inputs, stepper track |
| `--accent` | `#0F6E6E` | `#4FB3B0` | primary actions, selection, progress |
| `--accent-soft` | `#E3EFEE` | `#1D2E2D` | selected row, focus halo |
| `--ok` / `--ok-soft` | `#2E7D4F` / `#E5F1E9` | `#5DB585` / `#1B2A21` | healthy, passed |
| `--warn` / `--warn-soft` | `#B7791F` / `#F7EEDC` | `#D9A54B` / `#2D2617` | needs attention, needs approval |
| `--bad` / `--bad-soft` | `#B42318` / `#F8E4E1` | `#EF7A6C` / `#321C19` | failing, failed call |
| `--ok-ink` / `--warn-ink` | `#276B43` / `#8C5B10` | same as `--ok` / `--warn` | status colours for **small text** (labels, tags, eyebrows); `--ok`/`--warn` stay for dots, bars and fills |

- **Version colors:** `--v1` `#0F6E6E`, `--v2` `#C98A2E`, `--v3` `#56627A`, `--v4` `#B5566A`. Dark: `#4FB3B0`, `#D9A54B`, `#8E9AB3`, `#D9849A`. A version keeps its color everywhere: grid, legends, chips, tables.
- **Health thresholds for color:** pass rate ≥ 90% is ok, 75–90% is warn, below 75% is bad. The agent's own rollback bar overrides this when set.
- **Dark mode:** surfaces redesigned (not inverted), accents lightened for contrast, no shadows.

## Spacing
- **Base unit:** 4 px. **Density:** comfortable.
- **Scale:** 2xs(2) xs(4) sm(8) md(12) lg(16) xl(20) 2xl(24) 3xl(32) 4xl(40).
- Card padding 20; gap between cards 20; main padding 28 × 36 (16 on mobile).

## Layout
- **Approach:** Grid-disciplined app shell.
  - **Sidebar (248 px):** the agents list with a health dot and today's pass rate, a "needs approval" count, "+ Add an agent", "Connect a bot", and sign out.
  - **Main:** breadcrumbs → agent name (serif) → status sentence → tabs: **Overview · Prompt versions · Rollout · Quality checks · Calls · Connect**.
  - **Overview:** two columns (1.55 : 1). The left holds "Who hears what" and quality today; the right holds the approval card and recent problems.
- **Max content width:** 1280 px. Below 960 px: one column, and the sidebar becomes a top agent switcher.
- **Radius:** sm 4 (chips, code), md 6 (buttons, inputs), lg 10 (cards, windows), full (dots, pills). Never bubbly.
- **Borders over shadows:** 1 px `--line`; at most one soft shadow on windows in light mode.

## Components
- **Status sentence:** serif, 22 px. The first word is the state, coloured ("Healthy." / "Needs attention." / "Failing."), then counts and what's happening.
- **Approval card:** warn-tinted. Eyebrow "Needs your approval", a serif question ("Give v4 to half of your callers?"), side-by-side evidence (candidate vs trusted version), a primary action plus "Not yet", and safety-net fine print.
- **Quality check row:** plain-language name, its kind ("Automatic" / "AI reviewer reads the transcript"), pass rate in mono, and a thin progress bar.
- **Stepper:** circles on a track; done = filled teal, now = teal ring with halo; percentages in mono under each step.
- **Timeline:** mono timestamp column with sentence entries ("You moved v4 to 25% of callers.").
- **Tables:** mono for IDs and numbers, right-aligned numbers, version chips with color squares, result pills (Passed / Failed · reason).
- **Buttons:** primary (teal fill), secondary (surface + strong border). No gradient buttons, no icon-only primary actions.

## Motion
- **Approach:** Minimal and functional. Animate only what explains a change: the stepper advancing, the who-hears-what grid recolouring, cards appearing after an action, toasts.
- **Easing:** enter ease-out, exit ease-in, move ease-in-out. **Duration:** micro 80 ms, short 180 ms, medium 300 ms. Respect `prefers-reduced-motion`.

## Decisions Log
| Date | Decision | Rationale |
|------|----------|-----------|
| 2026-11-27 | Initial design system: "calm instrument panel" | /design-consultation. The user chose calm control; research showed the category is loud-dark, dense-technical or generic SaaS. |
| 2026-11-27 | Sentences before dashboards | The operator's question is "what are callers hearing, and is it OK?". Answer it in words first. |
| 2026-11-27 | Serif only for names and status | A human, calm voice that differs from dev tools; limited so the UI stays technical. |
| 2026-11-27 | Teal accent, warm neutrals | Calm and trustworthy, unlike the category's purple, blue or neon. |
| 2026-11-27 | "Who hears what" grid replaces weights tables | Makes routing and rollouts obvious; shares of callers, not weights. |
| 2026-11-27 | Plain-words glossary | The user's requirement: "the product should explain itself". |
| 2026-11-28 | Added `--ok-ink` / `--warn-ink` for small text | /design-review: light-mode amber text was 3.37:1 (fails WCAG AA 4.5:1); fills keep the original hues. |

Approved preview: `~/.gstack/projects/depak7-prompt-smith/designs/design-system-20261127/preview.html`
