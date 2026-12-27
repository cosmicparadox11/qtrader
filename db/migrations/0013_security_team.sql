-- The security team: a review of every change before the tech lead's, and audits of the whole desk.

ALTER TABLE ops.changes DROP CONSTRAINT changes_status_check;
ALTER TABLE ops.changes ADD CONSTRAINT changes_status_check CHECK (status IN (
    'planning', 'building', 'testing', 'securing', 'reviewing',
    'waiting_close', 'waiting_person', 'released', 'rolled_back', 'refused', 'stopped'));

CREATE SEQUENCE ops.audit_number;
CREATE TABLE ops.audits (
    id           text PRIMARY KEY CHECK (id ~ '^S-[0-9]{4}-[0-9]{4,}$'),
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    status       text NOT NULL DEFAULT 'looking' CHECK (status IN ('looking', 'proving', 'done', 'stopped')),
    checks       jsonb,                 -- what code checked, before any agent ran
    files_read   jsonb NOT NULL DEFAULT '[]',
    findings     jsonb,                 -- by the auditor, then with what the engineer said
    summary      text,
    problem      text,
    created_at   timestamptz NOT NULL,
    finished_at  timestamptz
);
ALTER TABLE desk.tasks ADD COLUMN audit_id text REFERENCES ops.audits;
CREATE INDEX ON desk.tasks (audit_id, step);

GRANT USAGE ON SEQUENCE ops.audit_number TO qtrader_app;
GRANT SELECT, INSERT, UPDATE ON ops.audits TO qtrader_app;
