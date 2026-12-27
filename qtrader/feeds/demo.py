"""Made-up stocks for trying the desk out: DEMO moves sideways, DEMOUP rises, and DEMOUS rises in dollars.

Nothing here is real. Every price depends only on the stock and the time, so the same moment always gives the
same price.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import lru_cache

import psycopg

from qtrader.feeds.quotes import Quote
from qtrader.markets import Market, load_market
from qtrader.markets.rulebook import Session
from qtrader.risk.engine import on_tick
from qtrader.tools.bars import store_bars, store_instrument

SECTOR = "Made up"
FIRST_DAY = date(2025, 9, 1)
SPREAD = Decimal("0.0004")
BAND = Decimal("0.10")


@dataclass(frozen=True)
class Shape:
    name: str
    start: float
    drift: float  # a day
    swing: float
    market: str = "IN_NSE"


SHAPES = {
    "DEMO": Shape("Made-up stock, sideways", 1400.0, 0.0002, 0.011),
    "DEMOUP": Shape("Made-up stock, rising", 620.0, 0.0016, 0.007),
    "DEMOUS": Shape("Made-up US stock, rising", 140.0, 0.0014, 0.008, "US_EQ"),
}


@lru_cache(maxsize=8)
def _history(symbol: str, until: date, code: str) -> tuple[dict, ...]:
    market = load_market(code)
    shape, price, day, rows = SHAPES[symbol], SHAPES[symbol].start, FIRST_DAY, []
    while day <= until:
        closed = day.weekday() > 4 or (day.year in market.holidays and market.holiday(day))
        if not closed:
            i, opened = len(rows), price
            price = round(price * (1 + shape.drift + shape.swing * math.sin(i * 0.9) * math.cos(i * 0.13)), 2)
            high, low = round(max(opened, price) * 1.006, 2), round(min(opened, price) * 0.994, 2)
            volume = int(5_000_000 * (1.2 + math.sin(i * 0.7)))
            rows.append(
                dict(date=day.isoformat(), open=opened, high=high, low=low, close=price, volume=volume)
            )
        day += timedelta(days=1)
    return tuple(rows)


def daily_rows(symbol: str, until: date, market: Market, count: int = 300) -> list[dict]:
    """The last `count` daily bars up to this day, oldest first."""
    return [dict(row) for row in _history(symbol, until, market.code)[-count:]]


def quote(symbol: str, market: Market, tick: Decimal, now: datetime) -> Quote | None:
    """A price between the day's open and close, with a small wave. None while the market is shut."""
    if market.session_at(now) is not Session.REGULAR:
        return None
    day = now.astimezone(market.tz).date()
    before, today = _history(symbol, day, market.code)[-2:]
    start = datetime.combine(day, market.sessions[Session.REGULAR].start, market.tz)
    done = (now - start) / (market.close_of(day) - start)
    wave = 0.003 * math.sin(6 * math.pi * done)
    price = (today["open"] + (today["close"] - today["open"]) * done) * (1 + wave)
    last = on_tick(Decimal(str(price)), tick)
    half = max(on_tick(last * SPREAD / 2, tick), tick)
    previous = Decimal(str(before["close"]))
    return Quote(
        bid=last - half,
        ask=last + half,
        last=last,
        previous_close=previous,
        band_low=previous * (1 - BAND) if market.order_rules.price_band_required else None,
        band_high=previous * (1 + BAND) if market.order_rules.price_band_required else None,
        at=now,
        source="made up",
    )


def store_history(connection: psycopg.Connection, symbol: str, now: datetime) -> int:
    """Store the made-up stock and its daily bars up to the last close."""
    market = load_market(SHAPES[symbol].market)
    rows = [
        (
            date.fromisoformat(row["date"]),
            [Decimal(str(row[k])) for k in ("open", "high", "low", "close")],
            row["volume"],
        )
        for row in daily_rows(symbol, market.last_close(now).date(), market)
    ]
    name, series = SHAPES[symbol].name, next(iter(market.order_rules.allowed_series), None)
    instrument = store_instrument(connection, market, symbol, name, rows, now, series, True, SECTOR)
    store_bars(connection, market, instrument, symbol, rows, "made up")
    return len(rows)


def news(symbol: str, now: datetime) -> list[dict]:
    """Made-up headlines. The sideways stock has none, so that a quiet week can be tried out too."""
    if symbol != "DEMOUP":
        return []
    stories = [
        (20, "Made-up company wins a three-year supply order", "The order adds to sales from next quarter."),
        (
            70,
            "Made-up company opens a second plant",
            "The plant was on time. Its cost was announced last year.",
        ),
    ]
    return [
        {"title": title, "text": text, "link": "", "published_at": (now - timedelta(hours=age)).isoformat()}
        for age, title, text in stories
    ]


def financials(symbol: str) -> list[dict]:
    """Made-up company figures: a growing company for DEMOUP and a flat one for DEMO."""
    growing = SHAPES[symbol].drift > 0.001
    sales = (412.5, 388.2, 361.9, 340.6) if growing else (512.4, 514.8, 509.9, 511.3)
    profit = (58.7, 51.4, 45.2, 40.8) if growing else (41.2, 42.0, 41.5, 41.9)
    ratios = {
        "P/E": ("24.6", "27.1") if growing else ("31.4", "27.1"),
        "Return on equity": ("19.8", "14.2") if growing else ("11.3", "14.2"),
        "Debt to equity": ("0.21", "0.48") if growing else ("0.66", "0.48"),
    }
    facts = [
        {"name": name, "period": "latest", "value": value, "sector_value": sector}
        for name, (value, sector) in ratios.items()
    ]
    unit = {"IN_NSE": "rupees, crore", "US_EQ": "dollars, million"}[SHAPES[symbol].market]
    for name, values in (("Sales", sales), ("Net profit", profit)):
        for period, value in zip(("Sep 2026", "Jun 2026", "Mar 2026", "Dec 2025"), values, strict=True):
            facts.append({"name": name, "period": period, "value": str(value), "unit": unit})
    return facts
