-- Company results with the moment they were first seen here. The feed gives a period, such as Mar 2026, and
-- never says when a result came out. Whoever learns from these may use a figure only from seen_at on.

CREATE TABLE research.result_checks (
    isin         text PRIMARY KEY CHECK (isin ~ '^[A-Z0-9]{12}$'),
    symbol       text NOT NULL,
    tried_at     timestamptz NOT NULL,
    answered_at  timestamptz,                -- the last time the feed answered for this company
    problem      text
);

-- Rows are only ever added. A corrected figure is a new row, and what was known before it stays.
CREATE TABLE research.results (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    isin         text NOT NULL REFERENCES research.result_checks,
    basis        text NOT NULL CHECK (basis IN ('consolidated', 'standalone')),
    period_end   date NOT NULL,              -- the last day of the quarter
    category     text NOT NULL,
    crore        numeric(20, 4) NOT NULL,    -- rupees, in crore
    -- there: on the first look, so nobody here knows since when. new: a quarter later than all seen before.
    -- filled: a figure that was missing from an earlier look. corrected: another figure for a quarter that was known.
    what         text NOT NULL CHECK (what IN ('there', 'new', 'filled', 'corrected')),
    not_seen_at  timestamptz,                -- the last look without it, so it came out after this
    seen_at      timestamptz NOT NULL,
    CHECK ((what = 'there') = (not_seen_at IS NULL)),
    CHECK (not_seen_at < seen_at),
    UNIQUE (isin, basis, period_end, category, seen_at)
);

GRANT SELECT ON research.result_checks, research.results TO qtrader_money;
-- The pages and the agents may count, and never read a figure: Upstox does not allow showing it to others.
GRANT SELECT ON research.result_checks TO qtrader_app;
GRANT SELECT (id, isin, basis, period_end, category, what, not_seen_at, seen_at)
    ON research.results TO qtrader_app;
GRANT INSERT, UPDATE ON research.result_checks TO qtrader_money;
GRANT INSERT ON research.results TO qtrader_money;
