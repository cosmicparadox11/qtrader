"""Sends orders, and works out what happened to them after a crash. Runs only inside `qtrader watch`.

Sending takes three separate steps: write "sending", ask the broker, write the broker's answer. If the program
dies in between, `recover` finds the order marked "sending" and asks the broker what happened to it. It never
sends one again without asking first.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from qtrader import db
from qtrader.markets import Market, load_market
from qtrader.markets.checks import Instrument, OrderRequest, check_order
from qtrader.markets.rulebook import Product, Side
from qtrader.risk.settings import RiskLimits
from qtrader.tools.bars import DataProblem
from qtrader.trading import ledger, rates, rulecheck
from qtrader.trading.approvals import Signer
from qtrader.trading.broker import Broker, BrokerDown
from qtrader.trading.tickets import close_ticket, get_ticket, is_open


class NotYet(Exception):
    """The order may go out later, so it stays in the queue until it expires."""


def money():
    return db.connect(role="qtrader_money")


class OrderSystem:
    def __init__(
        self,
        broker: Broker,
        signer: Signer,
        limits: RiskLimits,
        clock: Callable[[], datetime],
        halt_file: Path,
        home: Market,
        config: Path,
    ):
        self.broker, self.signer, self.limits, self.clock = broker, signer, limits, clock
        self.halt_file, self.home, self.config = halt_file, home, config

    @property
    def halted(self) -> bool:
        return self.halt_file.exists()

    # --- sending ----------------------------------------------------------

    def send_due(self) -> None:
        """Send what is due, sales first. While the kill switch is on, only sales the person asked for."""
        with money() as connection:
            due = connection.execute(
                "SELECT id FROM trade.orders WHERE status = 'ready' AND send_after <= %s "
                "AND (purpose = 'person' OR NOT %s) ORDER BY (purpose = 'entry'), send_after, id",
                (self.clock(), self.halted),
            ).fetchall()
        for row in due:
            self._send(row["id"])

    def _send(self, order_id: int) -> None:
        now = self.clock()
        with money() as connection:
            order = self._load(connection, order_id)
            if order["status"] != "ready":
                return
            try:
                problems = self._problems(connection, order, now)
            except NotYet:
                return
            if problems:
                late = now >= order["expires_at"]
                self._finish(connection, order, "expired" if late else "refused", "; ".join(problems))
                return
            connection.execute(
                "UPDATE trade.orders SET status = 'sending', sent_at = %s WHERE id = %s", (now, order_id)
            )
            db.record_event(connection, "orders", "order.sending", {"order": order["client_id"]})
        try:
            broker_id = self.broker.submit(
                order["client_id"], order["market"], order["symbol"], order["side"], order["quantity"],
                order["limit_price"],
            )  # fmt: skip
        except BrokerDown:
            return  # still marked "sending", so `recover` will ask what happened
        self._accepted(order_id, broker_id)

    def _accepted(self, order_id: int, broker_id: str) -> None:
        with money() as connection:
            connection.execute(
                "UPDATE trade.orders SET status = 'open', broker_id = %s "
                "WHERE id = %s AND status = 'sending'",
                (broker_id, order_id),
            )

    @staticmethod
    def _load(connection: Any, order_id: int) -> dict[str, Any]:
        order = connection.execute(
            "SELECT o.*, i.market, i.symbol FROM trade.orders o JOIN trade.tickets t ON t.id = o.ticket_id "
            "JOIN market.instruments i ON i.id = t.instrument_id WHERE o.id = %s FOR UPDATE OF o",
            (order_id,),
        ).fetchone()
        return order

    def _problems(self, connection: Any, order: dict[str, Any], now: datetime) -> list[str]:
        """Everything wrong with this order at the moment of sending. Raises NotYet if waiting may help."""
        ticket = get_ticket(connection, order["ticket_id"], lock=True)
        if not self.signer.order_is_genuine(order):
            return ["the order is not the one that was approved"]
        if not self.signer.ticket_is_genuine(ticket):
            return ["the ticket is not the one that was approved"]
        if now >= order["expires_at"]:
            return ["the approval ran out before the order could be sent"]
        market = load_market(order["market"])
        if not is_open(market, now):
            raise NotYet
        quote = connection.execute(
            "SELECT * FROM market.quotes WHERE instrument_id = %s", (ticket["instrument_id"],)
        ).fetchone()
        if quote is None or now - quote["at"] > timedelta(seconds=self.limits.quote_age_seconds):
            raise NotYet
        if order["purpose"] == "entry":
            try:
                rates.recent(connection, ticket["currency"], self.home, now, self.config)
            except DataProblem:
                raise NotYet from None
            stock = connection.execute(
                "SELECT market, symbol, is_synthetic FROM market.instruments WHERE id = %s",
                (ticket["instrument_id"],),
            ).fetchone()
            checked, against = rulecheck.not_today(connection, stock, now)
            if not checked:
                raise NotYet
            if against:
                return against
        sent = connection.execute(
            "SELECT count(*) AS n FROM trade.orders WHERE sent_at > %s", (now - timedelta(seconds=1),)
        ).fetchone()["n"]
        if sent >= market.order_rules.max_orders_per_second:
            raise NotYet

        # Shares that another sale is already taking cannot be sold twice.
        held = connection.execute(
            "SELECT p.quantity - COALESCE((SELECT sum(o.quantity) FROM trade.orders o "
            "  WHERE o.ticket_id = p.ticket_id AND o.side = 'sell' AND o.status IN ('sending', 'open')), 0) "
            "AS n FROM trade.positions p WHERE ticket_id = %s",
            (ticket["id"],),
        ).fetchone()["n"]
        stock = Instrument(
            symbol=order["symbol"],
            currency=ticket["currency"],
            tick_size=ticket["tick_size"],
            series=ticket["series"],
            previous_close=quote["previous_close"],
            price_band=quote["band_low"] and (quote["band_low"], quote["band_high"]),
            in_closing_auction=ticket["in_closing_auction"],
            lot_size=ticket["lot_size"],
        )
        request = OrderRequest(
            Side(order["side"]),
            Product.DELIVERY,
            "limit",
            order["quantity"],
            order["limit_price"],
            held,
            sent,
        )
        problems = check_order(market, stock, request, now)
        if order["purpose"] == "entry":
            problems += self._entry_problems(connection, ticket, order, quote, now)
        return problems

    def _entry_problems(
        self, connection: Any, ticket: dict, order: dict, quote: dict, now: datetime
    ) -> list[str]:
        limits, problems = self.limits, []
        problems += [f"new trades are halted: {h['reason']}" for h in ledger.active_halts(connection, now)]
        if ticket["status"] not in ("approved", "open"):
            problems.append(f"the ticket is {ticket['status']}")
        total = connection.execute(
            "SELECT sum(quantity) AS n FROM trade.orders WHERE ticket_id = %s AND purpose = 'entry' "
            "AND status IN ('ready', 'sending', 'open', 'filled')",
            (ticket["id"],),
        ).fetchone()["n"]
        if total > ticket["quantity"]:
            problems.append(f"its orders add up to {total}, and {ticket['quantity']} were approved")
        if order["limit_price"] > ticket["entry"]:
            problems.append(f"the limit {order['limit_price']} is above the approved {ticket['entry']}")
        moved = abs(quote["last"] / ticket["reference_price"] - 1) * 100
        if moved > limits.approval_move_pct:
            problems.append(
                f"the price moved {moved:.2f}% since the approval, "
                f"and the limit is {limits.approval_move_pct}%"
            )
        distance = abs(order["limit_price"] / quote["last"] - 1) * 100
        if distance > limits.limit_distance_pct:
            problems.append(f"the limit is {distance:.2f}% from the price")
        return problems

    # --- after sending ----------------------------------------------------

    def recover(self) -> None:
        """For orders cut off while being sent: ask the broker, and only then decide."""
        with money() as connection:
            rows = connection.execute(
                "SELECT id, client_id FROM trade.orders WHERE status = 'sending' ORDER BY id"
            ).fetchall()
        for row in rows:
            try:
                found = self.broker.find(row["client_id"])
            except BrokerDown:
                continue
            if found:
                self._accepted(row["id"], found.id)
                continue
            with money() as connection:  # it never arrived, so it goes back in the queue and is checked again
                connection.execute(
                    "UPDATE trade.orders SET status = 'ready', sent_at = NULL "
                    "WHERE id = %s AND status = 'sending'",
                    (row["id"],),
                )

    def sync(self) -> None:
        """Copy what the broker did into our own books."""
        with money() as connection:
            rows = connection.execute(
                "SELECT id, client_id FROM trade.orders WHERE status = 'open' ORDER BY id"
            ).fetchall()
        for row in rows:
            try:
                found = self.broker.find(row["client_id"])
            except BrokerDown:
                continue
            with money() as connection:
                order = self._load(connection, row["id"])
                if found is None or order["status"] != "open":
                    continue
                self._book_fills(connection, order, found.fills)
                if found.status != "open":
                    self._finish(connection, order, found.status, None)

    @staticmethod
    def _book_fills(connection: Any, order: dict, fills: list) -> None:
        for fill in fills:
            new = connection.execute(
                "INSERT INTO trade.fills (order_id, broker_fill_id, quantity, price, charges, rate, at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (broker_fill_id) DO NOTHING RETURNING id",
                (order["id"], fill.id, fill.quantity, fill.price, fill.charges, fill.rate, fill.at),
            ).fetchone()
            if new is None:
                continue
            value = ledger.in_books(fill.price * fill.quantity, fill.rate)
            signed = value if order["side"] == "sell" else -value
            charges = ledger.in_books(fill.charges, fill.rate)
            for kind, amount in (("trade", signed), ("charges", -charges)):
                connection.execute(
                    "INSERT INTO trade.cash (at, kind, amount, fill_id) VALUES (%s, %s, %s, %s)",
                    (fill.at, kind, amount, new["id"]),
                )
            connection.execute(
                "UPDATE trade.tickets SET status = 'open' WHERE id = %s AND status = 'approved'",
                (order["ticket_id"],),
            )
            db.record_event(
                connection,
                "ledger",
                "fill.booked",
                {
                    "order": order["client_id"],
                    "quantity": fill.quantity,
                    "price": str(fill.price),
                    "charges": str(fill.charges),
                    "rate": str(fill.rate),
                },
            )

    @staticmethod
    def _finish(connection: Any, order: dict, status: str, problem: str | None) -> None:
        """Close an order, and its ticket too when nothing is left to buy or sell."""
        connection.execute(
            "UPDATE trade.orders SET status = %s, problem = %s WHERE id = %s", (status, problem, order["id"])
        )
        event = {"order": order["client_id"]} | ({"problem": problem} if problem else {})
        db.record_event(connection, "orders", f"order.{status}", event)
        left = connection.execute(
            "SELECT p.quantity, p.bought_at, t.status, EXISTS (SELECT 1 FROM trade.orders o "
            "  WHERE o.ticket_id = t.id AND o.status IN ('ready', 'sending', 'open')) AS active "
            "FROM trade.positions p JOIN trade.tickets t ON t.id = p.ticket_id WHERE p.ticket_id = %s",
            (order["ticket_id"],),
        ).fetchone()
        if left["active"] or left["quantity"] or left["status"] not in ("approved", "open"):
            return
        if left["bought_at"]:
            connection.execute(
                "UPDATE trade.tickets SET status = 'closed' WHERE id = %s", (order["ticket_id"],)
            )
            db.record_event(connection, "ledger", "ticket.closed", {"ticket": order["ticket_id"]})
        else:
            close_ticket(connection, order["ticket_id"], status, problem or "nothing was bought")

    def expire(self) -> None:
        """Cancel what has outlived its approval: entries after some minutes, sales at the close."""
        now = self.clock()
        with money() as connection:
            late = connection.execute(
                "SELECT broker_id FROM trade.orders WHERE status = 'open' AND expires_at <= %s", (now,)
            ).fetchall()
            unused = connection.execute(
                "SELECT t.id FROM trade.tickets t WHERE t.expires_at <= %s AND (t.status = 'waiting_person' "
                "OR t.status = 'approved' AND NOT EXISTS "
                "  (SELECT 1 FROM trade.orders o WHERE o.ticket_id = t.id)) FOR UPDATE",
                (now,),
            ).fetchall()
            for ticket in unused:
                close_ticket(connection, ticket["id"], "expired", "the approval ran out")
        try:
            for order in late:
                self.broker.cancel(order["broker_id"])
        except BrokerDown:
            return
        if late:
            self.sync()

    def cancel(self, purposes: tuple[str, ...], reason: str, ticket_id: int | None = None) -> bool:
        """Cancel waiting and open orders. False if the broker did not answer, so some may still be live."""
        with money() as connection:
            rows = connection.execute(
                "SELECT id, client_id, status, broker_id FROM trade.orders WHERE status IN ('ready', 'open') "
                "AND purpose = ANY(%s) AND (%s::bigint IS NULL OR ticket_id = %s) ORDER BY id",
                (list(purposes), ticket_id, ticket_id),
            ).fetchall()
            for row in rows:
                if row["status"] == "ready":
                    self._finish(connection, self._load(connection, row["id"]), "cancelled", reason)
        try:
            for row in rows:
                if row["status"] == "open":
                    self.broker.cancel(row["broker_id"])
        except BrokerDown:
            return False
        self.sync()  # an order can fill just before its cancellation arrives
        return True
