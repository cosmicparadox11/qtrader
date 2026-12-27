-- A second look at the trades the desk holds. It holds advice and nothing else: only the person sells early.
CREATE SEQUENCE desk.look_number;
CREATE TABLE desk.second_looks (
    id           text PRIMARY KEY CHECK (id ~ '^L-[0-9]{4}-[0-9]{4,}$'),
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    status       text NOT NULL DEFAULT 'looking' CHECK (status IN ('looking', 'done', 'stopped')),
    page         jsonb,                 -- what code found, and put before the agent
    advice       jsonb,                 -- what the agent says about each trade
    summary      text,
    problem      text,
    created_at   timestamptz NOT NULL,
    finished_at  timestamptz
);
ALTER TABLE desk.tasks ADD COLUMN look_id text REFERENCES desk.second_looks;
CREATE INDEX ON desk.tasks (look_id, step);

GRANT USAGE ON SEQUENCE desk.look_number TO qtrader_app;
GRANT SELECT, INSERT, UPDATE ON desk.second_looks TO qtrader_app;
GRANT SELECT ON desk.second_looks TO qtrader_money;
