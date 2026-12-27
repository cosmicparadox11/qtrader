"""Turns a passed proposal into a signed ticket, and a ticket into signed orders. Nothing here sends one."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg

from qtrader import db
from qtrader.markets import Market
from qtrader.markets.rulebook import Session
from qtrader.risk.engine import Proposal
from qtrader.risk.settings import Mandate, RiskLimits
from qtrader.trading import ledger
from qtrader.trading.approvals import Signer

TICKET = (
    "SELECT t.*, i.market, i.symbol, i.currency, i.series, i.tick_size, i.lot_size, i.in_closing_auction, "
    "i.price_band_pct FROM trade.tickets t JOIN market.instruments i ON i.id = t.instrument_id "
)


def get_ticket(connection: psycopg.Connection, ticket_id: int, lock: bool = False) -> dict[str, Any]:
    row = connection.execute(
        TICKET + "WHERE t.id = %s" + (" FOR UPDATE OF t" if lock else ""), (ticket_id,)
    ).fetchone()
    if row is None:
        raise LookupError(f"there is no ticket {ticket_id}")
    return row


def is_open(market: Market, now: datetime) -> bool:
    return market.session_at(now) is Session.REGULAR


def valid_until(market: Market, limits: RiskLimits, now: datetime) -> datetime:
    """An approval lasts some minutes of trading. Given before the open, it starts counting at the open."""
    start = now if is_open(market, now) else market.next_open(now)
    return min(start + timedelta(minutes=limits.approval_minutes), market.next_close(start))


def open_ticket(
    connection: psycopg.Connection,
    signer: Signer,
    mandate: Mandate,
    limits: RiskLimits,
    home: Market,
    market: Market,
    rate: Decimal,
    instrument: dict[str, Any],
    proposal: Proposal,
    reference_price: Decimal,
    now: datetime,
    cycle_id: str | None = None,
) -> tuple[int, list[str]]:
    """Store a trade that passed its checks. The mandate decides whether it waits for the person.

    The mandate counts in the desk's own currency, and `rate` turns the stock's into that.
    """
    connection.execute("SELECT pg_advisory_xact_lock(7300005)")
    book = ledger.load_book(connection, home, now)
    reasons = mandate.outside(
        market.code,
        instrument["symbol"],
        proposal.entry * proposal.quantity * rate,
        book.invested,
        ledger.trades_today(connection, home, now),
        now.astimezone(home.tz).date(),
    )
    # A person gets until the next close to answer. After that the prices behind the idea are too old.
    expires = market.next_close(now) if reasons else valid_until(market, limits, now)
    ticket_id = connection.execute(
        "INSERT INTO trade.tickets (cycle_id, instrument_id, quantity, entry, stop, target, sessions, "
        "reference_price, status, problem, created_at, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'waiting_person', %s, %s, %s) RETURNING id",
        (
            cycle_id, instrument["id"], proposal.quantity, proposal.entry, proposal.stop, proposal.target,
            proposal.sessions, reference_price, "; ".join(reasons) or None, now, expires,
        ),
    ).fetchone()["id"]  # fmt: skip
    db.record_event(
        connection,
        "approvals",
        "ticket.opened",
        {"ticket": ticket_id, "symbol": instrument["symbol"], "waits_because": reasons}
        | proposal.model_dump(mode="json"),
    )
    if not reasons:
        _approve(connection, signer, ticket_id, "mandate", expires)
    return ticket_id, reasons


def _approve(
    connection: psycopg.Connection, signer: Signer, ticket_id: int, by: str, expires: datetime
) -> None:
    row = get_ticket(connection, ticket_id) | {"approved_by": by, "expires_at": expires}
    connection.execute(
        "UPDATE trade.tickets SET status = 'approved', approved_by = %s, expires_at = %s, signature = %s, "
        "problem = NULL WHERE id = %s",
        (by, expires, signer.ticket(row), ticket_id),
    )
    db.record_event(connection, "approvals", "ticket.approved", {"ticket": ticket_id, "by": by})


def approve_by_person(
    connection: psycopg.Connection,
    signer: Signer,
    limits: RiskLimits,
    market: Market,
    ticket_id: int,
    now: datetime,
) -> None:
    row = get_ticket(connection, ticket_id, lock=True)
    if row["status"] != "waiting_person":
        raise ValueError(f"ticket {ticket_id} is not waiting for you, it is {row['status']}")
    if now >= row["expires_at"]:
        raise ValueError(f"ticket {ticket_id} waited too long and has expired")
    _approve(connection, signer, ticket_id, "person", valid_until(market, limits, now))


def close_ticket(connection: psycopg.Connection, ticket_id: int, status: str, problem: str) -> None:
    """End a ticket that has bought nothing."""
    connection.execute(
        "UPDATE trade.tickets SET status = %s, problem = %s WHERE id = %s", (status, problem, ticket_id)
    )
    db.record_event(connection, "approvals", f"ticket.{status}", {"ticket": ticket_id, "problem": problem})


def add_order(
    connection: psycopg.Connection,
    signer: Signer,
    ticket: dict[str, Any],
    purpose: str,
    quantity: int,
    limit_price: Decimal,
    send_after: datetime,
    expires_at: datetime,
    now: datetime,
) -> str:
    """Queue one signed order. Only `qtrader watch` can send it."""
    number = connection.execute(
        "SELECT count(*) + 1 AS n FROM trade.orders WHERE ticket_id = %s", (ticket["id"],)
    ).fetchone()["n"]
    order = {
        "ticket_id": ticket["id"],
        "client_id": f"qt-{ticket['id']}-{number}-{purpose}",
        "market": ticket["market"],
        "symbol": ticket["symbol"],
        "side": "buy" if purpose == "entry" else "sell",
        "purpose": purpose,
        "quantity": quantity,
        "limit_price": limit_price,
        "send_after": send_after,
        "expires_at": expires_at,
    }
    connection.execute(
        "INSERT INTO trade.orders (ticket_id, client_id, side, purpose, quantity, limit_price, send_after, "
        "expires_at, token, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            ticket["id"], order["client_id"], order["side"], purpose, quantity, limit_price, send_after,
            expires_at, signer.order(order), now,
        ),
    )  # fmt: skip
    db.record_event(
        connection,
        "approvals",
        "order.queued",
        {"order": order["client_id"], "quantity": quantity, "limit": str(limit_price)},
    )
    return order["client_id"]


def queue_entry(
    connection: psycopg.Connection,
    signer: Signer,
    market: Market,
    ticket_id: int,
    limit_price: Decimal,
    slices: int,
    minutes_between: int,
    now: datetime,
) -> list[str]:
    """Split an approved ticket into its buy orders."""
    ticket = get_ticket(connection, ticket_id, lock=True)
    if ticket["status"] != "approved":
        raise ValueError(f"ticket {ticket_id} is {ticket['status']}, not approved")
    start = now if is_open(market, now) else market.next_open(now)
    lots, lot = ticket["quantity"] // ticket["lot_size"], ticket["lot_size"]
    slices = min(slices, lots)
    orders = []
    for number in range(slices):
        quantity = (lots // slices + (number < lots % slices)) * lot
        send_after = start + timedelta(minutes=minutes_between * number)
        orders.append(
            add_order(
                connection, signer, ticket, "entry", quantity, limit_price, send_after,
                ticket["expires_at"], now,
            )
        )  # fmt: skip
    return orders
