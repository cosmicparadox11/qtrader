-- Phase 5: the economy, incidents, and what the desk learns from its closed trades.

ALTER TABLE desk.cycles ADD COLUMN flow smallint NOT NULL DEFAULT 1;   -- which order of work the cycle followed

-- Interest rates and exchange rates, by day. Written by `qtrader watch`.
CREATE TABLE market.macro (
    series      text NOT NULL,
    day         date NOT NULL,
    value       numeric(18, 6) NOT NULL,
    source      text NOT NULL,
    fetched_at  timestamptz NOT NULL,
    PRIMARY KEY (series, day)
);

-- Opened by the sentinel together with a halt. `facts` is what both sets of books said at that moment.
CREATE TABLE ops.incidents (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    halt_id       bigint NOT NULL UNIQUE REFERENCES risk.halts,
    opened_at     timestamptz NOT NULL,
    facts         jsonb NOT NULL,
    cause         text,
    explanation   text,
    task_id       text REFERENCES desk.tasks,
    explained_at  timestamptz,
    CHECK ((cause IS NULL) = (explained_at IS NULL))
);

CREATE SCHEMA memory;
CREATE TABLE memory.reviews (
    ticket_id  bigint PRIMARY KEY REFERENCES trade.tickets,
    task_id    text NOT NULL REFERENCES desk.tasks,
    summary    text NOT NULL,
    at         timestamptz NOT NULL
);
CREATE TABLE memory.lessons (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    text     text NOT NULL CHECK (length(text) <= 300),
    roles    text[] NOT NULL CHECK (cardinality(roles) > 0),
    task_id  text NOT NULL REFERENCES desk.tasks,
    at       timestamptz NOT NULL
);
-- One closed trade speaks once for or against a lesson. Code counts these. No agent can switch a lesson on.
CREATE TABLE memory.evidence (
    lesson_id  bigint NOT NULL REFERENCES memory.lessons,
    ticket_id  bigint NOT NULL REFERENCES trade.tickets,
    effect     text NOT NULL CHECK (effect IN ('supports', 'contradicts')),
    task_id    text NOT NULL REFERENCES desk.tasks,
    at         timestamptz NOT NULL,
    PRIMARY KEY (lesson_id, ticket_id)
);

CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON memory.reviews
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON memory.lessons
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON memory.evidence
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();

GRANT USAGE ON SCHEMA memory TO qtrader_app;
GRANT SELECT, INSERT ON memory.reviews, memory.lessons, memory.evidence TO qtrader_app;
GRANT SELECT ON market.macro, ops.incidents TO qtrader_app;
GRANT UPDATE (cause, explanation, task_id, explained_at) ON ops.incidents TO qtrader_app;
GRANT INSERT, UPDATE ON market.macro TO qtrader_money;
GRANT INSERT ON ops.incidents TO qtrader_money;
