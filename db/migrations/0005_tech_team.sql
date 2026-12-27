-- Phase 4: changes to the desk's own code and pages, made by the tech team and released by code or a person.

CREATE SEQUENCE ops.change_number;
CREATE TABLE ops.changes (
    id           text PRIMARY KEY CHECK (id ~ '^CH-[0-9]{4}-[0-9]{4,}$'),
    request      text NOT NULL,          -- the person's own words
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    status       text NOT NULL DEFAULT 'planning' CHECK (status IN (
                     'planning', 'building', 'testing', 'reviewing',   -- agents are working on it
                     'waiting_close',    -- passed both reviews, goes out once the market is shut
                     'waiting_person',   -- passed both reviews, and only a person may release it
                     'released', 'rolled_back', 'refused', 'stopped')),
    round        smallint NOT NULL DEFAULT 1 CHECK (round BETWEEN 1 AND 3),
    plan         jsonb,                  -- the parts, and how to tell that it is done
    feedback     jsonb NOT NULL DEFAULT '[]',
    summary      text,
    problem      text,
    created_at   timestamptz NOT NULL,
    reviewed_at  timestamptz,
    released_at  timestamptz,
    released_by  text CHECK (released_by IN ('team', 'person')),
    finished_at  timestamptz,
    CHECK (status NOT IN ('released', 'rolled_back') OR (released_by IS NOT NULL AND released_at IS NOT NULL))
);

-- The working copy. Nothing in here touches the real files until the change is released.
CREATE TABLE ops.change_files (
    change_id  text NOT NULL REFERENCES ops.changes,
    path       text NOT NULL,
    before     text,                     -- empty: the file is new
    after      text,                     -- empty: the file is deleted
    PRIMARY KEY (change_id, path)
);

ALTER TABLE desk.tasks ADD COLUMN change_id text REFERENCES ops.changes;
CREATE INDEX ON desk.tasks (change_id, step);

GRANT SELECT, INSERT, UPDATE ON ops.changes TO qtrader_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ops.change_files TO qtrader_app;
GRANT USAGE ON SEQUENCE ops.change_number TO qtrader_app;
