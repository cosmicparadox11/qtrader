"""What the desk needs from a broker, and the built-in paper broker.

The paper broker keeps its own books and commits in its own transactions, like a separate company. So the desk
can crash between the two sets of books, and tests can show that nothing is lost when it does.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

from qtrader import db
from qtrader.markets import load_market
from qtrader.markets.rulebook import Product, Side

PAISA = Decimal("0.01")


class BrokerDown(RuntimeError):
    """The broker did not answer, so what happened to the last request is not known."""


@dataclass(frozen=True)
class Fill:
    id: str
    quantity: int
    price: Decimal
    charges: Decimal
    rate: Decimal  # what one unit of the stock's currency was worth in the desk's own
    at: datetime


@dataclass(frozen=True)
class BrokerOrder:
    id: str
    status: str  # open, filled or cancelled
    fills: list[Fill] = field(default_factory=list)


class Broker(Protocol):
    def submit(
        self, client_id: str, market: str, symbol: str, side: str, quantity: int, limit: Decimal
    ) -> str: ...
    def find(self, client_id: str) -> BrokerOrder | None: ...
    def cancel(self, broker_id: str) -> None: ...
    def positions(self) -> dict[tuple[str, str], int]: ...
    def cash(self) -> Decimal: ...


class PaperBroker:
    """Simulated money and real prices. An order fills in full once the market reaches its limit.

    The account is in the desk's own currency. A trade abroad changes money at the latest rate, less what a
    bank would keep.
    """

    def __init__(
        self,
        starting_cash: Decimal,
        slippage_pct: Decimal,
        conversion_pct: Decimal,
        quote_age: int,
        clock: Callable[[], datetime],
    ):
        self.starting_cash, self.slippage, self.clock = starting_cash, slippage_pct / 100, clock
        self.conversion = conversion_pct / 100
        self.quote_age = timedelta(seconds=quote_age)

    @staticmethod
    def _connect():
        return db.connect(role="qtrader_money")

    def submit(
        self, client_id: str, market: str, symbol: str, side: str, quantity: int, limit: Decimal
    ) -> str:
        with self._connect() as connection:
            row = connection.execute(
                "INSERT INTO paper.orders (client_id, market, symbol, side, quantity, limit_price, at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (client_id, market, symbol, side, quantity, limit, self.clock()),
            ).fetchone()
        return str(row["id"])

    def find(self, client_id: str) -> BrokerOrder | None:
        with self._connect() as connection:
            order = connection.execute(
                "SELECT id, status FROM paper.orders WHERE client_id = %s", (client_id,)
            ).fetchone()
            if order is None:
                return None
            fills = connection.execute(
                "SELECT * FROM paper.fills WHERE order_id = %s ORDER BY id", (order["id"],)
            ).fetchall()
        done = [
            Fill(f"paper-{f['id']}", f["quantity"], f["price"], f["charges"], f["rate"], f["at"])
            for f in fills
        ]
        return BrokerOrder(str(order["id"]), order["status"], done)

    def cancel(self, broker_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE paper.orders SET status = 'cancelled' WHERE id = %s AND status = 'open'",
                (int(broker_id),),
            )

    def positions(self) -> dict[tuple[str, str], int]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT market, symbol, sum(CASE side WHEN 'buy' THEN f.quantity ELSE -f.quantity END) AS n "
                "FROM paper.fills f JOIN paper.orders o ON o.id = f.order_id GROUP BY market, symbol"
            ).fetchall()
        return {(r["market"], r["symbol"]): int(r["n"]) for r in rows if r["n"]}

    def cash(self) -> Decimal:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT COALESCE(sum(CASE side WHEN 'buy' THEN -1 ELSE 1 END "
                "  * round(f.quantity * f.price * f.rate, 2) - round(f.charges * f.rate, 2)), 0) AS moved "
                "FROM paper.fills f JOIN paper.orders o ON o.id = f.order_id"
            ).fetchone()
        return self.starting_cash + row["moved"]

    def match(self) -> None:
        """Fill what the latest prices allow. A real broker does this by itself."""
        now = self.clock()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT o.*, q.bid, q.ask, trade.rate(i.currency) AS rate, "
                "  i.currency = (SELECT currency FROM trade.books) AS at_home FROM paper.orders o "
                "JOIN market.instruments i ON i.market = o.market AND i.symbol = o.symbol "
                "JOIN market.quotes q ON q.instrument_id = i.id "
                "WHERE o.status = 'open' AND q.at >= %s ORDER BY o.id FOR UPDATE OF o",
                (now - self.quote_age,),
            ).fetchall()
            for order in rows:
                self._fill(connection, order, now)

    def _fill(self, connection, order: dict, now: datetime) -> None:
        side, limit = Side(order["side"]), order["limit_price"]
        if side is Side.BUY:
            if order["ask"] > limit:
                return
            price = min(limit, order["ask"] * (1 + self.slippage))
        else:
            if order["bid"] < limit:
                return
            price = max(limit, order["bid"] * (1 - self.slippage))
        price = price.quantize(PAISA)
        market, rate = load_market(order["market"]), order["rate"]
        if not order["at_home"]:
            rate *= 1 + self.conversion if side is Side.BUY else 1 - self.conversion
        cost = market.cost(side, Product.DELIVERY, price, order["quantity"])
        charges = cost.total
        if side is Side.SELL and self._sold_today(connection, order, market, now):
            charges -= cost.depository  # charged once per stock per day, however many orders
        connection.execute(
            "INSERT INTO paper.fills (order_id, quantity, price, charges, rate, at) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (order["id"], order["quantity"], price, charges, rate.quantize(Decimal("0.000001")), now),
        )
        connection.execute("UPDATE paper.orders SET status = 'filled' WHERE id = %s", (order["id"],))

    @staticmethod
    def _sold_today(connection, order: dict, market, now: datetime) -> bool:
        day = now.astimezone(market.tz).replace(hour=0, minute=0, second=0, microsecond=0)
        row = connection.execute(
            "SELECT 1 FROM paper.fills f JOIN paper.orders o ON o.id = f.order_id "
            "WHERE o.side = 'sell' AND o.market = %s AND o.symbol = %s AND f.at >= %s LIMIT 1",
            (order["market"], order["symbol"], day),
        ).fetchone()
        return row is not None
