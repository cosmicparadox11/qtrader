"""The practice run with the real broker: do its prices, its account and its order forms work, day after day?

Runs in `qtrader watch`, beside trading and never in its way. Trading stays on paper whatever is found here.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.harness.settings import Practice, load_practice
from qtrader.markets import Market, load_market
from qtrader.markets.rulebook import Session
from qtrader.trading.orders import money
from qtrader.trading.upstox import Refusal, TestDesk, order_form

HERE = "IN_NSE"  # the market Upstox is practised for
KINDS = ("limit buy", "limit sell", "stop sell", "change", "cancel")
MINUTE = timedelta(minutes=1)
REAL = "i.market = 'IN_NSE' AND NOT i.is_synthetic AND i.feed_key IS NOT NULL"


def _day(connection: psycopg.Connection, market: Market, now: datetime) -> Any:
    """Today's row, or None when the market has no normal session today."""
    day = now.astimezone(market.tz).date()
    if not market.is_trading_day(day):
        return None
    start = datetime.combine(day, market.sessions[Session.REGULAR].start, market.tz)
    minutes = int((market.close_of(day) - start) / MINUTE)
    connection.execute(
        "INSERT INTO practice.days (day, session_minutes) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (day, minutes),
    )
    return day


def count_minute(now: datetime, quote_age: int) -> None:
    """Called once a minute. Notes whether live prices of real stocks were coming in."""
    market = load_market(HERE)
    if market.session_at(now) is not Session.REGULAR:
        return
    with money() as connection:
        fresh = connection.execute(
            "SELECT count(*) AS real, count(*) FILTER (WHERE q.at >= %s) AS fresh FROM market.instruments i "
            f"JOIN market.quotes q ON q.instrument_id = i.id WHERE {REAL}",
            (now - timedelta(seconds=quote_age),),
        ).fetchone()
        if fresh["real"] and (day := _day(connection, market, now)) and fresh["fresh"]:
            connection.execute(
                "UPDATE practice.days SET good_minutes = good_minutes + 1 WHERE day = %s", (day,)
            )


def read_account(feed: Upstox, now: datetime) -> list[str]:
    """Once a trading day: can the desk read the person's account? What is in it is not kept."""
    market = load_market(HERE)
    if market.session_at(now) is not Session.REGULAR:
        return []
    with money() as connection:
        day = _day(connection, market, now)
        done = (
            day is None
            or connection.execute("SELECT account_read FROM practice.days WHERE day = %s", (day,)).fetchone()[
                "account_read"
            ]
        )
    if done:
        return []
    problem = None
    try:
        feed.check_account()
    except FeedError as error:
        problem = str(error)
    with money() as connection:
        connection.execute(
            "UPDATE practice.days SET account_read = %s, problem = %s WHERE day = %s",
            (problem is None, problem, day),
        )
    return [f"the Upstox account could not be read: {problem}"] if problem else []


# --- orders -----------------------------------------------------------------------


def _note(now: datetime, kind: str, accepted: bool, answer: str, order_id: int | None = None) -> None:
    with money() as connection:
        connection.execute(
            "INSERT INTO practice.orders (at, kind, order_id, accepted, answer) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (order_id) DO NOTHING",
            (now, kind, order_id, accepted, answer),
        )


def copy_orders(desk: TestDesk, now: datetime) -> list[str]:
    """Send each paper order in a real Indian stock to the test environment as well."""
    with money() as connection:
        rows = connection.execute(
            "SELECT o.*, i.feed_key FROM trade.orders o JOIN trade.tickets t ON t.id = o.ticket_id "
            f"JOIN market.instruments i ON i.id = t.instrument_id WHERE {REAL} AND o.broker_id IS NOT NULL "
            "AND o.sent_at > %s AND NOT EXISTS (SELECT 1 FROM practice.orders p WHERE p.order_id = o.id) "
            "ORDER BY o.id LIMIT 10",
            (now - timedelta(days=1),),
        ).fetchall()
    notes = []
    for row in rows:
        form = order_form(row["feed_key"], row["side"], row["quantity"], row["limit_price"], row["client_id"])
        try:
            answer, accepted = desk.place(form), True
        except Refusal as error:
            answer, accepted = str(error), False
            notes.append(f"Upstox's test environment {error} (paper order {row['client_id']})")
        except FeedError as error:
            return [*notes, str(error)]  # it is tried again at the next visit
        _note(now, f"limit {row['side']}", accepted, answer, row["id"])
    return notes


def try_every_kind(desk: TestDesk, now: datetime) -> list[tuple[str, bool, str]]:
    """Every kind of order the desk could need, one after the other, for one share of a real stock."""
    market = load_market(HERE)
    with money() as connection:
        stock = connection.execute(
            "SELECT i.feed_key, i.symbol, i.tick_size, (SELECT b.close FROM market.bars b "
            "  WHERE b.instrument_id = i.id ORDER BY b.trading_date DESC LIMIT 1) AS close "
            f"FROM market.instruments i WHERE {REAL} ORDER BY i.id LIMIT 1"
        ).fetchone()
    if stock is None or stock["close"] is None:
        raise LookupError(f"there is no real {market.name} stock to try it with. Add one with add-stock")
    step = stock["tick_size"]

    def near(share: str) -> Decimal:
        return (stock["close"] * Decimal(share) / step).to_integral_value() * step

    def form(side: str, price: Decimal, trigger: Decimal | None = None) -> dict[str, Any]:
        return order_form(stock["feed_key"], side, 1, price, "qt-practice", trigger)

    found: list[tuple[str, bool, str]] = []
    placed: dict[str, str] = {}

    def attempt(kind: str, call: Any) -> None:
        try:
            placed[kind] = call()
            found.append((kind, True, placed[kind]))
        except Refusal as error:
            found.append((kind, False, str(error)))
        _note(now, *found[-1])

    attempt("limit buy", lambda: desk.place(form("buy", near("0.99"))))
    attempt("limit sell", lambda: desk.place(form("sell", near("1.01"))))
    attempt("stop sell", lambda: desk.place(form("sell", near("0.96"), near("0.97"))))
    if first := placed.get("limit buy"):
        attempt("change", lambda: desk.change(first, form("buy", near("0.98"))))
        attempt("cancel", lambda: desk.cancel(first))
    return found


# --- fills ------------------------------------------------------------------------


def judge(price: Decimal, quantity: int, candles: list[tuple], settings: Practice) -> dict[str, Any]:
    """`candles` are the minute of the fill and the one before, because a price may be a minute old."""
    traded = [c for c in candles if c[3]]
    if not traded:
        return {"low": None, "high": None, "volume": 0, "verdict": "no trades"}
    low, high, volume = min(c[1] for c in traded), max(c[2] for c in traded), sum(c[3] for c in traded)
    slack = price * settings.price_tolerance_pct / 100
    verdict = "true"
    if not low - slack <= price <= high + slack:
        verdict = "outside"
    elif quantity * 100 > volume * settings.most_of_volume_pct:
        verdict = "too big"
    return {"low": low, "high": high, "volume": volume, "verdict": verdict}


def check_fills(feed: Upstox, config: Path, now: datetime) -> list[str]:
    settings, market = load_practice(config), load_market(HERE)
    with money() as connection:
        rows = connection.execute(
            "SELECT f.id, f.price, f.quantity, f.at, i.feed_key FROM trade.fills f "
            "JOIN trade.orders o ON o.id = f.order_id JOIN trade.tickets t ON t.id = o.ticket_id "
            f"JOIN market.instruments i ON i.id = t.instrument_id WHERE {REAL} AND f.at < %s AND f.at > %s "
            "AND NOT EXISTS (SELECT 1 FROM practice.fills p WHERE p.fill_id = f.id) ORDER BY f.id LIMIT 10",
            (now - 3 * MINUTE, now - timedelta(days=25)),
        ).fetchall()
    for row in rows:
        minute = row["at"].astimezone(market.tz).replace(second=0, microsecond=0)
        today = minute.date() == now.astimezone(market.tz).date()
        try:
            candles = feed.minutes(row["feed_key"], minute.date(), today)
        except FeedError as error:
            return [str(error)]
        near = [c for c in candles if c[0] in (minute, minute - MINUTE)]
        if not near and now - row["at"] < timedelta(days=2):
            continue  # the feed may still be behind
        found = judge(row["price"], row["quantity"], near, settings)
        with money() as connection:
            connection.execute(
                "INSERT INTO practice.fills VALUES (%(id)s, %(now)s, %(low)s, %(high)s, %(volume)s, "
                "%(verdict)s) ON CONFLICT DO NOTHING",
                found | {"id": row["id"], "now": now},
            )
    return []


# --- where it stands --------------------------------------------------------------


def progress(connection: psycopg.Connection, config: Path) -> dict[str, Any]:
    settings = load_practice(config)
    kinds = {
        r["kind"]: r["accepted"]
        for r in connection.execute(
            "SELECT DISTINCT ON (kind) kind, accepted FROM practice.orders ORDER BY kind, id DESC"
        ).fetchall()
    }
    days = connection.execute("SELECT * FROM practice.days ORDER BY day DESC").fetchall()
    good = [
        d
        for d in days
        if d["account_read"] and d["good_minutes"] * 100 >= d["session_minutes"] * settings.least_minutes_pct
    ]
    fills = {
        r["verdict"]: r["n"]
        for r in connection.execute(
            "SELECT verdict, count(*) AS n FROM practice.fills GROUP BY verdict"
        ).fetchall()
    }
    total, true = sum(fills.values()), fills.get("true", 0)
    copied = connection.execute(
        "SELECT count(*) AS n, count(*) FILTER (WHERE accepted) AS ok FROM practice.orders "
        "WHERE order_id IS NOT NULL AND at > (SELECT max(at) FROM practice.orders) - interval '30 days'"
    ).fetchone()
    parts = [
        {
            "what": "Kinds of order the test environment accepts",
            "seen": f"{sum(kinds.get(k, False) for k in KINDS)} of {len(KINDS)}",
            "done": all(kinds.get(k) for k in KINDS) and copied["n"] == copied["ok"],
            "note": f"{copied['ok']} of {copied['n']} paper orders were accepted there too",
        },
        {
            "what": "Days on which live prices and the account could be read",
            "seen": f"{len(good)} of {settings.trading_days}",
            "done": len(good) >= settings.trading_days,
            "note": (days[0]["problem"] if days else None) or "",
        },
        {
            "what": "Paper fills at a price the market really traded at",
            "seen": f"{true} of {total}",
            "done": total >= settings.least_fills and true * 100 >= total * settings.least_true_fills_pct,
            "note": f"{settings.least_fills} or more are needed, {settings.least_true_fills_pct}% true",
        },
    ]
    return {"done": all(p["done"] for p in parts), "parts": parts}
