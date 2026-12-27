-- The forward test. Its terms are written once, when the person starts it.

CREATE SCHEMA forward;

CREATE TABLE forward.tests (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at     timestamptz NOT NULL,
    stopped_at     timestamptz,
    terms          jsonb NOT NULL,
    equity         numeric(18, 2) NOT NULL,
    fund_key       text NOT NULL
);
CREATE UNIQUE INDEX one_at_a_time ON forward.tests ((true)) WHERE stopped_at IS NULL;
CREATE TABLE forward.fund (
    key    text NOT NULL,
    day    date NOT NULL,
    close  numeric(18, 4) NOT NULL CHECK (close > 0),
    PRIMARY KEY (key, day)
);

-- During the test the agents see the models' forecasts in about half of the cycles, chosen by the cycle's
-- number and not by anyone. NULL when no test ran or no model was in use, so there was nothing to hide.
ALTER TABLE desk.cycles ADD COLUMN with_models boolean;

GRANT USAGE ON SCHEMA forward TO qtrader_app, qtrader_money;
GRANT SELECT ON ALL TABLES IN SCHEMA forward TO qtrader_app, qtrader_money;
GRANT INSERT ON forward.tests, forward.fund TO qtrader_money;
GRANT UPDATE (stopped_at) ON forward.tests TO qtrader_money;
GRANT UPDATE (close) ON forward.fund TO qtrader_money;
