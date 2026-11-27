-- Rollouts become percentage canaries (5% -> 25% -> 50% -> 100% of an agent's
-- callers) instead of cohort stages. Rollout history from the cohort model is
-- development data with no meaning under the new model, so it is cleared.
DELETE FROM rollout_events;
DELETE FROM promotion_requests;
DELETE FROM rollouts;
UPDATE eval_configs SET config = config - 'rollout';

ALTER TABLE rollouts RENAME COLUMN baseline TO trusted;
ALTER TABLE rollouts RENAME COLUMN stage_started_at TO step_started_at;
ALTER TABLE rollouts DROP COLUMN stages, DROP COLUMN stage, DROP COLUMN general_percent;
ALTER TABLE rollouts ADD COLUMN steps real[] NOT NULL, ADD COLUMN percent real NOT NULL;

ALTER TABLE promotion_requests DROP COLUMN from_stage, DROP COLUMN to_stage;
ALTER TABLE promotion_requests ADD COLUMN from_percent real NOT NULL, ADD COLUMN to_percent real NOT NULL;
