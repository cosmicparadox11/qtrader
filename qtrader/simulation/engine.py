"""The accounts of the simulation, moved forward one trading day at a time. No database and no clock.

Whoever chooses sees only the days up to a close. What they choose is bought at the next opening. All accounts
follow the same rules for size, stop and time, so only the choosing differs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

import numpy as np

from qtrader.forecast.features import Stock, mean
from qtrader.markets import Market
from qtrader.markets.rulebook import Product, Side

PAISA = Decimal("0.01")


def paise(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(PAISA)


class Table:
    """Prices as tables, one row per trading day and one column per stock. nan where a stock did not trade."""

    def __init__(self, stocks: Sequence[Stock], sectors: dict[str, str], days: Sequence[int]):
        self.stocks, self.sectors = list(stocks), sectors
        self.days = np.array(sorted(days))
        self.symbols = [s.symbol for s in stocks]
        self.column = {name: i for i, name in enumerate(self.symbols)}
        shape = (len(self.days), len(stocks))
        self.open, self.high, self.low, self.close = (np.full(shape, np.nan) for _ in range(4))
        self.range = np.full(shape, np.nan)  # the usual range of a day, in money
        self.average_50, self.average_200, self.half_year = (np.full(shape, np.nan) for _ in range(3))
        for i, s in enumerate(stocks):
            place = np.searchsorted(self.days, s.days)
            known = (place < len(self.days)) & (self.days[np.minimum(place, len(self.days) - 1)] == s.days)
            before = np.concatenate([[np.nan], s.close[:-1]])
            true = np.fmax(s.high - s.low, np.fmax(np.abs(s.high - before), np.abs(s.low - before)))
            past = np.full(len(s), np.nan)
            past[126:] = s.close[126:] / s.close[:-126] - 1
            columns = {
                "open": s.open, "high": s.high, "low": s.low, "close": s.close, "range": mean(true, 14),
                "average_50": mean(s.close, 50), "average_200": mean(s.close, 200), "half_year": past,
            }  # fmt: skip
            for name, values in columns.items():
                getattr(self, name)[place[known], i] = values[known]

    def at(self, name: str, day: int, symbol: str) -> float | None:
        value = getattr(self, name)[day, self.column[symbol]]
        return None if np.isnan(value) else float(value)

    def date(self, day: int) -> date:
        return date.fromordinal(int(self.days[day]))

    def strongest(self, day: int) -> list[str]:
        """The plain rule: rising stocks, the largest rise over half a year first."""
        close, middle, long, rise = (
            t[day] for t in (self.close, self.average_50, self.average_200, self.half_year)
        )
        with np.errstate(invalid="ignore"):
            rising = np.flatnonzero((close > middle) & (middle > long) & np.isfinite(rise))
        return [self.symbols[i] for i in sorted(rising, key=lambda i: (-rise[i], self.symbols[i]))]


@dataclass(frozen=True)
class Rules:
    positions: int
    per_sector: int
    stop_ranges: Decimal
    sessions: int
    most_gap: Decimal  # as a share
    slippage: Decimal  # as a share
    calm: Decimal | None = None  # a stock with a larger usual range, as a share of its price, gets less


@dataclass
class Holding:
    symbol: str
    quantity: int
    bought_on: str
    paid: Decimal
    stop: Decimal
    price: Decimal
    charges: Decimal
    held: int = 0  # trading days, the day of purchase included
    why: str | None = None


@dataclass
class Order:
    symbol: str
    quantity: int
    limit: Decimal
    range: Decimal
    why: str | None = None


@dataclass
class Account:
    name: str
    cash: Decimal
    holdings: dict[str, Holding] = field(default_factory=dict)
    orders: list[Order] = field(default_factory=list)
    leaving: list[str] = field(default_factory=list)  # to be sold at the next opening
    missed: list[str] = field(default_factory=list)  # what the last opening did not let it buy
    closed: list[dict[str, Any]] = field(default_factory=list)  # since it was last stored

    @property
    def worth(self) -> Decimal:
        return self.cash + sum((h.quantity * h.price for h in self.holdings.values()), Decimal(0))

    # --- keeping it -----------------------------------------------------------

    def state(self) -> dict[str, Any]:
        def plain(thing: Any) -> dict[str, Any]:
            return {k: str(v) if isinstance(v, Decimal) else v for k, v in asdict(thing).items()}

        return {
            "cash": str(self.cash),
            "holdings": [plain(h) for h in self.holdings.values()],
            "orders": [plain(o) for o in self.orders],
            "leaving": self.leaving,
            "missed": self.missed,
        }

    @classmethod
    def load(cls, name: str, state: dict[str, Any]) -> Account:
        def real(row: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
            return row | {n: Decimal(row[n]) for n in names}

        held = [Holding(**real(h, ("paid", "stop", "price", "charges"))) for h in state["holdings"]]
        orders = [Order(**real(o, ("limit", "range"))) for o in state["orders"]]
        return cls(
            name, Decimal(state["cash"]), {h.symbol: h for h in held}, orders,
            list(state["leaving"]), list(state["missed"]),
        )  # fmt: skip


class Floor:
    """The market as the accounts meet it: what a day's prices do to them, with every charge."""

    def __init__(self, table: Table, market: Market, rules: Rules):
        self.table, self.market, self.rules = table, market, rules

    def charge(self, side: Side, price: Decimal, quantity: int) -> Decimal:
        return self.market.cost(side, Product.DELIVERY, price, quantity).total

    def _sell(self, account: Account, symbol: str, price: Decimal, day: int, because: str) -> None:
        h = account.holdings.pop(symbol)
        sold = (price * (1 - self.rules.slippage)).quantize(PAISA)
        charges = self.charge(Side.SELL, sold, h.quantity)
        account.cash += sold * h.quantity - charges
        account.closed.append(
            {
                "symbol": symbol, "quantity": h.quantity, "bought_on": h.bought_on, "paid": h.paid,
                "sold_on": self.table.date(day).isoformat(), "sold": sold, "charges": h.charges + charges,
                "net": (sold - h.paid) * h.quantity - h.charges - charges, "because": because, "why": h.why,
            }
        )  # fmt: skip

    def step(self, account: Account, day: int) -> None:
        """One trading day: sales and purchases at the opening, then the stops, then the time limit."""
        table, today = self.table, self.table.date(day).isoformat()
        for symbol in [s for s in account.leaving if s in account.holdings]:
            opened = table.at("open", day, symbol)
            if opened is not None:
                self._sell(account, symbol, paise(opened), day, "chosen")
                account.leaving.remove(symbol)
        account.leaving = [s for s in account.leaving if s in account.holdings]  # no trading today: tomorrow
        account.missed = []
        for order in account.orders:
            opened = table.at("open", day, order.symbol)
            if opened is None or paise(opened) > order.limit or order.symbol in account.holdings:
                account.missed.append(order.symbol)
                continue
            paid = min(order.limit, paise(opened) * (1 + self.rules.slippage)).quantize(PAISA)
            charges = self.charge(Side.BUY, paid, order.quantity)
            if paid * order.quantity + charges > account.cash:
                account.missed.append(order.symbol)
                continue
            account.cash -= paid * order.quantity + charges
            stop = (paid - self.rules.stop_ranges * order.range).quantize(PAISA)
            account.holdings[order.symbol] = Holding(
                order.symbol, order.quantity, today, paid, stop, paid, charges, why=order.why
            )
        account.orders = []
        for symbol, h in list(account.holdings.items()):
            low, closed = table.at("low", day, symbol), table.at("close", day, symbol)
            if closed is None:  # it did not trade
                continue
            h.held += 1
            h.price = paise(closed)
            if paise(low) <= h.stop:
                opened = h.stop if h.bought_on == today else paise(table.at("open", day, symbol))
                self._sell(account, symbol, min(opened, h.stop), day, "stop")
            elif h.held >= self.rules.sessions:
                self._sell(account, symbol, h.price, day, "time")

    def plan(
        self, account: Account, day: int, choice: Iterable[str], why: dict[str, str] | None = None
    ) -> None:
        """After the close of `day`: order the first of `choice` that fit, for the next opening."""
        rules, table = self.rules, self.table
        staying = [s for s in account.holdings if s not in account.leaving]
        sectors = [table.sectors[s] for s in staying]
        free, place, left = rules.positions - len(staying), account.worth / rules.positions, account.cash
        account.orders = []
        for symbol in choice:
            if len(account.orders) >= free:
                break
            closed, usual = table.at("close", day, symbol), table.at("range", day, symbol)
            if closed is None or usual is None or symbol in account.holdings:
                continue
            if sectors.count(table.sectors[symbol]) >= rules.per_sector:
                continue
            limit = (paise(closed) * (1 + rules.most_gap)).quantize(PAISA)
            quantity = self.fits(min(self.size(place, closed, usual), left), limit)
            if quantity <= 0 or paise(closed) <= rules.stop_ranges * paise(usual):
                continue
            left -= limit * quantity + self.charge(Side.BUY, limit, quantity)
            sectors.append(table.sectors[symbol])
            account.orders.append(Order(symbol, quantity, limit, paise(usual), (why or {}).get(symbol)))

    def size(self, place: Decimal, closed: float, usual: float) -> Decimal:
        """The money for one stock: a whole place, or less if its price jumps about."""
        if self.rules.calm is None or paise(usual) <= self.rules.calm * paise(closed):
            return place
        return place * self.rules.calm * paise(closed) / paise(usual)

    def fits(self, amount: Decimal, limit: Decimal) -> int:
        """How many shares this much money buys, charges included."""
        quantity = int(amount / limit)
        while quantity > 0 and limit * quantity + self.charge(Side.BUY, limit, quantity) > amount:
            quantity -= 1
        return quantity

    def dear(self, amount: Decimal, day: int) -> int:
        """How many stocks cost more than one place in an account of this size."""
        with np.errstate(invalid="ignore"):
            return int((self.table.close[day] > float(amount / self.rules.positions)).sum())


Chooser = Callable[[int], Iterable[str]]


def play(
    floor: Floor, account: Account, days: Sequence[int], choose: Chooser, plan_last: bool = True
) -> list[Decimal]:
    """Move one account through these days. It plans after each close. Returns its worth after each day."""
    worth = []
    for day in days:
        floor.step(account, day)
        worth.append(account.worth)
        if len(account.holdings) < floor.rules.positions and (plan_last or day != days[-1]):
            floor.plan(account, day, choose(day))
    return worth


def hold_fund(
    floor: Floor, amount: Decimal, prices: dict[int, tuple[float, float]], days: Sequence[int]
) -> list[Decimal]:
    """Everything into the fund at the first opening, and never sold. prices: day to (open, close)."""
    first = (paise(prices[days[0]][0]) * (1 + floor.rules.slippage)).quantize(PAISA)
    quantity = floor.fits(amount, first)
    cash = amount - first * quantity - floor.charge(Side.BUY, first, quantity) if quantity else amount
    return [cash + quantity * paise(prices[day][1]) for day in days]


def by_luck(
    floor: Floor, amount: Decimal, start: int, days: Sequence[int], runs: int, seed: int = 7
) -> np.ndarray:
    """What accounts are worth that choose at random and follow the same rules. One row per account."""
    chance, symbols, out = np.random.default_rng(seed), np.array(floor.table.symbols), []
    for _ in range(runs):
        account = Account("luck", amount)

        def choose(day: int) -> Iterable[str]:
            return (str(s) for s in symbols[chance.permutation(len(symbols))])

        floor.plan(account, start, choose(start))
        out.append([float(w) for w in play(floor, account, days, choose)])
    return np.array(out)
