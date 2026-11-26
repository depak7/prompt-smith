-- Rollout governance: one candidate at a time per flag, promotion requests for
-- human sign-off, and an audit trail of everything that happened.
CREATE TABLE rollouts (
    id               bigserial PRIMARY KEY,
    flag_key         text        NOT NULL,
    version          text        NOT NULL,
    baseline         text        NOT NULL,
    stages           text[]      NOT NULL,
    stage            text        NOT NULL,
    general_percent  real        NOT NULL DEFAULT 0,
    status           text        NOT NULL CHECK (status IN ('active', 'rolled_back', 'completed')),
    started_at       timestamptz NOT NULL DEFAULT now(),
    stage_started_at timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX one_active_rollout_per_flag ON rollouts (flag_key) WHERE status = 'active';

CREATE TABLE promotion_requests (
    id         bigserial PRIMARY KEY,
    rollout_id bigint      NOT NULL REFERENCES rollouts,
    flag_key   text        NOT NULL,
    version    text        NOT NULL,
    from_stage text        NOT NULL,
    to_stage   text        NOT NULL,
    pass_rate  real        NOT NULL,
    calls      integer     NOT NULL,
    status     text        NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    created_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz
);
CREATE UNIQUE INDEX one_pending_request_per_rollout ON promotion_requests (rollout_id) WHERE status = 'pending';

CREATE TABLE rollout_events (
    id         bigserial PRIMARY KEY,
    rollout_id bigint      NOT NULL REFERENCES rollouts,
    flag_key   text        NOT NULL,
    version    text        NOT NULL,
    event      text        NOT NULL,
    detail     jsonb       NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Pass rates per variant (rollback and promotion decisions).
CREATE INDEX calls_variant_results_idx ON calls (flag_key, (variant->>'version'), evaluated_at DESC)
    WHERE evaluated_at IS NOT NULL;
