"""Guards what the desk owns: sells at the stop, the target or the time limit, and halts trading after losses.

There is no AI in here. The exits were approved together with the entry, so they need no further approval.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import ROUND_UP, Decimal
from typing import Any

from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.markets import Market, load_market
from qtrader.risk.engine import on_tick
from qtrader.trading import ledger
from qtrader.trading.orders import OrderSystem, money
from qtrader.trading.tickets import add_order, get_ticket, is_open

EXITS = ("stop", "target", "time", "person")


class Sentinel:
    def __init__(self, system: OrderSystem, home: Market):
        self.system, self.home = system, home
        self.unguarded: list[str] = []  # stocks held right now with no fresh price to guard them by

    def guard(self) -> None:
        now, self.unguarded = self.system.clock(), []
        with money() as connection:
            held = [t for t in ledger.live_tickets(connection) if t["held"] > 0]
            quotes = {
                q["instrument_id"]: q for q in connection.execute("SELECT * FROM market.quotes").fetchall()
            }
        oldest = now - timedelta(seconds=self.system.limits.quote_age_seconds)
        for ticket in held:
            market, quote = load_market(ticket["market"]), quotes.get(ticket["instrument_id"])
            if not is_open(market, now):
                continue
            if quote is None or quote["at"] < oldest:
                self.unguarded.append(ticket["symbol"])
                continue
            reason = self._exit_reason(ticket, quote, market, now)
            if reason and (reason == "person" or not self.system.halted):
                self._exit(ticket, quote, market, reason, now)

    @staticmethod
    def _exit_reason(ticket: dict, quote: dict, market: Market, now: datetime) -> str | None:
        if ticket["close_requested"]:
            return "person"
        if quote["last"] <= ticket["stop"]:
            return "stop"
        if quote["last"] >= ticket["target"]:
            return "target"
        bought = ticket["bought_at"].astimezone(market.tz).date()
        held_for = market.sessions_since(bought, now.astimezone(market.tz).date())
        return "time" if held_for >= ticket["sessions"] else None

    def _exit(self, ticket: dict, quote: dict, market: Market, reason: str, now: datetime) -> None:
        with money() as connection:
            active = connection.execute(
                "SELECT purpose, status, limit_price FROM trade.orders "
                "WHERE ticket_id = %s AND side = 'sell' AND status IN ('ready', 'sending', 'open')",
                (ticket["id"],),
            ).fetchone()
        if active:
            urgent = reason != "target"
            too_high = active["status"] == "open" and active["limit_price"] > quote["bid"]
            if active["purpose"] == reason and not (urgent and too_high):
                return  # it is on its way
        # Clear the way: no more buying, and no older sale that could sell the same shares twice.
        if not self.system.cancel(("entry", *EXITS), f"selling: {reason}", ticket["id"]):
            return  # the broker did not answer, so try again on the next round
        with money() as connection:
            row = get_ticket(connection, ticket["id"], lock=True)
            left = connection.execute(
                "SELECT p.quantity, EXISTS (SELECT 1 FROM trade.orders o WHERE o.ticket_id = p.ticket_id "
                "  AND o.status IN ('ready', 'sending', 'open')) AS busy "
                "FROM trade.positions p WHERE p.ticket_id = %s",
                (ticket["id"],),
            ).fetchone()
            if left["quantity"] <= 0 or left["busy"]:
                return
            price = ticket["target"] if reason == "target" else self._sell_now(quote, row["tick_size"])
            add_order(
                connection, self.system.signer, row, reason, left["quantity"], price, now,
                market.next_close(now), now,
            )  # fmt: skip

    def _sell_now(self, quote: dict, tick: Decimal) -> Decimal:
        """Low enough to sell at once. This stands in for a market order, which an algo may not send."""
        lowest = max((quote["band_low"] or 0) / tick, Decimal(1)).to_integral_value(ROUND_UP) * tick
        wanted = quote["bid"] * (1 - self.system.limits.limit_distance_pct / 100)
        return max(on_tick(wanted, tick), lowest)

    # --- losses -----------------------------------------------------------

    def check_losses(self) -> None:
        """Store the equity, and stop new trades after a bad day or a long fall."""
        now, limits = self.system.clock(), self.system.limits
        today = ledger.start_of_day(self.home, now)
        with money() as connection:
            cash, equity = ledger.equity(connection)
            connection.execute(
                "INSERT INTO trade.equity (at, cash, equity) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                (now, cash, equity),
            )
            row = connection.execute(
                "SELECT (SELECT equity FROM trade.equity WHERE at < %s ORDER BY at DESC LIMIT 1) AS before,"
                " (SELECT max(equity) FROM trade.equity WHERE at >= COALESCE("
                "   (SELECT max(ends_at) FROM risk.halts WHERE kind = 'drawdown' AND ended_by IS NOT NULL),"
                "   '-infinity')) AS peak",
                (today,),
            ).fetchone()
            active = {halt["kind"] for halt in ledger.active_halts(connection, now)}
            before = row["before"] or limits.starting_cash
            lost, fallen = self._down(before, equity), self._down(row["peak"], equity)
            new = False
            if lost >= limits.daily_loss_halt_pct and "daily_loss" not in active:
                until = ledger.start_of_day(self.home, today + timedelta(hours=36))
                self._halt(connection, "daily_loss", f"down {lost:.2f}% today", now, until)
                new = True
            if fallen >= limits.drawdown_halt_pct and "drawdown" not in active:
                self._halt(connection, "drawdown", f"down {fallen:.2f}% from the peak", now, None)
                new = True
        if new:
            self.system.cancel(("entry",), "new trades are halted")

    @staticmethod
    def _down(before: Decimal, after: Decimal) -> Decimal:
        return (1 - after / before) * 100 if before > 0 else Decimal(0)

    @staticmethod
    def _halt(connection: Any, kind: str, reason: str, now: datetime, until: datetime | None) -> int:
        row = connection.execute(
            "INSERT INTO risk.halts (kind, reason, began_at, ends_at) VALUES (%s, %s, %s, %s) RETURNING id",
            (kind, reason, now, until),
        ).fetchone()
        db.record_event(connection, "sentinel", f"halt.{kind}", {"reason": reason})
        return row["id"]

    def _both_books(self, connection: Any, found: list[str]) -> dict[str, Any]:
        """What each side says at this moment, for whoever has to find the cause."""
        broker, orders = self.system.broker, []
        rows = connection.execute(
            "SELECT o.*, i.symbol FROM trade.orders o JOIN trade.tickets t ON t.id = o.ticket_id "
            "JOIN market.instruments i ON i.id = t.instrument_id ORDER BY o.id DESC LIMIT 20"
        ).fetchall()
        for row in rows:
            ours = connection.execute(
                "SELECT broker_fill_id AS id, quantity, price, charges, rate, at FROM trade.fills "
                "WHERE order_id = %s ORDER BY id",
                (row["id"],),
            ).fetchall()
            theirs = broker.find(row["client_id"])
            orders.append(
                {
                    "client_id": row["client_id"],
                    "symbol": row["symbol"],
                    "side": row["side"],
                    "quantity": row["quantity"],
                    "our_status": row["status"],
                    "our_fills": [self._plain(f) for f in ours],
                    "broker_status": theirs.status if theirs else "unknown to the broker",
                    "broker_fills": [self._plain(vars(f)) for f in theirs.fills] if theirs else [],
                }
            )
        return {
            "differences": found,
            "our_cash": str(ledger.cash_balance(connection)),
            "broker_cash": str(broker.cash()),
            "broker_positions": {symbol: n for (_, symbol), n in sorted(broker.positions().items())},
            "orders": orders,
        }

    @staticmethod
    def _plain(fill: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": fill["id"],
            "quantity": fill["quantity"],
            "price": f"{fill['price']:.2f}",
            "charges": f"{fill['charges']:.2f}",
            **({"exchange_rate": str(fill["rate"].normalize())} if fill["rate"] != 1 else {}),
            "at": fill["at"].isoformat(timespec="seconds"),
        }

    def reconcile(self) -> list[str]:
        """Compare our books with the broker's. If they still differ after asking twice, halt."""
        for _ in range(2):
            self.system.sync()
            with money() as connection:
                found = ledger.mismatches(connection, self.system.broker)
            if not found:
                return []
        now = self.system.clock()
        with money() as connection:
            if "mismatch" not in {halt["kind"] for halt in ledger.active_halts(connection, now)}:
                halt = self._halt(connection, "mismatch", "; ".join(found), now, None)
                connection.execute(
                    "INSERT INTO ops.incidents (halt_id, opened_at, facts) VALUES (%s, %s, %s)",
                    (halt, now, Jsonb(self._both_books(connection, found))),
                )
        self.system.cancel(("entry",), "our books and the broker's differ")
        return found
