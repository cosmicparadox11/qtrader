-- The simulation's models learn from more than ten years now. This says from when on a stock's prices were asked for.
ALTER TABLE sim.stocks ADD COLUMN history_from date;
