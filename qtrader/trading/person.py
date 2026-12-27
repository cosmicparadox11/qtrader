"""What only the person may do: approve or refuse a trade, sell, halt and resume.

The terminal commands and the controls page call these. No agent tool does.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg

from qtrader import db
from qtrader.markets import load_market
from qtrader.risk.settings import load_limits
from qtrader.trading import ledger, tickets
from qtrader.trading.approvals import Signer
from qtrader.trading.orders import money


def approve(connection: psycopg.Connection, root: Path, config: Path, ticket_id: int, now: datetime) -> None:
    ticket = tickets.get_ticket(connection, ticket_id)
    signer, market = Signer(root), load_market(ticket["market"])
    tickets.approve_by_person(connection, signer, load_limits(config), market, ticket_id, now)
    # The person approved the entry price itself, so that is the limit, in one order.
    tickets.queue_entry(connection, signer, market, ticket_id, ticket["entry"], 1, 0, now)


def refuse(connection: psycopg.Connection, ticket_id: int) -> None:
    row = tickets.get_ticket(connection, ticket_id, lock=True)
    if row["status"] != "waiting_person":
        raise ValueError(f"ticket {ticket_id} is not waiting for you, it is {row['status']}")
    tickets.close_ticket(connection, ticket_id, "refused", "you said no")


def close(symbol: str) -> int:
    """Ask the watch to sell a stock. Returns how many trades it will close."""
    with money() as connection:
        rows = connection.execute(
            "UPDATE trade.tickets t SET close_requested = true FROM market.instruments i "
            "WHERE i.id = t.instrument_id AND i.symbol = %s AND t.status = 'open' RETURNING t.id",
            (symbol.upper(),),
        ).fetchall()
        for row in rows:
            db.record_event(connection, "person", "ticket.close_requested", {"ticket": row["id"]})
    return len(rows)


def halt(root: Path) -> None:
    (root / "HALT").touch()


def halted_because(connection: psycopg.Connection, root: Path, now: datetime) -> list[dict[str, Any]]:
    """Every halt in force. The kill switch has no id."""
    found = [{"id": h["id"], "reason": h["reason"]} for h in ledger.active_halts(connection, now)]
    return found + ([{"id": None, "reason": "the kill switch is on"}] if (root / "HALT").exists() else [])


def resume(root: Path, seen: list[dict[str, Any]], now: datetime) -> None:
    """End exactly the halts the person was shown. One that began a moment ago stays."""
    with money() as connection:
        connection.execute(
            "UPDATE risk.halts SET ended_by = 'person', ends_at = %s WHERE id = ANY(%s) AND ended_by IS NULL",
            (now, [h["id"] for h in seen if h["id"] is not None]),
        )
        db.record_event(connection, "person", "halt.ended", {"reasons": [h["reason"] for h in seen]})
    if any(h["id"] is None for h in seen):
        (root / "HALT").unlink(missing_ok=True)
