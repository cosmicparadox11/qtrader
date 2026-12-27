"""Daily price history: loading, fingerprinting and importing."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg

from qtrader import db
from qtrader.markets import Market
from qtrader.tools.indicators import Bar

HISTORY = 400
FEWEST_AFTER_JUMP = 260  # a year of prices, and enough for the 200-day average
SUSPICIOUS_MOVE = 0.25  # NSE's widest fixed daily band is 20 percent


class DataProblem(RuntimeError):
    """The data is missing, stale or wrong, so no agent should reason about it."""


def find_instrument(connection: psycopg.Connection, market: str, symbol: str) -> dict:
    row = connection.execute(
        "SELECT * FROM market.instruments WHERE market = %s AND symbol = %s", (market, symbol)
    ).fetchone()
    if row is None:
        raise DataProblem(f"{symbol} is not in the {market} instrument list")
    return row


def load_bars(
    connection: psycopg.Connection, instrument_id: int, until: datetime, count: int = HISTORY
) -> list[Bar]:
    """The latest bars closed at or before `until`, oldest first. Never returns anything later."""
    rows = connection.execute(
        "SELECT trading_date, closed_at, open, high, low, close, volume FROM market.bars "
        "WHERE instrument_id = %s AND interval = '1d' AND closed_at <= %s "
        "ORDER BY trading_date DESC LIMIT %s",
        (instrument_id, until, count),
    ).fetchall()
    return [
        Bar(
            r["trading_date"],
            r["closed_at"],
            *(float(r[k]) for k in ("open", "high", "low", "close")),
            r["volume"],
        )
        for r in reversed(rows)
    ]


def fingerprint(bars: list[Bar]) -> str:
    """Changes if any price, volume or date in the history changes."""
    rows = [[b.day.isoformat(), b.open, b.high, b.low, b.close, b.volume] for b in bars]
    return "sha256:" + hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def check_history(market: Market, symbol: str, bars: list[Bar], now: datetime) -> None:
    """Stop before paying for a model run if the prices cannot be trusted."""
    if not bars:
        raise DataProblem(f"no prices for {symbol}")
    expected = market.last_close(now)
    if bars[-1].closed_at < expected:
        raise DataProblem(
            f"{symbol} prices end on {bars[-1].day:%d %b %Y}, "
            f"but {market.code} last closed on {expected:%d %b %Y}"
        )
    if bad := next((b for b in bars if min(b.open, b.high, b.low, b.close) <= 0), None):
        raise DataProblem(f"{symbol} has a price of zero on {bad.day:%d %b %Y}, so its history has a mistake")
    for before, bar in zip(bars, bars[1:], strict=False):
        move = bar.close / before.close - 1
        if abs(move) > SUSPICIOUS_MOVE:
            raise DataProblem(
                f"{symbol} moved {move:+.0%} on {bar.day:%d %b %Y}. This looks like a split or bonus issue "
                "that the price history was not adjusted for. Check it before using this stock."
            )


def usable_history(market: Market, symbol: str, bars: list[Bar], now: datetime) -> list[Bar]:
    """The part of a long history after its last jump or mistake, which can be trusted.

    A jump may be a split that nobody adjusted for, or a real move like those of March 2020. Nothing here
    can tell, so the days before it are not used. If too few days are left, the stock is refused.
    """
    begin = 0
    for i, bar in enumerate(bars):
        if min(bar.open, bar.high, bar.low, bar.close) <= 0:
            begin = i + 1
        elif i > begin and abs(bar.close / bars[i - 1].close - 1) > SUSPICIOUS_MOVE:
            begin = i
    if begin and len(bars) - begin < FEWEST_AFTER_JUMP:
        check_history(market, symbol, bars, now)
    check_history(market, symbol, bars[begin:], now)
    return bars[begin:]


def import_csv(
    connection: psycopg.Connection,
    market: Market,
    symbol: str,
    name: str,
    path: Path,
    source: str,
    now: datetime,
    series: str | None = None,
    synthetic: bool = False,
    sector: str | None = None,
) -> int:
    """Load date,open,high,low,close,volume rows. One bad row rejects the whole file."""
    with path.open(encoding="utf-8-sig", newline="") as file:
        rows = [
            {k.strip().lower(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(file)
        ]
    missing = {"date", "open", "high", "low", "close", "volume"} - set(rows[0] if rows else {})
    if missing:
        raise DataProblem(f"{path.name} lacks {', '.join(sorted(missing))}")
    parsed = []
    for line, row in enumerate(rows, start=2):
        try:
            day = date.fromisoformat(row["date"])
            prices = [Decimal(row[k].replace(",", "")) for k in ("open", "high", "low", "close")]
            volume = int(row["volume"].replace(",", ""))
        except (ValueError, InvalidOperation) as error:
            raise DataProblem(f"{path.name} line {line} cannot be read: {row}") from error
        if market.close_of(day) > now:
            raise DataProblem(f"{path.name} line {line}: {day} has not closed yet")
        parsed.append((day, prices, volume))
    parsed.sort(key=lambda item: item[0])
    if len({day for day, _, _ in parsed}) != len(parsed):
        raise DataProblem(f"{path.name} has the same date twice")

    instrument = store_instrument(connection, market, symbol, name, parsed, now, series, synthetic, sector)
    store_bars(connection, market, instrument, symbol, parsed, source)
    return len(parsed)


def store_instrument(
    connection: psycopg.Connection,
    market: Market,
    symbol: str,
    name: str,
    rows: list[tuple],
    now: datetime,
    series: str | None,
    synthetic: bool = False,
    sector: str | None = None,
    feed_key: str | None = None,
) -> int:
    """Add a stock or update it. Its price step is worked out from its own prices."""
    tick = tick_now(market, rows, now)
    return connection.execute(
        "INSERT INTO market.instruments (market, symbol, name, series, currency, tick_size, is_synthetic, "
        "sector, feed_key) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (market, symbol) "
        "DO UPDATE SET "
        "name = excluded.name, series = excluded.series, tick_size = excluded.tick_size, "
        "is_synthetic = excluded.is_synthetic, "
        "sector = COALESCE(excluded.sector, instruments.sector), "
        "feed_key = COALESCE(excluded.feed_key, instruments.feed_key), "
        "updated_at = now() RETURNING id",
        (market.code, symbol, name, series, market.currency, tick, synthetic, sector, feed_key),
    ).fetchone()["id"]


def tick_now(market: Market, rows: list[tuple], now: datetime) -> Decimal | None:
    """This month's price step, which follows the last close of the month before."""
    month_start = now.astimezone(market.tz).date().replace(day=1)
    earlier = [prices[3] for day, prices, _ in rows if day < month_start]
    return market.tick_for(earlier[-1]) if earlier else None


def store_bars(
    connection: psycopg.Connection,
    market: Market,
    instrument: int,
    symbol: str,
    rows: list[tuple[date, list[Decimal], int]],
    source: str,
) -> None:
    """Add or correct daily bars: (day, [open, high, low, close], volume)."""
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO market.bars (instrument_id, interval, trading_date, closed_at, open, high, low, "
            "close, volume, source) VALUES (%s, '1d', %s, %s, %s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (instrument_id, interval, trading_date) DO UPDATE SET open = excluded.open, "
            "high = excluded.high, low = excluded.low, close = excluded.close, volume = excluded.volume, "
            "source = excluded.source, fetched_at = now()",
            [
                (instrument, day, market.close_of(day), *prices, volume, source)
                for day, prices, volume in rows
            ],
        )
    db.record_event(
        connection,
        "operator",
        "bars.imported",
        {
            "market": market.code,
            "symbol": symbol,
            "source": source,
            "bars": len(rows),
        },
    )
