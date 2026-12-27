"""Reads the prices of every stock on a public list after each close, and works out which stand out.

No AI takes part, and nothing is bought. A stock that stands out has risen, trades enough and may meet a
simple rule. None of that says that it will go on rising.
"""

from __future__ import annotations

import csv
import io
import time
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from qtrader.feeds.source import HISTORY
from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.harness.settings import Research, load_research, load_settings
from qtrader.markets import Market, load_market
from qtrader.tools import backtest
from qtrader.tools.bars import DataProblem, fingerprint, usable_history
from qtrader.tools.indicators import Bar, compute
from qtrader.trading.orders import money

LIST_LASTS = timedelta(days=7)
AGAIN = timedelta(minutes=30)  # how often to see if a newer close has been published
AFTER_TROUBLE = timedelta(minutes=2)
PAUSE = 0.25  # seconds between requests. Upstox allows far more
TRIES = 3
FEWEST_STOCKS = 50  # a shorter list means that its format has changed
MONTH = 21  # sessions
CRORE = 10_000_000


def read_list(address: str) -> list[dict[str, str]]:
    request = urllib.request.Request(address, headers={"User-Agent": "trading-desk/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=30) as reply:
            rows = list(csv.DictReader(io.StringIO(reply.read().decode("utf-8-sig"))))
        found = [
            {
                "symbol": r["Symbol"].strip(),
                "name": r["Company Name"].strip(),
                "sector": r["Industry"].strip(),
                "feed_key": f"NSE_EQ|{r['ISIN Code'].strip()}",
            }
            for r in rows
            if r["Series"].strip() == "EQ"
        ]
    except (OSError, ValueError, KeyError, AttributeError) as error:
        raise FeedError(f"the list of stocks to scan could not be read: {error!r}") from error
    if len(found) < FEWEST_STOCKS or not all(all(r.values()) for r in found):
        raise FeedError("the list of stocks to scan is not in the usual form")
    return found


def work_out(market: Market, symbol: str, bars: list[Bar], settings: Any) -> dict[str, Any]:
    """What the agents get to see about a stock. Raises DataProblem if its prices cannot be trusted."""
    if len(bars) < backtest.WARM_UP + 60:
        raise DataProblem(f"only {len(bars)} days of prices")
    known, closes = compute(bars), [b.close for b in bars]
    recent = bars[-20:]
    tests = backtest.run_tests(bars, market, settings.backtest_slippage_pct)
    any_day = {t["sessions"]: t["buying_on_any_day_average_net_pct"] for t in tests}

    def change(sessions: int) -> float:
        return round((closes[-1] / closes[-1 - sessions] - 1) * 100, 2)

    return {
        "price": known["close"],
        "change_1m_pct": change(MONTH),
        "change_3m_pct": change(3 * MONTH),
        "change_6m_pct": change(6 * MONTH),
        "sma_50": known["sma_50"],
        "sma_200": known["sma_200"],
        "below_52w_high_pct": round((1 - known["close"] / known["high_52w"]) * 100, 2),
        "rsi_14": known["rsi_14"],
        "atr_14_pct": known["atr_14_pct"],
        "stop_two_ranges_away_pct": round(2 * known["atr_14_pct"], 2),
        "daily_value_crore": round(sum(b.close * b.volume for b in recent) / len(recent) / CRORE, 1),
        "rules_that_buy_now": [
            {k: t[k] for k in ("test", "rule", "sessions", "verdict", "all_years", "earlier", "later")}
            | {"any_day_in_all_years_average_net_pct": t["buying_on_any_day_average_net_pct"]}
            for t in tests
            if t["buys_now"]
        ],
        "buying_on_any_day_and_holding_20_sessions_average_net_pct": any_day[20],
    }


def shortlist(rows: list[dict[str, Any]], research: Research) -> dict[str, Any]:
    """The stocks that stand out, best first, and how many fell away at each step. Always the same answer
    for the same readings."""
    readable = [r for r in rows if r["figures"]]
    liquid = [
        r for r in readable if r["figures"]["daily_value_crore"] * CRORE >= float(research.least_daily_value)
    ]
    rising = [r for r in liquid if r["figures"]["price"] > r["figures"]["sma_50"] > r["figures"]["sma_200"]]
    by_strength = sorted(liquid, key=lambda r: (r["figures"]["change_6m_pct"], r["symbol"]))
    rank = {r["symbol"]: i / max(len(by_strength) - 1, 1) for i, r in enumerate(by_strength)}

    def score(row: dict[str, Any]) -> float:
        worked = any(t["verdict"] == "worked" for t in row["figures"]["rules_that_buy_now"])
        return rank[row["symbol"]] + (0.5 if worked else 0)

    chosen, sectors = [], {}
    for row in sorted(rising, key=lambda r: (-score(r), r["symbol"])):
        if sectors.get(row["sector"], 0) < research.per_sector and len(chosen) < research.shortlist:
            sectors[row["sector"]] = sectors.get(row["sector"], 0) + 1
            chosen.append({k: row[k] for k in ("symbol", "name", "sector")} | row["figures"])
    return {
        "scanned": len(rows),
        "prices_could_not_be_used": len(rows) - len(readable),
        "traded_enough": len(liquid),
        "rising": len(rising),
        "stocks": chosen,
    }


def latest(connection: psycopg.Connection) -> tuple[date | None, list[dict[str, Any]], int]:
    """The newest day with a reading, its readings, and how many stocks are on the list."""
    listed = connection.execute(
        "SELECT symbol FROM research.stocks WHERE listed_at = (SELECT max(listed_at) FROM research.stocks)"
    ).fetchall()
    day = connection.execute("SELECT max(day) AS day FROM research.readings").fetchone()["day"]
    rows = connection.execute(
        "SELECT s.symbol, s.name, s.sector, r.figures, r.problem FROM research.readings r "
        "JOIN research.stocks s USING (symbol) WHERE r.day = %s AND s.symbol = ANY(%s) ORDER BY s.symbol",
        (day, [r["symbol"] for r in listed]),
    ).fetchall()
    return day, rows, len(listed)


def oldest_good_day(market: Market, now: datetime) -> date:
    """The close before the last one. The feed publishes a day's prices some hours after its close."""
    return market.last_close(market.last_close(now) - timedelta(minutes=1)).date()


class Scanner:
    """Works through the list in small pieces, so that whoever calls it is never held up for long."""

    def __init__(self, feed: Upstox, config: Path, pause: float = PAUSE):
        self.feed, self.config, self.pause = feed, config, pause
        self.settings = load_settings(config)
        self.research = load_research(config)
        self.market = load_market(self.research.market)
        self._wait_until: datetime | None = None
        self.notes: list[str] = []
        self._failed: dict[str, int] = {}

    def step(self, now: datetime, seconds: float = 10) -> tuple[bool, list[str]]:
        """Scan for a while. Returns whether there is more to do, and what the person should know."""
        if self._wait_until and now < self._wait_until:
            return False, self.notes
        began = time.monotonic()
        try:
            stocks = self._stocks(now)
            day = self._published(stocks[0], now)
            with money() as connection:
                rows = connection.execute("SELECT symbol FROM research.readings WHERE day = %s", (day,))
                done = {r["symbol"] for r in rows.fetchall()}
            for stock in stocks:
                if stock["symbol"] in done:
                    continue
                if time.monotonic() - began > seconds:
                    return True, ["the market scan is under way"]
                self._read(stock, day)
        except (FeedError, DataProblem) as error:
            self._wait_until = now + AFTER_TROUBLE
            self.notes = [f"the market scan stopped, and tries again soon: {error}"]
            return False, self.notes
        self._wait_until, self._failed, self.notes = now + AGAIN, {}, []
        return False, []

    def _stocks(self, now: datetime) -> list[dict[str, Any]]:
        query = "SELECT * FROM research.stocks WHERE listed_at = (SELECT max(listed_at) FROM research.stocks)"
        with money() as connection:
            known = connection.execute(query + " ORDER BY symbol").fetchall()
        if known and now - known[0]["listed_at"] < LIST_LASTS:
            return known
        listed = read_list(self.research.stock_list)
        with money() as connection, connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO research.stocks VALUES (%s, %s, %s, %s, %s) ON CONFLICT (symbol) DO UPDATE SET "
                "name = excluded.name, sector = excluded.sector, feed_key = excluded.feed_key, "
                "listed_at = excluded.listed_at",
                [(s["symbol"], s["name"], s["sector"], s["feed_key"], now) for s in listed],
            )
            return connection.execute(query + " ORDER BY symbol").fetchall()

    def _published(self, stock: dict[str, Any], now: datetime) -> date:
        """The last day the feed has prices for."""
        until = self.market.last_close(now).date()
        rows = self.feed.daily_bars(stock["feed_key"], until - timedelta(days=20), until)
        if not rows or rows[-1][0] < oldest_good_day(self.market, now):
            raise DataProblem("the feed has no recent daily prices")
        return rows[-1][0]

    def _read(self, stock: dict[str, Any], day: date) -> None:
        symbol, figures, problem, bars = stock["symbol"], None, None, []
        try:
            rows = self.feed.daily_bars(stock["feed_key"], day - HISTORY, day)
            bars = [
                Bar(d, self.market.close_of(d), *map(float, prices), volume) for d, prices, volume in rows
            ]
            bars = bars[-backtest.MOST_BARS :]
            if not bars or bars[-1].day != day:
                raise DataProblem("it did not trade on the last day")
            bars = usable_history(self.market, symbol, bars, self.market.close_of(day))
            figures = work_out(self.market, symbol, bars, self.settings)
        except FeedError as error:
            self._failed[symbol] = self._failed.get(symbol, 0) + 1
            if self._failed[symbol] < TRIES:
                raise
            problem = str(error)
        except (DataProblem, ValueError, KeyError) as error:
            problem = str(error)
        with money() as connection:
            connection.execute(
                "INSERT INTO research.readings VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (
                    symbol,
                    day,
                    Jsonb(figures) if figures else None,
                    problem,
                    bars and fingerprint(bars) or None,
                ),
            )
        time.sleep(self.pause)
