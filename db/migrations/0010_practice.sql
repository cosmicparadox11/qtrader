-- The practice run with the real broker. Nothing in here is an order the desk trades on.

CREATE SCHEMA practice;

-- Each order that went to the broker's test environment, and what it said.
CREATE TABLE practice.orders (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at        timestamptz NOT NULL,
    kind      text NOT NULL CHECK (kind IN ('limit buy', 'limit sell', 'stop sell', 'change', 'cancel')),
    order_id  bigint UNIQUE REFERENCES trade.orders,  -- the paper order it copies, if any
    accepted  boolean NOT NULL,
    answer    text NOT NULL
);
-- One row per trading day. No amounts from the person's account are kept, only whether it could be read.
CREATE TABLE practice.days (
    day              date PRIMARY KEY,
    good_minutes     integer NOT NULL DEFAULT 0,  -- with fresh live prices
    session_minutes  integer NOT NULL,
    account_read     boolean NOT NULL DEFAULT false,
    problem          text
);
-- Each paper fill in a real stock against what the market did in that minute.
CREATE TABLE practice.fills (
    fill_id  bigint PRIMARY KEY REFERENCES trade.fills,
    at       timestamptz NOT NULL,
    low      numeric(18, 4),
    high     numeric(18, 4),
    volume   bigint,
    verdict  text NOT NULL CHECK (verdict IN ('true', 'outside', 'too big', 'no trades'))
);

GRANT USAGE ON SCHEMA practice TO qtrader_app, qtrader_money;
GRANT SELECT ON ALL TABLES IN SCHEMA practice TO qtrader_app, qtrader_money;
GRANT INSERT ON practice.orders, practice.fills TO qtrader_money;
GRANT INSERT, UPDATE ON practice.days TO qtrader_money;
