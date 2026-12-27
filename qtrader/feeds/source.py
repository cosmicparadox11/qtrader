"""Keeps stored prices, news and company figures up to date, from the feed each stock belongs to."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg.types.json import Jsonb

from qtrader.feeds import demo
from qtrader.feeds.macro import Economy
from qtrader.feeds.quotes import store_quote
from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.feeds.us import UsData
from qtrader.harness.settings import add_to_watchlist
from qtrader.markets import MarketDataMissing, load_market
from qtrader.tools.bars import DataProblem, store_bars, store_instrument
from qtrader.trading.orders import money
from qtrader.trading.tickets import is_open

NO_KEY = {
    "IN_NSE": "no data for real Indian stocks: UPSTOX_ANALYTICS_TOKEN is not set",
    "US_EQ": "no data for real US stocks: ALPACA_KEY_ID, ALPACA_SECRET_KEY and SEC_CONTACT are not set",
}
HISTORY = timedelta(days=3650)  # calendar days. Testing a rule or a model needs years of prices
RETRY = timedelta(minutes=10)
REFRESH = {"news": timedelta(minutes=30), "financials": timedelta(hours=20)}


class Prices:
    def __init__(
        self,
        watchlist: dict[str, list[str]],
        upstox: Upstox | None = None,
        economy: Economy | None = None,
        us: UsData | None = None,
    ):
        self.watchlist, self.economy = watchlist, economy
        self.feeds: dict[str, Upstox | UsData | None] = {"IN_NSE": upstox, "US_EQ": us}
        self._tried: dict[tuple[int, str], datetime] = {}

    def _stocks(self) -> list[dict]:
        """Everything on the watchlist, and everything the desk owns or has on order."""
        with money() as connection:
            rows = connection.execute(
                "SELECT i.*, EXISTS (SELECT 1 FROM trade.tickets t WHERE t.instrument_id = i.id "
                "  AND t.status IN ('approved', 'open')) AS live, "
                "(SELECT max(closed_at) FROM market.bars b WHERE b.instrument_id = i.id) AS bars_until, "
                "(SELECT max(fetched_at) FROM market.research r WHERE r.instrument_id = i.id "
                "  AND r.kind = 'news') AS news_at, "
                "(SELECT max(fetched_at) FROM market.research r WHERE r.instrument_id = i.id "
                "  AND r.kind = 'financials') AS financials_at "
                "FROM market.instruments i ORDER BY i.id"
            ).fetchall()
        return [r for r in rows if r["live"] or r["symbol"] in self.watchlist.get(r["market"], [])]

    # --- live prices, every few seconds -----------------------------------

    def refresh_quotes(self, now: datetime) -> list[str]:
        """Fetch live prices. Returns what went wrong. An old price is never used, so orders simply wait."""
        stocks = [s for s in self._stocks() if is_open(load_market(s["market"]), now)]
        found, problems = {}, []
        for stock in (s for s in stocks if s["is_synthetic"] and s["symbol"] in demo.SHAPES):
            found[stock["id"]] = demo.quote(
                stock["symbol"], load_market(stock["market"]), stock["tick_size"], now
            )
        for market, feed in self.feeds.items():
            real = {
                s["feed_key"]: s["id"]
                for s in stocks
                if s["market"] == market and not s["is_synthetic"] and s["feed_key"]
            }
            if real and feed is None:
                problems.append(NO_KEY[market])
            elif real:
                try:
                    for key, quote in feed.quotes(list(real)).items():
                        if key in real:
                            found[real[key]] = quote
                except FeedError as error:
                    problems.append(str(error))
        with money() as connection:
            for instrument_id, quote in found.items():
                if quote and quote.at <= now + timedelta(seconds=5):  # a price from the future is a fault
                    store_quote(connection, instrument_id, quote)
        return problems

    # --- daily prices, news and company figures ---------------------------

    def refresh_slow(self, now: datetime) -> list[str]:
        """Fetch whatever is due. Runs beside the watch, because one slow answer must not hold up a stop."""
        problems = self.economy.refresh(now) if self.economy else []
        for stock in self._stocks():
            jobs: dict[str, Callable[..., None]] = {}
            try:
                if stock["bars_until"] is None or stock["bars_until"] < load_market(
                    stock["market"]
                ).last_close(now):
                    jobs["bars"] = self._bars
            except MarketDataMissing as problem:
                problems.append(str(problem))
            for kind, every in REFRESH.items():
                if stock[f"{kind}_at"] is None or now - stock[f"{kind}_at"] >= every:
                    jobs[kind] = getattr(self, f"_{kind}")
            for name, job in jobs.items():
                last = self._tried.get((stock["id"], name))
                if last and now - last < RETRY:
                    continue
                self._tried[stock["id"], name] = now
                try:
                    job(stock, now)
                except (FeedError, DataProblem, MarketDataMissing) as problem:
                    problems.append(f"{stock['symbol']}: {problem}")
        return list(dict.fromkeys(problems))

    def _real(self, stock: dict[str, Any]) -> Upstox | UsData:
        if not stock["feed_key"]:
            raise DataProblem("it has no price feed. Add it again with add-stock")
        feed = self.feeds[stock["market"]]
        if feed is None:
            raise FeedError(NO_KEY[stock["market"]])
        return feed

    def _bars(self, stock: dict[str, Any], now: datetime) -> None:
        market = load_market(stock["market"])
        if stock["is_synthetic"]:
            with money() as connection:
                demo.store_history(connection, stock["symbol"], now)
            return
        until = market.last_close(now).date()
        rows = self._real(stock).daily_bars(stock["feed_key"], until - HISTORY, until)
        with money() as connection:
            store_instrument(
                connection, market, stock["symbol"], stock["name"], rows, now, stock["series"]
            )  # next month's price step follows from the new prices
            store_bars(connection, market, stock["id"], stock["symbol"], rows, self._real(stock).source)

    def _news(self, stock: dict[str, Any], now: datetime) -> None:
        if stock["is_synthetic"]:
            items = demo.news(stock["symbol"], now)
        else:
            items = self._real(stock).news([stock["feed_key"]])[stock["feed_key"]]
        self._store(stock, "news", {"items": items}, now)

    def _financials(self, stock: dict[str, Any], now: datetime) -> None:
        if stock["is_synthetic"]:
            figures = demo.financials(stock["symbol"])
        else:
            figures = self._real(stock).financials(company(stock["feed_key"]))
        self._store(stock, "financials", {"figures": figures}, now)

    def _store(self, stock: dict[str, Any], kind: str, content: dict[str, Any], now: datetime) -> None:
        source = "made up" if stock["is_synthetic"] else self._real(stock).source
        with money() as connection:
            connection.execute(
                "INSERT INTO market.research (instrument_id, kind, content, source, fetched_at) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (instrument_id, kind) DO UPDATE SET "
                "content = excluded.content, source = excluded.source, fetched_at = excluded.fetched_at",
                (stock["id"], kind, Jsonb(content), source, now),
            )


def fetch_wanted(prices: Prices, config: Path, now: datetime) -> None:
    """Fetch the stocks the person asked to have studied, and put them on the watchlist."""
    with money() as connection:
        rows = connection.execute(
            "SELECT * FROM research.wanted WHERE done_at IS NULL ORDER BY id"
        ).fetchall()
    for row in rows:
        code, problem = "IN_NSE", None
        try:
            feed = prices.feeds.get(code)
            if feed is None:
                raise FeedError(f"{NO_KEY[code]}. It is free, and README.md says how to get it")
            add_stock(feed, code, row["symbol"], now)
            add_to_watchlist(code, row["symbol"], config)
            if row["symbol"] not in prices.watchlist.setdefault(code, []):
                prices.watchlist[code].append(row["symbol"])
            prices.refresh_slow(now)
        except (FeedError, DataProblem, MarketDataMissing, ValueError) as error:
            problem = str(error)
        with money() as connection:
            connection.execute(
                "UPDATE research.wanted SET done_at = %s, problem = %s WHERE id = %s",
                (now, problem, row["id"]),
            )


def company(feed_key: str) -> str:
    """The number a company is known by: the ISIN in NSE_EQ|INE002A01018, the SEC's in AAPL|0000320193."""
    return feed_key.split("|", 1)[1]


def add_stock(feed: Upstox | UsData, code: str, symbol: str, now: datetime) -> dict[str, Any]:
    """Store a real stock with its history. Refuses if the feed and our rulebook disagree about it."""
    market = load_market(code)
    listed = feed.find_stock(symbol)
    until = market.last_close(now).date()
    rows = feed.daily_bars(listed["instrument_key"], until - HISTORY, until)
    if not rows:
        raise FeedError(f"there are no prices for {symbol}")
    with money() as connection:
        number = store_instrument(
            connection, market, symbol, listed["name"], rows, now, listed["instrument_type"],
            sector=listed["sector"], feed_key=listed["instrument_key"],
        )  # fmt: skip
        store_bars(connection, market, number, symbol, rows, feed.source)
        stock = connection.execute("SELECT * FROM market.instruments WHERE id = %s", (number,)).fetchone()
        theirs = listed.get("price_step", stock["tick_size"])
        if stock["tick_size"] != theirs:
            raise DataProblem(
                f"{symbol}: the feed says the price step is {theirs}, and our rule gives {stock['tick_size']}"
            )
    return stock | {"bars": len(rows)}
