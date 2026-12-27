-- Agents can run on a person's own Claude plan, on a local model, or on the API.
-- Only the API reports a price for each run, and Claude Code does not tell us which model it used.

ALTER TABLE desk.tasks
    ADD COLUMN run_on   text NOT NULL DEFAULT 'api' CHECK (run_on IN ('plan', 'local', 'api')),
    ADD COLUMN began_at timestamptz,
    ALTER COLUMN budget_usd DROP NOT NULL;
ALTER TABLE desk.tasks ALTER COLUMN run_on DROP DEFAULT;

-- One row is now one run. Its rejected answers are listed in `problems`.
ALTER TABLE desk.agent_calls RENAME COLUMN attempt TO attempts;
ALTER TABLE desk.agent_calls DROP CONSTRAINT agent_calls_attempt_check;
ALTER TABLE desk.agent_calls
    ADD CHECK (attempts >= 0),
    ALTER COLUMN model DROP NOT NULL,
    ALTER COLUMN cost_usd DROP NOT NULL,
    ALTER COLUMN turns DROP NOT NULL;
