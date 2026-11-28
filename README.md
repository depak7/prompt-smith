# PromptSmith

**Self-hosted prompt ops and guardrail gateway for voice agents.**

PromptSmith is an OpenAI-compatible LLM proxy (`/v1/chat/completions`). Voice bots built on LiveKit, Pipecat, Vapi or anything else that speaks the OpenAI API connect by changing one setting, `base_url`. Speech-to-text, text-to-speech and telephony stay untouched.

Behind that address:

- **Each agent owns its prompts.** Prompt versions live in self-hosted Flagsmith and are evaluated in-process through OpenFeature, at about 0.05 ms p99. Changing a prompt or who hears it needs no redeploy.
- **Every caller gets a consistent experience.** The same call keeps one version for every turn, and a returning caller lands on the same version across calls.
- **Every call is checked.** Automatic checks need no AI: time to first word, interruptions, reply length, markdown, links or emoji a voice can't say, and failures. On top, an AI reviewer answers your Yes/No questions about the transcript.
- **New versions roll out safely.** A new version reaches 5% → 25% → 50% → 100% of an agent's callers, with a human approving each step. It steps back to the trusted version automatically if its calls start failing.
- **A dashboard that explains itself** at `/ui`.

```
voice bot ──base_url──▶ PromptSmith ──▶ any OpenAI-compatible LLM
                          │   ▲
   flags (in-memory)      │   │ shares of callers, label rules (Admin API)
                          ▼   │
                        Flagsmith            Postgres: calls, turns, checks,
                                             rollouts, history
```

## In simple terms

Your voice bot talks to an LLM. PromptSmith sits in the middle like a **smart switchboard**. Change one setting in your bot (its `base_url`), and from then on PromptSmith decides **which prompt each caller hears**, **checks how every call went**, and **steps bad prompts back automatically**. Changing a prompt never needs a redeploy of your bot.

```
Caller ─▶ Voice bot (LiveKit / Pipecat / Vapi) ─▶ PromptSmith ─▶ LLM (OpenAI, Groq, ...)
                                                    │
                                     Flagsmith (which prompt?)  +  Postgres (what happened?)
```

### Which prompt does a caller hear?

An **agent** is one of your voice bots, like *Billing* or *Appointments*. A bot calling `/agents/billing/v1` gets Billing's prompts; a bot calling plain `/v1` gets the `default` agent's. For each turn:

1. **Same call, same version.** Every turn of a call uses the version it started with, even if you change things mid-call.
2. **Labelled callers.** If the bot sends a label (`X-Label: vip`) and you've set a rule for it, those callers hear the version you chose.
3. **Everyone else is split by caller ID** (`X-User-Id`), so a returning caller always hears the same version. When there's no caller ID, the call ID is used.

### What's in the dashboard (`/ui`)

- **Sign in** once with the admin key; the browser remembers it.
- **Agents** in the sidebar, each with a health dot, today's pass rate, and a badge when something needs your approval.
- **Overview:**
  - a one-line status ("Needs attention. 90% of 39 calls in the last 24 hours passed every check…");
  - **who hears what**: 100 squares, one per 1% of callers;
  - the routing rules for this agent;
  - quality in plain words;
  - the approval card with evidence;
  - recent problems.
- **Prompt versions:** edit prompts and model settings, set the share of callers by hand, add label rules.
- **Rollout:** start a rollout, see the step it's on and its history in sentences, stop it.
- **Quality checks:**
  - automatic checks written as sentences ("Fail the call when time to first word is above 1500 ms");
  - the AI reviewer's Yes/No questions and how many calls it reviews;
  - the rollout rules.
- **Calls:** failed or all calls, the transcript, and why each one passed or failed.
- **Connect:** the address, the headers, and copy-paste examples for this agent.

### How it's built

| Part | What it is | Why |
|---|---|---|
| Gateway | Python + FastAPI | Same language as LiveKit and Pipecat |
| Prompts | Flagsmith, read through OpenFeature (an open standard) | Self-hosted; the standard leaves room for other flag tools |
| Records | Postgres | Calls, turns, checks, rollouts and history, shared by every gateway copy |
| Dashboard | React + TypeScript in `ui/`, built into the gateway | One thing to deploy; fonts bundled, so it works offline |
| Packaging | Docker + docker compose | Two gateway copies by default |

**The core is plug-in style.** `src/promptsmith/core` only talks to small interfaces:
- something that picks a prompt version;
- something that calls an LLM;
- something that changes who hears what;
- something that stores calls.

Flagsmith, OpenAI-compatible LLMs and Postgres plug in behind them (`src/promptsmith/adapters`), and an automatic check (import-linter) keeps vendor code out of the core.

**Many copies are safe.** Postgres coordinates them:
- every copy sees the same pin for a call;
- each finished call is checked by exactly one copy;
- only one copy at a time can make a rollout decision for an agent.

The visual design is defined in [`DESIGN.md`](DESIGN.md).

## Quickstart

Requires Docker and `openssl`.

```bash
export OPENAI_API_KEY=sk-...                # or PROMPTSMITH_UPSTREAM_BASE_URL / _API_KEY for any provider
export PROMPTSMITH_JUDGE_MODEL=gpt-4o-mini  # optional: enables the AI reviewer
./scripts/bootstrap.sh
```

The script:
- starts Postgres, Flagsmith and two PromptSmith copies;
- creates the Flagsmith keys and writes them to `deploy/.env` (secrets, git-ignored);
- adds a starter agent, `default`, with sensible automatic checks.

It is safe to re-run. When it finishes:

| | |
|---|---|
| Dashboard | `http://localhost:8080/ui`, signed in with `PROMPTSMITH_ADMIN_API_KEY` from `deploy/.env` |
| Gateway | `http://localhost:8080/agents/<agent>/v1` (or `/v1` for the `default` agent) |
| Flagsmith | `http://localhost:8000`, with the login printed by the script |

To try it without an LLM account, run the bundled mock (`uv run uvicorn examples.mock_llm:app --port 9000`). Then bootstrap with `PROMPTSMITH_UPSTREAM_BASE_URL=http://host.docker.internal:9000/v1 PROMPTSMITH_JUDGE_MODEL=mock-judge`. The mock's reviewer fails any call where the caller says "cancel".

## Connecting a bot

Point the bot's language-model address at its agent (`examples/openai_client.py`):

```python
client = OpenAI(base_url="http://localhost:8080/agents/appointments/v1", api_key="...")
client.chat.completions.create(..., extra_headers={"X-User-Id": caller_phone, "X-Call-Id": call_id})
```

| Header | What it does |
|---|---|
| `X-User-Id` (or the OpenAI `user` field) | **Recommended.** The caller. A returning caller always hears the same version. |
| `X-Call-Id` | One per phone call. Keeps one version for the whole call and lets PromptSmith check the call when it ends. |
| `X-Label` | Optional, e.g. `vip`. Labelled callers hear the version you choose for that label. |
| `X-Agent-Id` | Alternative to putting the agent in the URL. |

When the call hangs up, `POST {base_url}/calls/{call_id}/end`. This is optional: without it, a call counts as ended after 2 minutes with no turns.

The prompt in your bot's code is replaced by the agent's prompt version:
- Only the leading system message is replaced; system messages added later in the conversation are kept.
- A version without a prompt leaves the bot's own prompt as it is.
- Prompts can use `{{agent_id}}`, `{{user_id}}`, `{{call_id}}` and `{{label}}`.

Every response carries `X-Promptsmith-Variant` (the version heard), `X-Promptsmith-Flag-Reason` (e.g. `SPLIT`, `PINNED`, `FALLBACK`) and `X-Promptsmith-Eval-Us`.

**Keys.** If `PROMPTSMITH_UPSTREAM_API_KEY` is set, PromptSmith uses it. Otherwise it forwards the caller's `Authorization` header (bring your own key). With `PROMPTSMITH_API_KEYS` set, callers must present one of those keys, and it is never forwarded.

**If Flagsmith is down or not loaded yet,** every turn gets `PROMPTSMITH_FALLBACK_VARIANT` within 1 ms; calls never wait on Flagsmith. Unknown agents get the fallback too.

## Rollouts

```
start ─▶ 5% ──approve──▶ 25% ──approve──▶ 50% ──approve──▶ 100% (now the trusted version)
          └──── calls failing: automatic step back, every caller returns to the trusted version ────┘
```

- **Starting.** The **trusted version** is the one most callers hear when the rollout starts; it keeps everyone else. The new version starts at the first step.
- **Automatic checks.** Every copy of the gateway checks active rollouts every `PROMPTSMITH_GOVERNOR_TICK_S` (15 s):
  - It **steps back** when the new version passes fewer than *X%* of its last *N* calls.
  - It **asks you to go further** when it passes at least *Y%* of *M* calls at the current step.
  - Both rules are set per agent on the Quality checks tab.
- **Human decisions.** You approve each step, choose "Not yet", or stop the rollout. "Not yet" waits for a fresh run of good calls before asking again. Every event is in the rollout's history.
- **Locked split.** While a rollout runs, the agent's split is managed by the rollout; stop it to set shares by hand.

## Quality checks

When a call ends, one gateway copy checks it.

**Automatic checks** run on every call and cost nothing. Each one is a limit that fails the call when it's crossed:
- time to first word;
- time to finish a reply;
- failed replies;
- replies cut off;
- replies with links, lists or emoji;
- longest and average reply length;
- tool calls;
- turns and call length.

**AI reviewer:** your Yes/No questions, such as *"Did the agent confirm the appointment date?"*, are answered from the transcript in one request per call, and a **No** fails the call. You choose the share of calls it reviews. The reviewer is any OpenAI-compatible model (`PROMPTSMITH_JUDGE_MODEL`, optionally `PROMPTSMITH_JUDGE_BASE_URL` / `_API_KEY`).

## Admin API

Everything in the dashboard is also an API (`Authorization: Bearer $PROMPTSMITH_ADMIN_API_KEY`). The full list is in [`src/promptsmith/api/admin.py`](src/promptsmith/api/admin.py). For example:

```bash
curl -X POST $GW/admin/agents -H "$AUTH" -d '{"id": "billing", "system_prompt": "..."}'
curl -X PUT  $GW/admin/agents/billing/versions/v2 -H "$AUTH" -d '{"system_prompt": "..."}'
curl -X POST $GW/admin/agents/billing/rollout -H "$AUTH" -d '{"version": "v2"}'
curl -X PUT  $GW/admin/agents/billing/labels/vip -H "$AUTH" -d '{"version": "v2"}'
```

## Experiments

PromptSmith can report to Flagsmith Experimentation, so Flagsmith's statistics (not a spreadsheet) say which prompt version, or model, wins.

- **Exposure:** when a call is first served a version, the caller is reported to Flagsmith (`get_experiment_flag`).
- **Conversion:** when the call has been scored, `call_passed` or `call_failed` is sent (`track_event`). A call passes when every check passes.
- **Identity:** both events use the caller ID (`X-User-Id`) when the bot sends one, otherwise the call ID (`X-Call-Id`), so Flagsmith can join them. A call keeps its version for its whole length.

To run one:

1. Run Flagsmith with Experimentation enabled and a warehouse (the compose file sets `EXPERIMENTATION_ENABLED` and uses the Flagsmith database).
2. In Flagsmith, create a `call_passed` metric and an experiment on the agent's flag (`agent_<name>`). The experiment must list every variation of the flag.
3. Set `PROMPTSMITH_EXPERIMENTS=true` and a server-side key in `PROMPTSMITH_FLAGSMITH_ENVIRONMENT_KEY`.
4. Send traffic. `scripts/simulate_calls.py --url http://localhost:8080/agents/<agent>/v1 --calls 140` sends scripted calls with their own caller IDs.

Flagsmith shows no win probability until each variation has at least 50 identities, so run enough calls before reading the result. Install the extra with `uv sync --extra flagsmith`.

## Configuration

All settings are environment variables with the `PROMPTSMITH_` prefix (see `src/promptsmith/config.py`).

| Variable | Default | |
|---|---|---|
| `UPSTREAM_BASE_URL`, `UPSTREAM_API_KEY` | OpenAI, none | LLM the gateway calls |
| `FLAG_PROVIDER` | `flagsmith` | `none` serves the fallback prompt only |
| `FLAGSMITH_API_URL`, `FLAGSMITH_ENVIRONMENT_KEY` | | Server-side key (`ser.…`) for in-process evaluation |
| `EXPERIMENTS`, `FLAGSMITH_EVENTS_URL` | `false`, the API URL without `/v1/` | Report exposures and `call_passed` / `call_failed` to Flagsmith Experimentation (see Experiments) |
| `FALLBACK_VARIANT` | `{"version":"fallback"}` | Served when prompts are unavailable |
| `DATABASE_URL` | none | Postgres; enables pinning, checks, rollouts, the dashboard's data |
| `CONTROL_PLANE` + `FLAGSMITH_ADMIN_API_KEY`, `FLAGSMITH_PROJECT_ID`, `FLAGSMITH_ENVIRONMENT_CLIENT_KEY` | `none` | Lets PromptSmith manage agents and rollouts in Flagsmith |
| `ADMIN_API_KEY` | none | Required for the dashboard and `/admin` |
| `API_KEYS` | none | JSON list of keys callers must present |
| `CALL_IDLE_TIMEOUT_S` | `120` | A call with no turn for this long has ended |
| `JUDGE_MODEL`, `JUDGE_BASE_URL`, `JUDGE_API_KEY` | none | AI reviewer |
| `EVAL_WORKERS`, `GOVERNOR_TICK_S` | `4`, `15` | Per gateway copy |

Database migrations run with `promptsmith migrate`; compose runs it before the gateway starts.

## Development

```bash
uv sync --all-extras
uv run pytest                      # unit tests
uv run lint-imports                # core stays vendor-neutral
docker compose -f deploy/docker-compose.yml up -d postgres flagsmith flagsmith-task-processor
uv run pytest -m integration       # needs the stack and the Flagsmith keys in the environment

cd ui && npm ci && npm run dev     # dashboard on :5173, talking to a gateway on :8080
npm run build                      # builds into src/promptsmith/ui/dist (the Docker image does this)
```

## Not built yet

- Recording who approved each step (one shared admin key today; no user accounts or roles).
- Sending call outcomes to Flagsmith's own experiments.
- Provider-specific signals (Vapi end-of-call webhooks, LiveKit/Pipecat events).
- Flag tools other than Flagsmith; native non-OpenAI LLM APIs.
- In-call guardrails (PII redaction, output filtering).
- `/v1/responses` and realtime/WebSocket APIs.
