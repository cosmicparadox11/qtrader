-- The simulation: pretend money on real prices, with books of its own. No table of the desk refers to it
-- except desk.tasks, which only says which agent runs belong to it.

CREATE SCHEMA sim;

-- Real daily prices of every stock on the list, and of the fund. Kept apart from market.bars, so that the
-- desk's agents and the desk's models never see them.
CREATE TABLE sim.stocks (
    symbol      text PRIMARY KEY,
    name        text NOT NULL,
    sector      text NOT NULL,
    feed_key    text NOT NULL,
    fetched_at  timestamptz,
    problem     text
);
CREATE TABLE sim.bars (
    symbol  text NOT NULL REFERENCES sim.stocks,
    day     date NOT NULL,
    open    numeric(18, 4) NOT NULL CHECK (open > 0),
    high    numeric(18, 4) NOT NULL,
    low     numeric(18, 4) NOT NULL CHECK (low > 0),
    close   numeric(18, 4) NOT NULL CHECK (close > 0),
    volume  bigint NOT NULL CHECK (volume >= 0),
    PRIMARY KEY (symbol, day)
);

CREATE TABLE sim.runs (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    amount      numeric(14, 2) NOT NULL CHECK (amount > 0),
    terms       jsonb NOT NULL,              -- as they were when it started
    symbols     text[] NOT NULL DEFAULT '{}',
    status      text NOT NULL DEFAULT 'preparing' CHECK (status IN ('preparing', 'running', 'stopped')),
    replay_from date,
    live_after  date,                        -- the last close before it began to follow new prices
    through     date,                        -- the last close it has taken in
    doing       text,
    notes       jsonb NOT NULL DEFAULT '[]',
    started_at  timestamptz NOT NULL,
    stopped_at  timestamptz
);
CREATE UNIQUE INDEX one_simulation ON sim.runs ((true)) WHERE status <> 'stopped';

-- 'replay' is the past, played day by day. 'live' is what came after the start.
CREATE TABLE sim.accounts (
    run      bigint NOT NULL REFERENCES sim.runs,
    leg      text NOT NULL CHECK (leg IN ('replay', 'live')),
    account  text NOT NULL,
    state    jsonb NOT NULL,                 -- cash, what is held, what will be bought at the next opening
    beats    numeric(5, 1),                  -- share of the random accounts that ended lower
    PRIMARY KEY (run, leg, account)
);
CREATE TABLE sim.equity (
    run      bigint NOT NULL REFERENCES sim.runs,
    leg      text NOT NULL CHECK (leg IN ('replay', 'live')),
    account  text NOT NULL,
    day      date NOT NULL,
    worth    numeric(14, 2) NOT NULL,
    PRIMARY KEY (run, leg, account, day)
);
CREATE TABLE sim.trades (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run        bigint NOT NULL REFERENCES sim.runs,
    leg        text NOT NULL CHECK (leg IN ('replay', 'live')),
    account    text NOT NULL,
    symbol     text NOT NULL,
    quantity   integer NOT NULL CHECK (quantity > 0),
    bought_on  date NOT NULL,
    paid       numeric(18, 2) NOT NULL,
    sold_on    date NOT NULL,
    sold       numeric(18, 2) NOT NULL,
    charges    numeric(14, 2) NOT NULL,
    net        numeric(14, 2) NOT NULL,      -- after charges
    because    text NOT NULL CHECK (because IN ('stop', 'time', 'chosen')),
    why        text                          -- what the agent said when it bought
);
CREATE INDEX ON sim.trades (run, leg, account, sold_on);

-- A model as it was fitted on that day, from what was known by then.
CREATE TABLE sim.fits (
    run     bigint NOT NULL REFERENCES sim.runs,
    model   text NOT NULL,
    day     date NOT NULL,
    fitted  jsonb NOT NULL,
    usual   double precision NOT NULL,
    PRIMARY KEY (run, model, day)
);
-- Forecasts made after the start, written down before anybody could know the outcome.
CREATE TABLE sim.forecasts (
    run     bigint NOT NULL REFERENCES sim.runs,
    model   text NOT NULL,
    day     date NOT NULL,
    symbol  text NOT NULL,
    value   double precision NOT NULL,
    usual   double precision NOT NULL,
    made_at timestamptz NOT NULL,
    PRIMARY KEY (run, model, day, symbol)
);
-- How the forecasts of one day turned out, added up over all stocks.
CREATE TABLE sim.scores (
    run        bigint NOT NULL REFERENCES sim.runs,
    leg        text NOT NULL CHECK (leg IN ('replay', 'live')),
    model      text NOT NULL,
    day        date NOT NULL,
    forecasts  integer NOT NULL,
    error      double precision NOT NULL,    -- of the model
    simple     double precision NOT NULL,    -- of the simple baseline, on the same forecasts
    picks      integer NOT NULL,             -- stocks it spoke for buying
    won        integer NOT NULL,             -- picks that made money after costs
    picked_net double precision NOT NULL,    -- sum of what the picks made, as a share
    any_net    double precision NOT NULL,    -- the same for every stock
    PRIMARY KEY (run, leg, model, day)
);

CREATE SEQUENCE sim.round_number;
CREATE TABLE sim.rounds (
    id           text PRIMARY KEY CHECK (id ~ '^SIM-[0-9]{4}-[0-9]{4,}$'),
    run          bigint REFERENCES sim.runs,
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    status       text NOT NULL DEFAULT 'choosing' CHECK (status IN ('choosing', 'checking', 'done', 'stopped')),
    day          date,                       -- the close the choice is based on
    page         jsonb,                      -- what code put before the agents
    choice       jsonb,                      -- by the trader, then with what the checker said
    summary      text,
    problem      text,
    created_at   timestamptz NOT NULL,
    finished_at  timestamptz
);
ALTER TABLE desk.tasks ADD COLUMN sim_id text REFERENCES sim.rounds;
CREATE INDEX ON desk.tasks (sim_id, step);

GRANT USAGE ON SCHEMA sim TO qtrader_app, qtrader_money;
GRANT SELECT ON ALL TABLES IN SCHEMA sim TO qtrader_app, qtrader_money;
-- The agents' role may only write their own rounds. Only code behind the person or the watch keeps the books.
GRANT USAGE ON SEQUENCE sim.round_number TO qtrader_app;
GRANT INSERT, UPDATE ON sim.rounds TO qtrader_app;
GRANT INSERT, UPDATE ON sim.stocks, sim.runs, sim.accounts TO qtrader_money;
GRANT INSERT, UPDATE, DELETE ON sim.bars TO qtrader_money;       -- a split changes a stock's whole history
GRANT INSERT ON sim.equity, sim.trades, sim.fits, sim.forecasts, sim.scores TO qtrader_money;
