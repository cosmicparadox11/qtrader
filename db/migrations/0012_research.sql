-- The market scan, the options the research team presents, and the stock the person asks to have studied.

CREATE SCHEMA research;
CREATE TABLE research.stocks (
    symbol     text PRIMARY KEY,
    name       text NOT NULL,
    sector     text NOT NULL,
    feed_key   text NOT NULL,
    listed_at  timestamptz NOT NULL     -- when the list was read that it was last on
);
-- What code worked out for one stock from its prices up to `day`, or why it could not.
CREATE TABLE research.readings (
    symbol   text NOT NULL,
    day      date NOT NULL,
    figures  jsonb,
    problem  text,
    sha256   text,                      -- of the prices it was worked out from
    PRIMARY KEY (symbol, day),
    CHECK ((figures IS NULL) <> (problem IS NULL))
);

CREATE SEQUENCE research.round_number;
CREATE TABLE research.rounds (
    id           text PRIMARY KEY CHECK (id ~ '^R-[0-9]{4}-[0-9]{4,}$'),
    run_on       text NOT NULL CHECK (run_on IN ('plan', 'local', 'api')),
    status       text NOT NULL DEFAULT 'scouting' CHECK (status IN ('scouting', 'doubting', 'done', 'stopped')),
    day          date,                  -- the last close the options are based on
    page         jsonb,                 -- what code put before the agents
    options      jsonb,                 -- by the scout, then with what the critic said
    summary      text,
    problem      text,
    created_at   timestamptz NOT NULL,
    finished_at  timestamptz
);
ALTER TABLE desk.tasks ADD COLUMN research_id text REFERENCES research.rounds;
CREATE INDEX ON desk.tasks (research_id, step);

-- A stock on the list that the person wants studied. The watch fetches its prices, news and figures.
CREATE TABLE research.wanted (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    symbol    text NOT NULL REFERENCES research.stocks,
    asked_at  timestamptz NOT NULL,
    done_at   timestamptz,
    problem   text
);
CREATE UNIQUE INDEX one_request ON research.wanted (symbol) WHERE done_at IS NULL;

-- The stock the person chose for this cycle. Then the CEO is not asked.
ALTER TABLE desk.cycles ADD COLUMN wanted text;

GRANT USAGE ON SCHEMA research TO qtrader_app, qtrader_money;
GRANT USAGE ON SEQUENCE research.round_number TO qtrader_app;
GRANT SELECT ON ALL TABLES IN SCHEMA research TO qtrader_app, qtrader_money;
GRANT INSERT, UPDATE ON research.rounds TO qtrader_app;
GRANT INSERT (symbol, asked_at) ON research.wanted TO qtrader_app;
GRANT INSERT, UPDATE ON research.stocks, research.readings TO qtrader_money;
GRANT UPDATE (done_at, problem) ON research.wanted TO qtrader_money;
