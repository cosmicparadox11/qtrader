-- Phase 1: the tables the harness and the first agent use. Later phases add their own.
-- Works on PostgreSQL 16 (bundled, for development) and 17 (Docker).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA market;
CREATE SCHEMA desk;
CREATE SCHEMA audit;

-- Prices are NUMERIC, never floating point. Every instrument carries its own currency.
CREATE TABLE market.instruments (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    market              text NOT NULL,
    symbol              text NOT NULL CHECK (symbol ~ '^[A-Z0-9][A-Z0-9&._-]{0,31}$'),
    name                text NOT NULL,
    isin                text CHECK (isin ~ '^[A-Z]{2}[A-Z0-9]{9}[0-9]$'),
    series              text,
    currency            char(3) NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    tick_size           numeric(12, 4) CHECK (tick_size > 0),
    price_band_pct      numeric(5, 2) CHECK (price_band_pct > 0),
    in_closing_auction  boolean NOT NULL DEFAULT false,
    lot_size            integer NOT NULL DEFAULT 1 CHECK (lot_size > 0),
    is_synthetic        boolean NOT NULL DEFAULT false,
    updated_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (market, symbol)
);

CREATE TABLE market.bars (
    instrument_id  bigint NOT NULL REFERENCES market.instruments,
    interval       text NOT NULL CHECK (interval IN ('1d')),
    trading_date   date NOT NULL,
    closed_at      timestamptz NOT NULL,
    open           numeric(18, 4) NOT NULL CHECK (open > 0),
    high           numeric(18, 4) NOT NULL,
    low            numeric(18, 4) NOT NULL CHECK (low > 0),
    close          numeric(18, 4) NOT NULL CHECK (close > 0),
    volume         bigint NOT NULL CHECK (volume >= 0),
    source         text NOT NULL,
    fetched_at     timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (instrument_id, interval, trading_date),
    CHECK (high >= GREATEST(open, close, low)),
    CHECK (low <= LEAST(open, close, high))
);

CREATE TABLE desk.tasks (
    id             text PRIMARY KEY CHECK (id ~ '^T-[0-9]{4}-[0-9]{4,}$'),
    role           text NOT NULL,
    send_to        text NOT NULL,
    instrument_id  bigint REFERENCES market.instruments,
    instructions   text NOT NULL,
    status         text NOT NULL DEFAULT 'queued'
                   CHECK (status IN ('queued', 'running', 'ready', 'blocked', 'needs_decision')),
    problem        text,
    budget_usd     numeric(12, 6) NOT NULL CHECK (budget_usd > 0),
    created_at     timestamptz NOT NULL DEFAULT now(),
    finished_at    timestamptz
);
CREATE SEQUENCE desk.task_number;

-- One row per attempt, with everything needed to replay it.
CREATE TABLE desk.agent_calls (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id        text NOT NULL REFERENCES desk.tasks,
    role           text NOT NULL,
    attempt        smallint NOT NULL CHECK (attempt >= 1),
    model          text NOT NULL,
    system_sha256  char(64) NOT NULL,
    system_prompt  text NOT NULL,
    prompt         text NOT NULL,
    tool_calls     jsonb NOT NULL DEFAULT '[]',
    output         jsonb,
    outcome        text NOT NULL,
    problems       jsonb NOT NULL DEFAULT '[]',
    cost_usd       numeric(12, 6) NOT NULL CHECK (cost_usd >= 0),
    turns          integer NOT NULL,
    session_id     text,
    started_at     timestamptz NOT NULL,
    finished_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON desk.agent_calls (finished_at);

CREATE TABLE desk.handoffs (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id        text NOT NULL REFERENCES desk.tasks,
    from_role      text NOT NULL,
    to_role        text NOT NULL,
    status         text NOT NULL CHECK (status IN ('ready', 'blocked', 'needs_decision')),
    path           text NOT NULL,
    sha256         char(64) NOT NULL,
    output_path    text,
    output_sha256  char(64),
    as_of          timestamptz NOT NULL,
    expires_at     timestamptz NOT NULL CHECK (expires_at > as_of),
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (task_id, from_role),
    CHECK (status = 'blocked' OR (output_path IS NOT NULL AND output_sha256 IS NOT NULL))
);

-- The audit trail can only grow. Each row's hash covers the row before it.
CREATE TABLE audit.events (
    id         bigint PRIMARY KEY,
    at         timestamptz NOT NULL,
    actor      text NOT NULL,
    kind       text NOT NULL,
    payload    jsonb NOT NULL,
    prev_hash  char(64) NOT NULL,
    hash       char(64) NOT NULL UNIQUE
);

CREATE FUNCTION audit.row_hash(id bigint, at timestamptz, actor text, kind text, payload jsonb, prev text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT encode(sha256(convert_to(
        jsonb_build_array(id, extract(epoch FROM at), actor, kind, payload, prev)::text, 'UTF8')), 'hex')
$$;

CREATE FUNCTION audit.record(p_actor text, p_kind text, p_payload jsonb)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
DECLARE
    last_id    bigint;
    last_hash  text;
    event_time timestamptz := clock_timestamp();
BEGIN
    PERFORM pg_advisory_xact_lock(7300001);   -- one writer at a time keeps the chain in order
    SELECT e.id, e.hash INTO last_id, last_hash FROM audit.events e ORDER BY e.id DESC LIMIT 1;
    last_id := COALESCE(last_id, 0) + 1;
    last_hash := COALESCE(last_hash, repeat('0', 64));
    INSERT INTO audit.events VALUES (last_id, event_time, p_actor, p_kind, p_payload, last_hash,
        audit.row_hash(last_id, event_time, p_actor, p_kind, p_payload, last_hash));
    RETURN last_id;
END $$;

-- The first event that does not fit the chain, or NULL when the trail is intact.
CREATE FUNCTION audit.first_broken() RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT min(id) FROM (
        SELECT id, prev_hash, hash,
               COALESCE(lag(hash) OVER w, repeat('0', 64)) AS expected_prev,
               COALESCE(lag(id) OVER w, 0) + 1 AS expected_id,
               audit.row_hash(id, at, actor, kind, payload, prev_hash) AS expected_hash
        FROM audit.events WINDOW w AS (ORDER BY id)
    ) e
    WHERE prev_hash <> expected_prev OR hash <> expected_hash OR id <> expected_id
$$;

CREATE FUNCTION audit.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '%.% can only be added to', TG_TABLE_SCHEMA, TG_TABLE_NAME;
END $$;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit.events
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON desk.agent_calls
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();

-- The desk works as this role. It cannot change tables, switch off triggers or write audit rows directly.
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'qtrader_app') THEN
        CREATE ROLE qtrader_app NOLOGIN;
    END IF;
END $$;
GRANT USAGE ON SCHEMA market, desk, audit TO qtrader_app;
GRANT SELECT, INSERT, UPDATE ON market.instruments, market.bars, desk.tasks TO qtrader_app;
GRANT SELECT, INSERT ON desk.agent_calls, desk.handoffs TO qtrader_app;
GRANT SELECT ON audit.events TO qtrader_app;
GRANT USAGE ON SEQUENCE desk.task_number TO qtrader_app;
REVOKE EXECUTE ON FUNCTION audit.record(text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION audit.record(text, text, jsonb) TO qtrader_app;
