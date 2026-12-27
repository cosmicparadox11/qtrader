-- Every trading morning the watch compares our market rules with what the broker publishes.
-- Rows are only added. No order for a real stock goes out on a day without a check.
CREATE TABLE market.rule_checks (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    market      text NOT NULL,
    checked_at  timestamptz NOT NULL,
    source      text NOT NULL,
    today       text,                         -- why nothing may be bought on the day of the check. Empty: fine
    notes       jsonb NOT NULL DEFAULT '[]',  -- differences on later days, for a person to look at
    stocks      jsonb NOT NULL DEFAULT '{}'   -- each stock that was compared, to what is wrong with it or null
);
CREATE INDEX ON market.rule_checks (market, checked_at);
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON market.rule_checks
    FOR EACH STATEMENT EXECUTE FUNCTION audit.refuse_change();
GRANT SELECT ON market.rule_checks TO qtrader_app, qtrader_money;
GRANT INSERT ON market.rule_checks TO qtrader_money;
