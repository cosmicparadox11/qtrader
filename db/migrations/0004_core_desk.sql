-- Phase 3: trading cycles, what each agent was shown, and the decisions code made, so that all can be replayed.

CREATE SEQUENCE desk.cycle_number;
CREATE TABLE desk.cycles (
    id           text PRIMARY KEY CHECK (id ~ '^C-[0-9]{4}-[0-9]{4,}$'),
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    slot         text UNIQUE,          -- the scheduled time it belongs to. Empty when a person asked for it
    status       text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'stopped')),
    picks        smallint NOT NULL CHECK (picks > 0),   -- how many stocks may be studied
    report       jsonb,
    started_at   timestamptz NOT NULL,
    finished_at  timestamptz
);

ALTER TABLE desk.tasks
    ADD COLUMN cycle_id text REFERENCES desk.cycles,
    ADD COLUMN step     text;          -- agent:stock:round
CREATE INDEX ON desk.tasks (cycle_id, step);
ALTER TABLE trade.tickets ADD FOREIGN KEY (cycle_id) REFERENCES desk.cycles;

-- Exactly what an agent was shown, stored under its own hash.
CREATE TABLE desk.pages (
    sha256   char(64) PRIMARY KEY,
    name     text NOT NULL,
    content  text NOT NULL,
    at       timestamptz NOT NULL
);
ALTER TABLE desk.agent_calls ADD COLUMN pages jsonb NOT NULL DEFAULT '{}';   -- page name to hash

-- What the code between the agents decided, with everything it decided from.
CREATE TABLE desk.decisions (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id  text NOT NULL REFERENCES desk.cycles,
    symbol    text NOT NULL,
    step      text NOT NULL,
    round     smallint NOT NULL,
    input     jsonb NOT NULL,
    output    jsonb NOT NULL,
    at        timestamptz NOT NULL
);
CREATE INDEX ON desk.decisions (cycle_id);

-- The latest news and company figures of each stock. Written by `qtrader watch`.
CREATE TABLE market.research (
    instrument_id  bigint NOT NULL REFERENCES market.instruments,
    kind           text NOT NULL CHECK (kind IN ('news', 'financials')),
    content        jsonb NOT NULL,
    source         text NOT NULL,
    fetched_at     timestamptz NOT NULL,
    PRIMARY KEY (instrument_id, kind)
);

CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON desk.pages
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON desk.decisions
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();

GRANT SELECT, INSERT, UPDATE ON desk.cycles TO qtrader_app;
GRANT SELECT, INSERT ON desk.pages, desk.decisions TO qtrader_app;
GRANT USAGE ON SEQUENCE desk.cycle_number TO qtrader_app;
GRANT SELECT ON market.research TO qtrader_app;
GRANT INSERT, UPDATE ON market.research TO qtrader_money;

CREATE SCHEMA graph;   -- LangGraph keeps its checkpoints here. Its own setup creates the tables
GRANT USAGE ON SCHEMA graph TO qtrader_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA graph GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO qtrader_app;
