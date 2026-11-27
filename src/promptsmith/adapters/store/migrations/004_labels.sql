-- Callers are grouped by an optional label from the bot (X-Label), not cohorts.
ALTER TABLE calls RENAME COLUMN cohort TO label;
