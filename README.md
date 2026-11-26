# PromptSmith

**Self-hosted prompt ops and guardrail gateway for voice agents.**

PromptSmith is an OpenAI-compatible LLM proxy (`/v1/chat/completions`). Voice agents built on LiveKit, Pipecat, Vapi or anything else that speaks the OpenAI API integrate by changing one `base_url`. STT, TTS and telephony stay untouched.

Behind that URL:

- **Prompts and models come from feature flags.** Versions live in self-hosted Flagsmith and are evaluated in-process through OpenFeature, at about 40 µs p99. Changing a prompt or a traffic split needs no redeploy.
- **Every call keeps one prompt.** The variant chosen on the first turn is pinned for the whole call, even if weights or text change mid-call.
- **Every call is measured.** Rule metrics (TTFT, interruptions, reply length, markdown/URLs/emoji the voice engine would read aloud, failures) need no LLM. On top, an LLM judge answers your Yes/No questions about the transcript.
- **Rollouts govern themselves, asymmetrically.** A failing variant is rolled back to the baseline automatically. A passing variant only expands through cohorts (`internal → beta_users → general`) when a human approves.

```
voice agent ──base_url──▶ PromptSmith ──▶ any OpenAI-compatible LLM
                            │   ▲
     flags (in-memory, ~40µs)│   │ weights, cohort overrides (Admin API)
                            ▼   │
                          Flagsmith            Postgres: calls, turns, metrics,
                                               evaluations, rollouts, audit trail
```

## Quickstart

Requires Docker and `openssl`.

```bash
export OPENAI_API_KEY=sk-...                # or PROMPTSMITH_UPSTREAM_BASE_URL / _API_KEY for any provider
export PROMPTSMITH_JUDGE_MODEL=gpt-4o-mini  # optional: enables judge criteria
./scripts/bootstrap.sh
```

The script starts Postgres, Flagsmith and two PromptSmith replicas. It creates the Flagsmith keys, writes them to `deploy/.env` (secrets, git-ignored), and seeds a starter prompt flag `ps_prompt` with sensible thresholds. It is safe to re-run. When it finishes:

| | |
|---|---|
| Gateway | `http://localhost:8080/v1` or `http://localhost:8080/agents/<agent_id>/v1` |
| Dashboard | `http://localhost:8080/ui` (admin key: `PROMPTSMITH_ADMIN_API_KEY` in `deploy/.env`) |
| Flagsmith | `http://localhost:8000` (login printed by the script) |

Then point your agent at the gateway (`examples/openai_client.py`):

```python
client = OpenAI(base_url="http://localhost:8080/agents/support/v1", api_key="...")
client.chat.completions.create(..., extra_headers={"X-Call-Id": call_id})
```

To try it with no LLM account, run the bundled mock (`uv run uvicorn examples.mock_llm:app --port 9000`) and bootstrap with `PROMPTSMITH_UPSTREAM_BASE_URL=http://host.docker.internal:9000/v1 PROMPTSMITH_JUDGE_MODEL=mock-judge`.

## Integrating an agent

| What | How |
|---|---|
| Agent identity | Path `/agents/<agent_id>/v1`, or header `X-Agent-Id` |
| Call identity (enables pinning, metrics, judge) | Header `X-Call-Id`, one per phone call |
| Caller identity | Header `X-User-Id`, or the OpenAI `user` field |
| Cohort (for staged rollouts) | Header `X-Cohort`, e.g. `internal`, `beta_users` |
| Call ended | `POST {base_url}/calls/{call_id}/end`. Optional: without it a call ends after 2 minutes with no turns. |

The prompt in your agent code is replaced by the flag's prompt. Only the leading system message is replaced; system messages injected later in the conversation are kept. A version without a `system_prompt` leaves the agent's prompt as it is. The prompt can use `{{agent_id}}`, `{{user_id}}`, `{{call_id}}` and `{{cohort}}`.

Every response carries `X-Promptsmith-Variant`, `X-Promptsmith-Flag-Reason` (`SPLIT`, `PINNED`, `FALLBACK`, …) and `X-Promptsmith-Eval-Us`.

**Keys.** If `PROMPTSMITH_UPSTREAM_API_KEY` is set, PromptSmith uses it. Otherwise it forwards the caller's `Authorization` header (bring your own key). With `PROMPTSMITH_API_KEYS` set, callers must present one of those keys, and it is never forwarded.

## Prompt versions

A prompt flag is a multivariate flag whose variants are JSON:

```json
{"version": "v2-concise", "system_prompt": "...", "model": "gpt-4o-mini", "temperature": 0.3, "max_tokens": 150}
```

Manage versions in the dashboard or the admin API. Flagsmith is the single source of truth, and PromptSmith writes to it through its Admin API:

```bash
curl -X PUT $GW/admin/flags/ps_prompt/versions/v2 -H "Authorization: Bearer $ADMIN" -d '{"system_prompt": "..."}'
curl -X PUT $GW/admin/flags/ps_prompt/weights     -H "Authorization: Bearer $ADMIN" -d '{"v1": 90, "v2": 10}'
```

Edit prompt **text** only through PromptSmith. Weights and on/off can also be changed in the Flagsmith UI, and every replica picks changes up within about 10 s. A new version starts at 0% traffic; saving an existing version overwrites it.

**If Flagsmith is down or not loaded yet,** every turn is served `PROMPTSMITH_FALLBACK_VARIANT` within 1 ms, and calls never wait on Flagsmith.

## Evaluation

When a call ends, one replica evaluates it. Settings are per flag (dashboard → Evaluation, or `PUT /admin/flags/{flag}/eval-config`).

**Rule metrics** (no LLM, every call):

`ttft_p50_ms`, `ttft_p95_ms`, `ttft_max_ms`, `turn_p95_ms`, `turns`, `duration_s`, `error_turns`, `interrupted_turns` (caller barged in or the stream broke), `max_reply_words`, `avg_reply_words`, `unspeakable_turns` (markdown, URLs, emoji), `tool_call_turns`.

**Thresholds** fail a call: for example `ttft_p95_ms > 1500` or `unspeakable_turns > 0`.

**Judge criteria** are Yes/No questions such as *"Did the agent confirm the booking date?"*. One judge request per call answers all of them, and a **No** fails the call. `judge_sample_percent` controls how many calls are judged. The judge is any OpenAI-compatible model (`PROMPTSMITH_JUDGE_MODEL`, optional `PROMPTSMITH_JUDGE_BASE_URL` / `_API_KEY`).

## Rollouts

```
start ─▶ internal ──approve──▶ beta_users ──approve (pick %)──▶ general N% ──approve 100%──▶ new baseline
            └──────────────── pass rate below bar: automatic rollback to baseline ────────────────┘
```

1. `POST /admin/flags/{flag}/rollouts {"version": "v2"}`. The candidate is served to the first cohort only, through a Flagsmith segment on trait `cohort`. The **baseline** is the variant with the most general traffic, and it is never rolled back.
2. Every replica checks active rollouts every `PROMPTSMITH_GOVERNOR_TICK_S` (15 s), with a per-flag lock so only one acts at a time.
   - If the candidate's pass rate over the last `rollback_min_calls` falls below `rollback_pass_rate`: cohort overrides are removed and its traffic returns to the baseline.
   - If it stays at or above `promote_pass_rate` over `promote_min_calls` calls in the current stage: a promotion request is queued.
3. A human approves or rejects in the dashboard. Going general, the approver picks the percentage; at 100% the candidate becomes the new baseline. Every step is in the rollout's audit trail.

## Configuration

All settings are environment variables with the `PROMPTSMITH_` prefix (see `src/promptsmith/config.py`).

| Variable | Default | |
|---|---|---|
| `UPSTREAM_BASE_URL`, `UPSTREAM_API_KEY` | OpenAI, none | LLM the gateway calls |
| `FLAG_PROVIDER` | `flagsmith` | `none` serves the fallback variant only |
| `FLAGSMITH_API_URL`, `FLAGSMITH_ENVIRONMENT_KEY` | | Server-side key (`ser.…`) for local evaluation |
| `PROMPT_FLAG` | `ps_prompt` | Flag the gateway serves |
| `FALLBACK_VARIANT` | `{"version":"fallback"}` | Served when flags are unavailable |
| `DATABASE_URL` | none | Postgres; enables pinning, metrics, judge, rollouts |
| `CONTROL_PLANE` + `FLAGSMITH_ADMIN_API_KEY`, `FLAGSMITH_PROJECT_ID`, `FLAGSMITH_ENVIRONMENT_CLIENT_KEY` | `none` | Enables the prompt registry and rollouts |
| `ADMIN_API_KEY` | none | Required for `/admin` and the dashboard |
| `API_KEYS` | none | JSON list of keys callers must present |
| `CALL_IDLE_TIMEOUT_S` | `120` | A call with no turn for this long has ended |
| `JUDGE_MODEL`, `JUDGE_BASE_URL`, `JUDGE_API_KEY` | none | LLM judge |
| `EVAL_WORKERS`, `GOVERNOR_TICK_S` | `4`, `15` | Per replica |

Database migrations run with `promptsmith migrate`; compose runs it before the gateway starts.

## Design

- **Vendor-neutral core.** `src/promptsmith/core` defines ports (`FlagEvaluator`, `LLMClient`, `RolloutControlPlane`, `CallStore`, …) and never imports a web framework, an HTTP client or a vendor SDK. An import-linter rule enforces this. Integrations live in `src/promptsmith/adapters`.
  - Flag evaluation goes through OpenFeature, so any OpenFeature provider works for serving.
  - Writes (versions, weights, cohort overrides) go through the `RolloutControlPlane` port; v1 ships the Flagsmith adapter.
  - To add Unleash, GrowthBook or a native LLM API, implement the port and select it in `bootstrap.py`.
- **Off the hot path.** Turns are written to Postgres in background batches. Evaluation and governance run in background tasks. A Postgres outage never delays a call; pinning then falls back to fresh evaluation.
- **Horizontal scale.** Any number of replicas: pins, the evaluation queue (`SKIP LOCKED`) and rollout decisions (advisory locks) are coordinated through Postgres.

## Development

```bash
uv sync --all-extras
uv run pytest                      # unit tests
uv run lint-imports                # core stays vendor-neutral
docker compose -f deploy/docker-compose.yml up -d postgres flagsmith flagsmith-task-processor
uv run pytest -m integration       # needs the stack + Flagsmith keys in the environment
```

## Not in v1

- Provider-specific signals (Vapi end-of-call webhooks, LiveKit/Pipecat events).
- Sending verdicts to Flagsmith Experimentation.
- Control planes other than Flagsmith.
- Native non-OpenAI LLM APIs.
- In-line streaming guardrails (PII redaction, output filtering).
- `/v1/responses` and realtime/WebSocket APIs.
