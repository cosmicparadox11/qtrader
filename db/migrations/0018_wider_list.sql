-- One more account of the simulation: the blend, choosing among the most traded of all main-board companies.
-- The run keeps the terms it started with. What this account needs of its own is kept here.
CREATE TABLE sim.wider (
    run        bigint PRIMARY KEY REFERENCES sim.runs,
    terms      jsonb NOT NULL,          -- as they were when it joined
    symbols    text[] NOT NULL,         -- every company it knows of
    through    date NOT NULL,           -- the last close it has taken in
    asked_on   date NOT NULL,           -- when the model last put the companies in order
    choice     text[] NOT NULL,         -- the best of them then, the best first
    added_at   timestamptz NOT NULL
);
GRANT SELECT ON sim.wider TO qtrader_app, qtrader_money;
GRANT INSERT, UPDATE ON sim.wider TO qtrader_money;
