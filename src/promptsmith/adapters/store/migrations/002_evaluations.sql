-- Evaluation result per call (rule metrics + judge) and the queue of calls to evaluate.
ALTER TABLE calls
    ADD COLUMN eval_claimed_at timestamptz,
    ADD COLUMN evaluated_at    timestamptz,
    ADD COLUMN passed          boolean,
    ADD COLUMN judged          boolean,
    ADD COLUMN judge_error     text,
    ADD COLUMN failures        text[];
CREATE INDEX calls_to_evaluate_idx ON calls (ended_at) WHERE ended_at IS NOT NULL AND evaluated_at IS NULL;

-- One row per metric per call. passed is NULL when no threshold applies.
CREATE TABLE call_metrics (
    call_id text             NOT NULL REFERENCES calls ON DELETE CASCADE,
    name    text             NOT NULL,
    value   double precision NOT NULL,
    passed  boolean,
    detail  text,
    PRIMARY KEY (call_id, name)
);

-- Thresholds, judge criteria and judge sample rate, per prompt flag.
CREATE TABLE eval_configs (
    flag_key   text PRIMARY KEY,
    config     jsonb       NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
