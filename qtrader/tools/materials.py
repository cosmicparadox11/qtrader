"""Prepares the pages the analysts study. All but the macro page are about a single stock."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from qtrader.harness.material import Material
from qtrader.harness.settings import Settings, load_macro, load_watchlist
from qtrader.markets import Market, load_market
from qtrader.tools import backtest
from qtrader.tools import bars as price_history
from qtrader.tools.bars import DataProblem
from qtrader.tools.market_data import PriceDesk


class Nothing(DataProblem):
    """There is nothing for this analyst to read, which is an answer and not a fault. The idea goes on."""


MOST_NEWS = 15
NEWS_TEXT = 500  # characters of each item. Outside text gets no more room than it needs


def load_prices(connection: psycopg.Connection, market: Market, symbol: str, now: datetime) -> PriceDesk:
    """A stock's checked price history. Raises DataProblem if it cannot be trusted."""
    instrument = price_history.find_instrument(connection, market.code, symbol)
    history = price_history.load_bars(connection, instrument["id"], now)
    price_history.check_history(market, symbol, history, now)
    try:
        return PriceDesk(market, symbol, history, instrument["is_synthetic"])
    except ValueError as error:
        raise DataProblem(f"{symbol}: {error}") from error


def load_research(
    connection: psycopg.Connection, market: Market, symbol: str, kind: str, now: datetime, oldest: timedelta
) -> dict[str, Any]:
    instrument = price_history.find_instrument(connection, market.code, symbol)
    row = connection.execute(
        "SELECT content, source, fetched_at FROM market.research WHERE instrument_id = %s AND kind = %s",
        (instrument["id"], kind),
    ).fetchone()
    name = {"news": "news", "financials": "company figures"}[kind]
    if row is None:
        raise DataProblem(f"there are no {name} for {symbol}")
    if now - row["fetched_at"] > oldest:
        raise DataProblem(f"the {name} for {symbol} were last fetched {row['fetched_at']:%d %b %Y %H:%M}")
    note = {"note": "made up, for testing only"} if instrument["is_synthetic"] else {}
    return {
        "symbol": symbol,
        "name": instrument["name"],
        "sector": instrument["sector"],
        "source": row["source"],
        "fetched_at": row["fetched_at"].astimezone(market.tz).isoformat(),
        **note,
        **row["content"],
    }


def technicals(
    connection: psycopg.Connection, market: Market, symbol: str, now: datetime, settings: Settings
) -> Material:
    prices = load_prices(connection, market, symbol, now)
    return Material(
        market=market,
        symbol=symbol,
        as_of=prices.as_of,
        brief=(
            f"analyse {symbol} on {market.name}. Prices are in {market.currency}. "
            f"The data runs to the close on {prices.as_of.astimezone(market.tz):%d %B %Y}."
        ),
        pages={"get_indicators": prices.get_indicators(), "get_recent_bars": prices.get_recent_bars()},
        facts={"indicators": prices.indicators, "levels": prices.levels},
        evidence=[prices.evidence],
    )


def fundamentals(
    connection: psycopg.Connection, market: Market, symbol: str, now: datetime, settings: Settings
) -> Material:
    oldest = timedelta(days=settings.financials_max_age_days)
    page = load_research(connection, market, symbol, "financials", now, oldest)
    if len(page["figures"]) < 3:
        raise DataProblem(f"there are too few company figures for {symbol}")
    return Material(
        market=market,
        symbol=symbol,
        as_of=now,
        brief=f"judge the company behind {symbol} on {market.name}, from its reported figures.",
        pages={"get_financials": page},
        facts=page,
    )


def news(
    connection: psycopg.Connection, market: Market, symbol: str, now: datetime, settings: Settings
) -> Material:
    oldest = timedelta(hours=settings.news_max_age_hours)
    page = load_research(connection, market, symbol, "news", now, oldest)
    items = sorted(page["items"], key=lambda item: item["published_at"], reverse=True)[:MOST_NEWS]
    page["items"] = [
        {
            "id": number,
            "published_at": item["published_at"],
            "title": item["title"][:NEWS_TEXT],
            "text": item["text"][:NEWS_TEXT],
        }
        for number, item in enumerate(items, start=1)
    ]
    if not items:
        raise Nothing(f"nothing was published about {symbol}")
    return Material(
        market=market,
        symbol=symbol,
        as_of=now,
        brief=f"judge what the latest news means for {symbol} on {market.name}.",
        pages={"get_news": page},
        facts=page,
    )


def quant(
    connection: psycopg.Connection, market: Market, symbol: str, now: datetime, settings: Settings
) -> Material:
    instrument = price_history.find_instrument(connection, market.code, symbol)
    history = price_history.load_bars(connection, instrument["id"], now, backtest.MOST_BARS)
    if len(history) < backtest.WARM_UP + 60:
        raise Nothing(f"{len(history)} daily prices for {symbol} are too few to test a rule on")
    history = price_history.usable_history(market, symbol, history, now)
    abroad = market.currency != load_market(settings.home_market).currency
    changing = settings.currency_conversion_pct if abroad else Decimal(0)
    tests = backtest.run_tests(history, market, settings.backtest_slippage_pct, changing)
    page = {
        "symbol": symbol,
        "first_day": history[0].day.isoformat(),
        "last_day": history[-1].day.isoformat(),
        "days": len(history),
        "tests_run": len(tests),
        "stop": f"{backtest.STOP_RANGES:g} average daily ranges below the price paid",
        "fewest_trades_that_count": backtest.FEWEST,
        "tests": tests,
        **({"note": "made-up prices, for testing only"} if instrument["is_synthetic"] else {}),
    }
    return Material(
        market=market,
        symbol=symbol,
        as_of=history[-1].closed_at,
        brief=f"judge whether any tested rule speaks for buying {symbol} now.",
        pages={"get_backtests": page},
        facts=page,
        evidence=[
            {
                "source": f"bars:{market.code}:{symbol}:1d:{len(history)}",
                "as_of": history[-1].closed_at,
                "hash": price_history.fingerprint(history),
            }
        ],
    )


def macro(connection: psycopg.Connection, home: Market, now: datetime, config: Path) -> Material:
    """The economy, for the whole desk. An item that is out of date is named as missing, never shown."""
    known, today, items, missing = load_macro(config), now.astimezone(home.tz).date(), [], []
    for fact in known.facts:
        if today > fact.good_until:
            missing.append(f"{fact.name}: a newer figure is due. Put it into config/macro.yaml")
            continue
        items.append(
            {
                "name": fact.name,
                "value": str(fact.value),
                "previous": str(fact.previous),
                "since": str(fact.since),
                "source": fact.source,
            }
        )
    for series, about in known.series.items():
        rows = connection.execute(
            "SELECT day, value, source FROM market.macro WHERE series = %s AND day <= %s "
            "ORDER BY day DESC LIMIT 21",
            (series, today),
        ).fetchall()
        if not rows or (today - rows[0]["day"]).days > about.most_days:
            missing.append(f"{about.name}: " + (f"last known for {rows[0]['day']}" if rows else "no data"))
            continue
        items.append(
            {
                "name": about.name,
                "value": f"{rows[0]['value']:.2f}",
                "previous": f"{rows[-1]['value']:.2f}",
                "since": str(rows[0]["day"]),
                "previous_day": str(rows[-1]["day"]),
                "source": rows[0]["source"],
            }
        )
    if len(items) < 3:
        raise DataProblem(f"too little is known about the economy today. Missing: {'; '.join(missing)}")
    if today > known.events_known_until:
        missing.append("coming events: the list in config/macro.yaml has run out")
    coming = [
        {"day": str(e.day), "what": e.what}
        for e in known.events
        if today <= e.day <= today + timedelta(days=30)
    ]
    page = {"today": str(today), "items": items, "coming_events": coming, "missing": missing}
    shares = " and ".join(load_market(m).name for m, stocks in load_watchlist(config).items() if stocks)
    return Material(
        home, "DESK", now, f"judge what the economy means for buying {shares} now.",
        {"get_macro": page}, page,
    )  # fmt: skip


ANALYSTS: dict[str, Callable[..., Material]] = {
    "technicals": technicals,
    "fundamentals": fundamentals,
    "news": news,
    "quant": quant,
}
