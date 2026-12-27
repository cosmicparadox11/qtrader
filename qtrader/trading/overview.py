"""What the desk owns, owes and waits for, in one place. Only reads."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import psycopg

from qtrader.markets import Market, load_market
from qtrader.risk.engine import trim
from qtrader.trading import ledger
from qtrader.watch import is_running


def overview(connection: psycopg.Connection, home: Market, now: datetime) -> dict[str, Any]:
    cash, equity = ledger.equity(connection)
    trades = []
    for ticket in ledger.live_tickets(connection):
        market = load_market(ticket["market"])
        trade = {
            "ticket": ticket["id"],
            "symbol": ticket["symbol"],
            "status": "waits for you" if ticket["status"] == "waiting_person" else ticket["status"],
            "quantity": ticket["quantity"],
            "held": int(ticket["held"]),
            **{name: str(trim(ticket[name])) for name in ("entry", "stop", "target")},
        }
        if ticket["currency"] != home.currency:
            trade["currency"] = ticket["currency"]
        if ticket["held"]:
            trade["average_price"] = str(trim(ticket["average_price"]))
            trade["price"] = str(trim(ticket["price"]))
        elif ticket["status"] != "open":
            trade["until"] = ticket["expires_at"].astimezone(market.tz).isoformat(timespec="minutes")
        if ticket["problem"]:
            trade["because"] = ticket["problem"]
        if ticket["is_synthetic"]:
            trade["made_up"] = True
        trades.append(trade)
    return {
        "watch_running": is_running(connection, now),
        "money": f"simulated {home.currency}",
        "books_open": ledger.is_open(connection),  # the watch opens them when it first runs
        "cash": f"{cash:,.2f}",
        "equity": f"{equity:,.2f}",
        "trades": trades,
        "halts": [halt["reason"] for halt in ledger.active_halts(connection, now)],
    }
