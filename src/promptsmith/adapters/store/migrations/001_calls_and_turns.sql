-- One row per call. Also the pin: `variant` is the exact prompt payload every
-- turn of the call uses, fixed by the first turn.
CREATE TABLE calls (
    call_id      text PRIMARY KEY,
    agent_id     text,
    user_id      text,
    cohort       text,
    flag_key     text        NOT NULL,
    variant      jsonb       NOT NULL,
    started_at   timestamptz NOT NULL DEFAULT now(),
    last_turn_at timestamptz NOT NULL DEFAULT now(),
    ended_at     timestamptz,
    end_reason   text CHECK (end_reason IN ('explicit', 'idle'))
);
CREATE INDEX calls_open_idx ON calls (last_turn_at) WHERE ended_at IS NULL;

-- One row per LLM turn, raw text included. call_id is NULL when the client sent no X-Call-Id.
CREATE TABLE turns (
    id              bigserial PRIMARY KEY,
    call_id         text,
    created_at      timestamptz NOT NULL,
    variant_version text        NOT NULL,
    flag_reason     text        NOT NULL,
    eval_us         integer     NOT NULL,
    model           text,
    stream          boolean     NOT NULL,
    status          integer     NOT NULL,
    ttft_ms         real,
    total_ms        real,
    user_text       text        NOT NULL,
    response_text   text        NOT NULL,
    finish_reason   text,
    error           text
);
CREATE INDEX turns_call_idx ON turns (call_id, id);
