-- Trades outside the home market. The books stay in one currency, and each fill keeps the rate it used.

CREATE TABLE trade.books (
    only_one  boolean PRIMARY KEY DEFAULT true CHECK (only_one),
    currency  char(3) NOT NULL
);
INSERT INTO trade.books (currency) SELECT 'INR' WHERE EXISTS (SELECT 1 FROM trade.cash);

-- What one unit of a currency is worth in the desk's own, by the latest rate stored. NULL if none is known.
CREATE FUNCTION trade.rate(wanted text) RETURNS numeric LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN wanted = b.currency THEN 1 ELSE (
        SELECT m.value FROM market.macro m
        WHERE m.series = lower(wanted || '_' || b.currency) ORDER BY m.day DESC LIMIT 1) END
    FROM trade.books b
$$;

-- Everything booked so far was in the desk's own currency, so its rate is 1. From now on it must be given.
ALTER TABLE trade.fills ADD COLUMN rate numeric(18, 6) NOT NULL DEFAULT 1 CHECK (rate > 0);
ALTER TABLE paper.fills ADD COLUMN rate numeric(18, 6) NOT NULL DEFAULT 1 CHECK (rate > 0);
ALTER TABLE trade.fills ALTER COLUMN rate DROP DEFAULT;
ALTER TABLE paper.fills ALTER COLUMN rate DROP DEFAULT;

-- `average_price` is in the stock's currency. `result` and `average_cost` are in the desk's own.
CREATE OR REPLACE VIEW trade.positions AS
SELECT t.id AS ticket_id, t.instrument_id,
       COALESCE(sum(CASE o.side WHEN 'buy' THEN f.quantity ELSE -f.quantity END), 0)::integer AS quantity,
       COALESCE(sum(f.quantity * f.price) FILTER (WHERE o.side = 'buy')
                / NULLIF(sum(f.quantity) FILTER (WHERE o.side = 'buy'), 0), 0) AS average_price,
       COALESCE(sum((CASE o.side WHEN 'buy' THEN -1 ELSE 1 END * f.quantity * f.price - f.charges) * f.rate), 0)
           AS result,
       min(f.at) FILTER (WHERE o.side = 'buy') AS bought_at,
       COALESCE(sum(f.quantity * f.price * f.rate) FILTER (WHERE o.side = 'buy')
                / NULLIF(sum(f.quantity) FILTER (WHERE o.side = 'buy'), 0), 0) AS average_cost
FROM trade.tickets t
LEFT JOIN trade.orders o ON o.ticket_id = t.id
LEFT JOIN trade.fills f ON f.order_id = o.id
GROUP BY t.id;

-- Not every exchange sets daily price limits. Whether one must be there is a rule of the market.
ALTER TABLE market.quotes ALTER COLUMN band_low DROP NOT NULL;
ALTER TABLE market.quotes ALTER COLUMN band_high DROP NOT NULL;

GRANT SELECT ON trade.books TO qtrader_app;
GRANT INSERT ON trade.books TO qtrader_money;
