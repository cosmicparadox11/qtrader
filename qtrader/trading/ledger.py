"""The desk's own books: money, positions, and what is still promised to open tickets."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import psycopg

from qtrader import db
from qtrader.markets import Market, load_market
from qtrader.markets.rulebook import Product, Side
from qtrader.risk.engine import Book

PAISA = Decimal("0.01")


def in_books(amount: Decimal, rate: Decimal) -> Decimal:
    """An amount in the desk's own currency. It rounds the way Postgres does, so both books agree."""
    return (amount * rate).quantize(PAISA, ROUND_HALF_UP)


LIVE_TICKETS = """
SELECT t.*, i.market, i.symbol, i.sector, i.currency, i.tick_size, i.lot_size, i.is_synthetic,
       trade.rate(i.currency) AS rate, p.quantity AS held, p.average_price, p.average_cost,
       p.result, p.bought_at,
       q.last AS quote_last, q.at AS quote_at, b.close AS last_close,
       (SELECT count(*) FROM trade.orders o WHERE o.ticket_id = t.id AND o.purpose = 'entry') AS entry_orders,
       (SELECT COALESCE(sum(o.quantity - COALESCE(
                   (SELECT sum(f.quantity) FROM trade.fills f WHERE f.order_id = o.id), 0)), 0)
        FROM trade.orders o
        WHERE o.ticket_id = t.id AND o.purpose = 'entry' AND o.status IN ('ready', 'sending', 'open')
       ) AS on_order
FROM trade.tickets t
JOIN market.instruments i ON i.id = t.instrument_id
JOIN trade.positions p ON p.ticket_id = t.id
LEFT JOIN market.quotes q ON q.instrument_id = t.instrument_id
LEFT JOIN LATERAL (SELECT close FROM market.bars
                   WHERE instrument_id = t.instrument_id ORDER BY trading_date DESC LIMIT 1) b ON true
WHERE t.status IN ('waiting_person', 'approved', 'open')
ORDER BY t.id
"""


def start_of_day(market: Market, now: datetime) -> datetime:
    return now.astimezone(market.tz).replace(hour=0, minute=0, second=0, microsecond=0)


def live_tickets(connection: psycopg.Connection) -> list[dict[str, Any]]:
    """`rate` turns a price in the stock's currency into the desk's own."""
    rows = connection.execute(LIVE_TICKETS).fetchall()
    for row in rows:
        row["price"] = row["quote_last"] or row["last_close"]
        # Shares that may still be bought: all of them until the orders exist, then only what is unfilled.
        row["promised"] = int(row["on_order"]) if row["entry_orders"] else row["quantity"]
        if row["rate"] is None:
            raise LookupError(
                f"there is no exchange rate for {row['symbol']}, so the books cannot be added up"
            )
    return rows


def is_open(connection: psycopg.Connection) -> bool:
    return connection.execute("SELECT 1 FROM trade.cash LIMIT 1").fetchone() is not None


def open_account(connection: psycopg.Connection, home: Market, cash: Decimal, now: datetime) -> None:
    """Book the starting money, once. The books keep the currency they were opened in."""
    connection.execute("SELECT pg_advisory_xact_lock(7300004)")
    books = connection.execute("SELECT currency FROM trade.books").fetchone()
    if books and books["currency"] != home.currency:
        raise ValueError(f"the books are in {books['currency']}, so {home.code} cannot be the home market")
    if not is_open(connection):
        connection.execute("INSERT INTO trade.books (currency) VALUES (%s)", (home.currency,))
        connection.execute("INSERT INTO trade.cash (at, kind, amount) VALUES (%s, 'start', %s)", (now, cash))
        opened = {"cash": str(cash), "currency": home.currency}
        db.record_event(connection, "ledger", "account.opened", opened)


def cash_balance(connection: psycopg.Connection) -> Decimal:
    return connection.execute("SELECT COALESCE(sum(amount), 0) AS cash FROM trade.cash").fetchone()["cash"]


def active_halts(connection: psycopg.Connection, now: datetime) -> list[dict[str, Any]]:
    return connection.execute(
        "SELECT * FROM risk.halts WHERE ended_by IS NULL AND (ends_at IS NULL OR ends_at > %s) ORDER BY id",
        (now,),
    ).fetchall()


def equity(connection: psycopg.Connection) -> tuple[Decimal, Decimal]:
    """Cash, and cash plus the shares at their latest price."""
    cash = cash_balance(connection)
    held = sum(
        (t["held"] * t["price"] * t["rate"] for t in live_tickets(connection) if t["held"]), Decimal(0)
    )
    return cash, (cash + held).quantize(PAISA)


def load_book(
    connection: psycopg.Connection, home: Market, now: datetime, leaving_out: int | None = None
) -> Book:
    """All in the home market's currency.

    `leaving_out` skips one ticket, so that it can be checked again without counting against itself.
    """
    cash, total = equity(connection)
    promised = invested = Decimal(0)
    by_sector: dict[str, Decimal] = {}
    symbols = []
    for ticket in live_tickets(connection):
        if ticket["id"] == leaving_out:
            continue
        value, market = ticket["entry"] * ticket["promised"], load_market(ticket["market"])
        if value:
            cost = market.cost(Side.BUY, Product.DELIVERY, ticket["entry"], ticket["promised"])
            promised += (value + cost.total) * ticket["rate"]
        value = (value + ticket["held"] * (ticket["price"] or 0)) * ticket["rate"]
        invested += value
        by_sector[ticket["sector"]] = by_sector.get(ticket["sector"], Decimal(0)) + value
        symbols.append(ticket["symbol"])
    orders = connection.execute(
        "SELECT count(*) AS n FROM trade.orders WHERE created_at >= %s AND ticket_id IS DISTINCT FROM %s",
        (start_of_day(home, now), leaving_out),
    ).fetchone()["n"]
    return Book(
        currency=home.currency,
        equity=total,
        cash_free=(cash - promised).quantize(PAISA),
        invested=invested.quantize(PAISA),
        by_sector={k: v.quantize(PAISA) for k, v in by_sector.items()},
        live_symbols=symbols,
        orders_today=orders,
        halts=[f"new trades are halted: {halt['reason']}" for halt in active_halts(connection, now)],
    )


def trades_today(connection: psycopg.Connection, home: Market, now: datetime) -> int:
    return connection.execute(
        "SELECT count(*) AS n FROM trade.tickets WHERE created_at >= %s AND approved_by IS NOT NULL",
        (start_of_day(home, now),),
    ).fetchone()["n"]


def mismatches(connection: psycopg.Connection, broker: Any) -> list[str]:
    """Where our books and the broker's disagree. Call it when no order is being sent."""
    ours = connection.execute(
        "SELECT i.market, i.symbol, sum(p.quantity) AS n FROM trade.positions p "
        "JOIN market.instruments i ON i.id = p.instrument_id GROUP BY i.market, i.symbol "
        "HAVING sum(p.quantity) <> 0"
    ).fetchall()
    mine = {(r["market"], r["symbol"]): int(r["n"]) for r in ours}
    theirs = broker.positions()
    found = [
        f"{symbol}: our books hold {mine.get((market, symbol), 0)}, "
        f"the broker holds {theirs.get((market, symbol), 0)}"
        for market, symbol in sorted(mine.keys() | theirs.keys())
        if mine.get((market, symbol), 0) != theirs.get((market, symbol), 0)
    ]
    cash = cash_balance(connection)
    if cash != broker.cash():
        found.append(f"cash: our books say {cash:,.2f}, the broker says {broker.cash():,.2f}")
    return found
