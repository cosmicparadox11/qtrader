"""The forward test: does the desk do better than holding a Nifty 50 fund, and do its models help?

Only the person starts and stops it. Everything is worked out from the books by code, after costs. A result
here says how it went. Whether to use real money remains the person's decision.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.harness.settings import ForwardTest, load_forward_test, load_settings, load_watchlist
from qtrader.markets import load_market
from qtrader.trading import ledger
from qtrader.trading.orders import money

FUND_MARKET = "IN_NSE"


class CannotStart(ValueError):
    """Something that would make the test's result worthless."""


def running(connection: psycopg.Connection) -> dict[str, Any] | None:
    return connection.execute("SELECT * FROM forward.tests WHERE stopped_at IS NULL").fetchone()


def shows_models(connection: psycopg.Connection, cycle_id: str) -> bool | None:
    """Whether the agents of this cycle see forecasts. The choice looks random and nobody can steer it."""
    in_use = connection.execute("SELECT 1 FROM models.versions WHERE status = 'active' LIMIT 1").fetchone()
    if not in_use or not running(connection):
        return None
    return hashlib.sha256(cycle_id.encode()).digest()[0] % 2 == 0


# --- starting and stopping --------------------------------------------------------


def start(feed: Upstox | None, config: Path, now: datetime) -> dict[str, Any]:
    terms, watchlist = load_forward_test(config), load_watchlist(config)
    symbols = [s for names in watchlist.values() for s in names]
    with money() as connection:
        if running(connection):
            raise CannotStart("a forward test is running already")
        made_up = connection.execute(
            "SELECT symbol FROM market.instruments i WHERE is_synthetic AND (symbol = ANY(%s) OR EXISTS "
            "(SELECT 1 FROM trade.tickets t WHERE t.instrument_id = i.id AND t.status IN "
            " ('waiting_person', 'approved', 'open'))) ORDER BY symbol",
            (symbols,),
        ).fetchall()
        if made_up:
            names = ", ".join(r["symbol"] for r in made_up)
            raise CannotStart(f"made-up stocks prove nothing. Take {names} off the watchlist and sell them")
        if not symbols:
            raise CannotStart("the watchlist is empty")
        if not ledger.is_open(connection):
            raise CannotStart("the books are not open yet. Start the watch first")
        equity = ledger.equity(connection)[1]
    if feed is None:
        raise CannotStart("the fund's prices need UPSTOX_ANALYTICS_TOKEN in .env")
    key = feed.listed(terms.fund)["instrument_key"]
    if not _store_fund(feed, key, now - timedelta(days=14), now):
        raise CannotStart(f"there are no prices for {terms.fund}")
    with money() as connection:
        row = connection.execute(
            "INSERT INTO forward.tests (started_at, terms, equity, fund_key) "
            "VALUES (%s, %s, %s, %s) RETURNING *",
            (now, Jsonb(terms.model_dump(mode="json")), equity, key),
        ).fetchone()
        db.record_event(connection, "person", "forward_test.started", {"test": row["id"]})
    return row


def stop(now: datetime) -> bool:
    with money() as connection:
        row = connection.execute(
            "UPDATE forward.tests SET stopped_at = %s WHERE stopped_at IS NULL RETURNING id", (now,)
        ).fetchone()
        if row:
            db.record_event(connection, "person", "forward_test.stopped", {"test": row["id"]})
    return row is not None


def _store_fund(feed: Upstox, key: str, since: datetime, now: datetime) -> int:
    until = load_market(FUND_MARKET).last_close(now).date()
    rows = feed.daily_bars(key, since.date(), until)
    with money() as connection, connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO forward.fund VALUES (%s, %s, %s) "
            "ON CONFLICT (key, day) DO UPDATE SET close = excluded.close",
            [(key, day, prices[3]) for day, prices, _ in rows],
        )
    return len(rows)


def refresh(feed: Upstox | None, now: datetime) -> list[str]:
    """Called by the watch. Keeps the fund's prices up to date while a test runs."""
    with money() as connection:
        test = running(connection)
        last = (
            test
            and connection.execute(
                "SELECT max(day) AS day FROM forward.fund WHERE key = %s", (test["fund_key"],)
            ).fetchone()["day"]
        )
    if not test or last == load_market(FUND_MARKET).last_close(now).date():
        return []
    if feed is None:
        return ["the forward test has no prices for its fund: UPSTOX_ANALYTICS_TOKEN is not set"]
    try:
        _store_fund(feed, test["fund_key"], test["started_at"] - timedelta(days=14), now)
    except FeedError as error:
        return [f"the forward test's fund: {error}"]
    return []


# --- the scorecard ----------------------------------------------------------------


def _worst_fall(values: list[Decimal]) -> Decimal:
    top = worst = Decimal(0)
    for value in values:
        top = max(top, value)
        worst = max(worst, 1 - value / top)
    return worst * 100


def interval(results: list[float], others: list[float] | None = None) -> tuple[float, float]:
    """Where the true average, or the difference of two averages, lies in 95 of 100 cases."""
    chance = np.random.default_rng(7)

    def averages(values: list[float]) -> np.ndarray:
        data = np.array(values)
        return data[chance.integers(0, len(data), (4000, len(data)))].mean(axis=1)

    spread = averages(results) - (averages(others) if others else 0)
    low, high = np.percentile(spread, [2.5, 97.5])
    return float(low), float(high)


def _group(results: list[float]) -> dict[str, Any]:
    low, high = interval(results) if len(results) > 1 else (None, None)
    return {
        "trades": len(results),
        "won": sum(r > 0 for r in results),
        "average_pct": f"{np.mean(results):.2f}" if results else None,
        "low_pct": None if low is None else f"{low:.2f}",
        "high_pct": None if high is None else f"{high:.2f}",
    }


def _models_say(with_them: list[float], without: list[float], terms: ForwardTest) -> str:
    fewest = min(len(with_them), len(without))
    if fewest < terms.least_in_each_group:
        return f"too few trades to compare: {fewest} of {terms.least_in_each_group} in the smaller group"
    low, high = interval(with_them, without)
    if low > 0:
        return "the trades made with the models did better"
    if high < 0:
        return "the trades made with the models did worse"
    return "no clear difference"


def scorecard(connection: psycopg.Connection, config: Path, now: datetime) -> dict[str, Any] | None:
    """The latest test, running or stopped. None if there never was one."""
    test = connection.execute("SELECT * FROM forward.tests ORDER BY id DESC LIMIT 1").fetchone()
    if test is None:
        return None
    terms, end = ForwardTest.model_validate(test["terms"]), test["stopped_at"] or now
    home = load_market(load_settings(config).home_market)
    first = test["started_at"].astimezone(home.tz).date()
    last = end.astimezone(home.tz).date()

    days = connection.execute(
        "SELECT DISTINCT ON (day) (at AT TIME ZONE %s)::date AS day, equity FROM trade.equity "
        "WHERE at BETWEEN %s AND %s ORDER BY day, at DESC",
        (home.timezone, test["started_at"], end),
    ).fetchall()
    worth = [test["equity"], *(d["equity"] for d in days)]
    fund = connection.execute(
        "SELECT day, close FROM forward.fund WHERE key = %s AND day <= %s ORDER BY day",
        (test["fund_key"], last),
    ).fetchall()
    base = max(i for i, f in enumerate(fund) if f["day"] < first or i == 0)
    closes = [f["close"] for f in fund[base:]]

    trades = connection.execute(
        "SELECT p.result / (p.average_cost * (SELECT sum(f.quantity) FROM trade.fills f JOIN trade.orders o "
        "  ON o.id = f.order_id WHERE o.ticket_id = t.id AND o.side = 'buy')) * 100 AS pct, c.with_models "
        "FROM trade.tickets t JOIN trade.positions p ON p.ticket_id = t.id "
        "LEFT JOIN desk.cycles c ON c.id = t.cycle_id WHERE t.status = 'closed' AND p.bought_at > %s "
        "AND (SELECT max(f.at) FROM trade.fills f JOIN trade.orders o ON o.id = f.order_id "
        "  WHERE o.ticket_id = t.id) <= %s",
        (test["started_at"], end),
    ).fetchall()
    results = [float(t["pct"]) for t in trades]
    seen, hidden = ([float(t["pct"]) for t in trades if t["with_models"] is k] for k in (True, False))

    weeks = (end - test["started_at"]) / timedelta(weeks=1)
    long_enough, enough = weeks >= terms.weeks, len(trades) >= terms.closed_trades
    desk_pct, fund_pct = ((v[-1] / v[0] - 1) * 100 for v in (worth, closes))
    ahead = desk_pct - fund_pct
    if not (long_enough and enough):
        verdict = "too early to say"
    else:
        verdict = "the desk did better than the fund" if ahead > 0 else "the fund did better than the desk"
    return {
        "started_at": test["started_at"].isoformat(),
        "stopped_at": test["stopped_at"] and test["stopped_at"].isoformat(),
        "weeks": f"{weeks:.1f}",
        "weeks_needed": terms.weeks,
        "closed_needed": terms.closed_trades,
        "finished": long_enough and enough,
        "fund": terms.fund,
        "desk_pct": f"{desk_pct:.2f}",
        "fund_pct": f"{fund_pct:.2f}",
        "desk_worst_fall_pct": f"{_worst_fall(worth):.2f}",
        "fund_worst_fall_pct": f"{_worst_fall(closes):.2f}",
        "verdict": verdict,
        "groups": [
            {"name": "All trades"} | _group(results),
            {"name": "Agents saw the models' forecasts"} | _group(seen),
            {"name": "Forecasts were hidden"} | _group(hidden),
        ],
        "models": _models_say(seen, hidden, terms),
    }
