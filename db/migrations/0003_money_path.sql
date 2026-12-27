-- Phase 2: limits, approvals, orders, the paper broker and the ledger.

ALTER TABLE market.instruments
    ADD COLUMN sector   text,
    ADD COLUMN feed_key text;   -- the price feed's own name for the stock

-- The latest price of each stock. Written by `qtrader watch`.
CREATE TABLE market.quotes (
    instrument_id   bigint PRIMARY KEY REFERENCES market.instruments,
    bid             numeric(18, 4) NOT NULL CHECK (bid > 0),
    ask             numeric(18, 4) NOT NULL CHECK (ask >= bid),
    last            numeric(18, 4) NOT NULL CHECK (last > 0),
    previous_close  numeric(18, 4) NOT NULL CHECK (previous_close > 0),
    band_low        numeric(18, 4) NOT NULL,
    band_high       numeric(18, 4) NOT NULL CHECK (band_high > band_low),
    at              timestamptz NOT NULL,
    source          text NOT NULL
);

CREATE SCHEMA risk;
CREATE TABLE risk.halts (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind      text NOT NULL CHECK (kind IN ('daily_loss', 'drawdown', 'mismatch')),
    reason    text NOT NULL,
    began_at  timestamptz NOT NULL,
    ends_at   timestamptz,      -- empty means until a person ends it
    ended_by  text
);

CREATE SCHEMA trade;
-- One trade idea that passed every check: the entry and the exits that were approved with it.
CREATE TABLE trade.tickets (
    id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    cycle_id         text,
    instrument_id    bigint NOT NULL REFERENCES market.instruments,
    quantity         integer NOT NULL CHECK (quantity > 0),
    entry            numeric(18, 4) NOT NULL,
    stop             numeric(18, 4) NOT NULL CHECK (stop > 0),
    target           numeric(18, 4) NOT NULL,
    sessions         smallint NOT NULL CHECK (sessions > 0),
    reference_price  numeric(18, 4) NOT NULL CHECK (reference_price > 0),
    status           text NOT NULL CHECK (status IN
                     ('waiting_person', 'approved', 'open', 'closed', 'expired', 'refused', 'cancelled')),
    approved_by      text CHECK (approved_by IN ('mandate', 'person')),
    problem          text,
    signature        char(64),
    created_at       timestamptz NOT NULL,
    expires_at       timestamptz NOT NULL,
    close_requested  boolean NOT NULL DEFAULT false,   -- the person asked to sell it now
    CHECK (stop < entry AND entry < target),
    CHECK (status IN ('waiting_person', 'refused', 'expired') OR (approved_by IS NOT NULL AND signature IS NOT NULL))
);
-- One live trade per stock, so it is always clear which stop guards which shares.
CREATE UNIQUE INDEX one_live_ticket ON trade.tickets (instrument_id)
    WHERE status IN ('waiting_person', 'approved', 'open');

CREATE TABLE trade.orders (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ticket_id    bigint NOT NULL REFERENCES trade.tickets,
    client_id    text NOT NULL UNIQUE,
    side         text NOT NULL CHECK (side IN ('buy', 'sell')),
    purpose      text NOT NULL CHECK (purpose IN ('entry', 'stop', 'target', 'time', 'person')),
    quantity     integer NOT NULL CHECK (quantity > 0),
    limit_price  numeric(18, 4) NOT NULL CHECK (limit_price > 0),
    send_after   timestamptz NOT NULL,
    expires_at   timestamptz NOT NULL,
    token        char(64) NOT NULL,
    status       text NOT NULL DEFAULT 'ready' CHECK (status IN
                 ('ready', 'sending', 'open', 'filled', 'cancelled', 'expired', 'refused')),
    broker_id    text,
    problem      text,
    created_at   timestamptz NOT NULL,
    sent_at      timestamptz,
    CHECK ((side = 'buy') = (purpose = 'entry'))
);
CREATE INDEX ON trade.orders (ticket_id);

CREATE TABLE trade.fills (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id        bigint NOT NULL REFERENCES trade.orders,
    broker_fill_id  text NOT NULL UNIQUE,
    quantity        integer NOT NULL CHECK (quantity > 0),
    price           numeric(18, 4) NOT NULL CHECK (price > 0),
    charges         numeric(18, 2) NOT NULL CHECK (charges >= 0),
    at              timestamptz NOT NULL
);

-- Every movement of money, in rupees. The balance is the sum of this table and is stored nowhere else.
CREATE TABLE trade.cash (
    id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at       timestamptz NOT NULL,
    kind     text NOT NULL CHECK (kind IN ('start', 'trade', 'charges')),
    amount   numeric(18, 2) NOT NULL,
    fill_id  bigint REFERENCES trade.fills,
    UNIQUE (fill_id, kind)
);

CREATE TABLE trade.equity (
    at      timestamptz PRIMARY KEY,
    cash    numeric(18, 2) NOT NULL,
    equity  numeric(18, 2) NOT NULL
);

-- What each ticket bought and sold.
CREATE VIEW trade.positions AS
SELECT t.id AS ticket_id, t.instrument_id,
       COALESCE(sum(CASE o.side WHEN 'buy' THEN f.quantity ELSE -f.quantity END), 0)::integer AS quantity,
       COALESCE(sum(f.quantity * f.price) FILTER (WHERE o.side = 'buy')
                / NULLIF(sum(f.quantity) FILTER (WHERE o.side = 'buy'), 0), 0) AS average_price,
       COALESCE(sum(CASE o.side WHEN 'buy' THEN -1 ELSE 1 END * f.quantity * f.price - f.charges), 0) AS result,
       min(f.at) FILTER (WHERE o.side = 'buy') AS bought_at
FROM trade.tickets t
LEFT JOIN trade.orders o ON o.ticket_id = t.id
LEFT JOIN trade.fills f ON f.order_id = o.id
GROUP BY t.id;

-- The paper broker's own books. It is treated as a separate company: the ledger above only learns what
-- happened by asking it, exactly as it would ask a real broker.
CREATE SCHEMA paper;
CREATE TABLE paper.orders (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    client_id    text NOT NULL UNIQUE,
    market       text NOT NULL,
    symbol       text NOT NULL,
    side         text NOT NULL CHECK (side IN ('buy', 'sell')),
    quantity     integer NOT NULL CHECK (quantity > 0),
    limit_price  numeric(18, 4) NOT NULL,
    status       text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'filled', 'cancelled')),
    at           timestamptz NOT NULL
);
CREATE TABLE paper.fills (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id  bigint NOT NULL REFERENCES paper.orders,
    quantity  integer NOT NULL,
    price     numeric(18, 4) NOT NULL,
    charges   numeric(18, 2) NOT NULL,
    at        timestamptz NOT NULL
);

CREATE SCHEMA ops;
CREATE TABLE ops.heartbeats (name text PRIMARY KEY, at timestamptz NOT NULL);

CREATE FUNCTION trade.refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '%.% can only be added to', TG_TABLE_SCHEMA, TG_TABLE_NAME;
END $$;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON trade.fills
    FOR EACH STATEMENT EXECUTE FUNCTION trade.refuse_change();
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON trade.cash
    FOR EACH STATEMENT EXECUTE FUNCTION trade.refuse_change();

-- Two separate roles. The desk's tools, which agents talk to, run as qtrader_app: they can propose tickets and
-- queue orders, but cannot send one, record a fill or touch the broker. Only `qtrader watch` runs as qtrader_money.
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'qtrader_money') THEN
        CREATE ROLE qtrader_money NOLOGIN;
    END IF;
END $$;
GRANT qtrader_app TO qtrader_money;
GRANT USAGE ON SCHEMA risk, trade, ops TO qtrader_app;
GRANT SELECT ON market.quotes, risk.halts, trade.tickets, trade.orders, trade.fills, trade.cash, trade.equity,
    trade.positions, ops.heartbeats TO qtrader_app;
GRANT INSERT ON trade.tickets, trade.orders TO qtrader_app;
GRANT UPDATE (status, approved_by, signature, problem, expires_at) ON trade.tickets TO qtrader_app;

GRANT USAGE ON SCHEMA paper TO qtrader_money;
GRANT SELECT, INSERT, UPDATE ON market.quotes, risk.halts, ops.heartbeats, paper.orders TO qtrader_money;
GRANT UPDATE ON trade.tickets, trade.orders TO qtrader_money;
GRANT INSERT ON trade.fills, trade.cash, trade.equity TO qtrader_money;
GRANT SELECT, INSERT ON paper.fills TO qtrader_money;
