-- Phase 6: prediction models, every attempt at one, and what they forecast.

CREATE SCHEMA models;
CREATE SEQUENCE models.study_number;
CREATE TABLE models.studies (
    id           text PRIMARY KEY CHECK (id ~ '^M-[0-9]{4}-[0-9]{4,}$'),
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    status       text NOT NULL DEFAULT 'proposing' CHECK (status IN (
                     'proposing', 'judging', 'shadow', 'refused', 'nothing', 'stopped')),
    plan         jsonb,
    summary      text,
    problem      text,
    created_at   timestamptz NOT NULL,
    finished_at  timestamptz
);
ALTER TABLE desk.tasks ADD COLUMN study_id text REFERENCES models.studies;
CREATE INDEX ON desk.tasks (study_id, step);

-- Every attempt, the failures above all, because the exam gets harder with each one.
CREATE TABLE models.experiments (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    study_id     text NOT NULL REFERENCES models.studies,
    question     text NOT NULL,
    kind         text NOT NULL,
    features     text[] NOT NULL,
    data_sha256  char(64) NOT NULL,
    made_up      boolean NOT NULL,
    result       jsonb NOT NULL,
    passed       boolean NOT NULL,
    at           timestamptz NOT NULL
);

CREATE TABLE models.versions (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    experiment_id  bigint NOT NULL UNIQUE REFERENCES models.experiments,
    question       text NOT NULL,
    kind           text NOT NULL,
    features       text[] NOT NULL,
    fitted         jsonb NOT NULL,
    status         text NOT NULL DEFAULT 'shadow' CHECK (status IN ('shadow', 'active', 'retired')),
    shadow_from    date NOT NULL,
    active_from    date,
    retired_on     date,
    why            text,
    CHECK ((status = 'retired') = (retired_on IS NOT NULL))
);
CREATE UNIQUE INDEX one_active_model ON models.versions (question) WHERE status = 'active';

CREATE TABLE models.forecasts (
    version_id     bigint NOT NULL REFERENCES models.versions,
    instrument_id  bigint NOT NULL REFERENCES market.instruments,
    day            date NOT NULL,            -- made after the close of this day
    value          double precision NOT NULL,
    usual          double precision NOT NULL,   -- what the simple baseline says
    outcome        double precision,
    result         double precision,            -- what the trade made after costs, for a chance
    at             timestamptz NOT NULL,
    scored_at      timestamptz,
    PRIMARY KEY (version_id, instrument_id, day)
);

CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON models.experiments
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();

GRANT USAGE ON SCHEMA models TO qtrader_app;
GRANT USAGE ON SEQUENCE models.study_number TO qtrader_app;
GRANT SELECT, INSERT, UPDATE ON models.studies TO qtrader_app;
GRANT SELECT, INSERT ON models.experiments, models.versions, models.forecasts TO qtrader_app;
GRANT UPDATE (status, active_from, retired_on, why) ON models.versions TO qtrader_app;
GRANT UPDATE (outcome, result, scored_at) ON models.forecasts TO qtrader_app;
