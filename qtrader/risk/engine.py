"""Decides whether a proposed trade fits the desk's limits. Its "no" is final.

`assess` depends on nothing but its input, and that input is stored. So any decision can be recomputed later.
"""

from __future__ import annotations

from decimal import ROUND_DOWN, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator

from qtrader.markets.rulebook import Costs, Product, Side
from qtrader.risk.settings import RiskLimits

PAISA = Decimal("0.01")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Proposal(_Strict):
    """Buy at `entry` or better, then sell at the stop, at the target, or after this many sessions."""

    quantity: int
    entry: Decimal
    stop: Decimal
    target: Decimal
    sessions: int


class Stock(_Strict):
    symbol: str
    sector: str | None
    tick_size: Decimal | None
    lot_size: int
    average_daily_value: Decimal
    price: Decimal  # the live price, or the last close while the market is shut
    currency: str
    rate: Decimal  # what one unit of that currency is worth in the desk's own
    conversion_pct: Decimal  # what changing money costs each time. 0 at home


class Book(_Strict):
    """The desk's money as it stands. Trades that are approved but not filled count as already spent."""

    currency: str
    equity: Decimal
    cash_free: Decimal
    invested: Decimal
    by_sector: dict[str, Decimal]
    live_symbols: list[str]
    orders_today: int
    halts: list[str]


class Copied(_Strict):
    """The trade follows another trader, so what the desk has in all of that trader's ideas is limited too."""

    trader: int
    invested: Decimal
    most_pct: Decimal


class RiskInput(_Strict):
    limits: RiskLimits
    costs: Costs
    proposal: Proposal
    stock: Stock
    book: Book
    copied: Copied | None = None  # None: the idea is the desk's own

    @model_validator(mode="after")
    def _no_rate_at_home(self) -> RiskInput:
        at_home = self.stock.currency == self.book.currency
        if at_home and (self.stock.rate, self.stock.conversion_pct) != (1, 0):
            raise ValueError("a stock in the desk's own currency has no exchange rate")
        return self


class Verdict(_Strict):
    """All amounts are in the desk's own currency."""

    problems: list[str]
    value: Decimal
    charges: Decimal  # for buying at the entry and selling at the stop
    loss_at_stop: Decimal
    gain_at_target: Decimal
    loss_pct: Decimal
    position_pct: Decimal
    most_shares: int  # the largest quantity that fits every limit on size

    def numbers(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"problems"})


def _pct(part: Decimal, whole: Decimal) -> Decimal:
    return (part / whole * 100).quantize(PAISA) if whole > 0 else Decimal(0)


class _Size:
    """What a trade of this many shares would cost and risk, in the desk's own currency."""

    def __init__(self, data: RiskInput, quantity: int):
        p, rate = data.proposal, data.stock.rate

        def charge(side: Side, price: Decimal) -> Decimal:
            changing_money = price * quantity * data.stock.conversion_pct / 100
            return (data.costs.charge(side, Product.DELIVERY, price, quantity).total + changing_money) * rate

        self.value = p.entry * quantity * rate
        buy, at_stop, at_target = (
            charge(Side.BUY, p.entry), charge(Side.SELL, p.stop), charge(Side.SELL, p.target),
        )  # fmt: skip
        self.buy_charges, self.charges = buy, buy + at_stop
        self.loss = (p.entry - p.stop) * quantity * rate + self.charges
        self.gain = (p.target - p.entry) * quantity * rate - buy - at_target

    def problems(self, data: RiskInput) -> list[str]:
        limits, book, stock = data.limits, data.book, data.stock
        checks = [
            (self.loss, limits.loss_at_stop_pct, book.equity, "it would lose {0} at the stop"),
            (self.value, limits.position_pct, book.equity, "it is worth {0}"),
            (book.invested + self.value, limits.exposure_pct, book.equity, "all trades would total {0}"),
            (
                book.by_sector.get(stock.sector or "", Decimal(0)) + self.value,
                limits.sector_pct,
                book.equity,
                f"trades in {stock.sector} would total {{0}}",
            ),
            (
                self.value,
                limits.share_of_daily_value_pct,
                stock.average_daily_value * stock.rate,
                "it is worth {0}, too much of the stock's daily trading",
            ),
        ]
        if data.copied:
            copied, text = data.copied, f"trades copied from trader {data.copied.trader} would total {{0}}"
            checks.append((copied.invested + self.value, copied.most_pct, book.equity, text))
        found = []
        for amount, percent, whole, text in checks:
            most = whole * percent / 100
            if amount > most:
                found.append(f"{text.format(f'{amount:,.2f}')}, and the limit is {most:,.2f} ({percent}%)")
        if self.value + self.buy_charges > book.cash_free:
            found.append(f"it needs {self.value + self.buy_charges:,.2f}, and {book.cash_free:,.2f} is free")
        return found


def _most_shares(data: RiskInput) -> int:
    """The largest quantity with no size problem, by halving the range until one number is left."""
    low, high = 0, int(data.book.equity / (data.proposal.entry * data.stock.rate)) // data.stock.lot_size + 1
    while high - low > 1:
        middle = (low + high) // 2
        if _Size(data, middle * data.stock.lot_size).problems(data):
            high = middle
        else:
            low = middle
    return low * data.stock.lot_size


def assess(data: RiskInput) -> Verdict:
    """Every limit this trade breaks. An empty list means it passes."""
    p, stock, book, limits = data.proposal, data.stock, data.book, data.limits
    problems = list(book.halts)
    if stock.symbol in book.live_symbols:
        problems.append(f"the desk already has a live trade in {stock.symbol}")
    if not stock.sector:
        problems.append(f"the sector of {stock.symbol} is not known, so its sector limit cannot be checked")
    if p.quantity <= 0 or p.quantity % stock.lot_size:
        problems.append(f"quantity {p.quantity} is not a positive multiple of {stock.lot_size}")
    if not 0 < p.stop < p.entry < p.target:
        problems.append("the stop must be below the entry, and the target above it")
    if stock.tick_size is None:
        problems.append(f"the price step of {stock.symbol} is not known")
    else:
        for name in ("entry", "stop", "target"):
            if getattr(p, name) % stock.tick_size:
                problems.append(f"{name} {getattr(p, name)} is not on the {stock.tick_size} price step")
    distance = _pct(abs(p.entry - stock.price), stock.price)
    if distance > limits.limit_distance_pct:
        problems.append(
            f"entry {p.entry} is {distance}% from the price of {stock.price}, "
            f"and the limit is {limits.limit_distance_pct}%"
        )
    if not 1 <= p.sessions <= limits.max_sessions:
        problems.append(f"it must be held for 1 to {limits.max_sessions} sessions, not {p.sessions}")
    if book.orders_today >= limits.orders_per_day:
        problems.append(f"today's {limits.orders_per_day} orders are used up")

    size = _Size(data, max(p.quantity, 0))
    problems += size.problems(data)
    sensible = 0 < p.stop < p.entry < p.target
    if sensible and p.quantity > 0 and size.gain < size.loss * limits.gain_per_loss:
        problems.append(
            f"it would gain {size.gain:,.2f} at the target and lose {size.loss:,.2f} at the stop, "
            f"and the gain must be at least {limits.gain_per_loss} times the loss"
        )
    return Verdict(
        problems=problems,
        value=size.value.quantize(PAISA),
        charges=size.charges.quantize(PAISA),
        loss_at_stop=size.loss.quantize(PAISA),
        gain_at_target=size.gain.quantize(PAISA),
        loss_pct=_pct(size.loss, book.equity),
        position_pct=_pct(size.value, book.equity),
        most_shares=_most_shares(data) if sensible else 0,
    )


def trim(number: Decimal) -> Decimal:
    """Without trailing zeros, and never in the form 1.4E+3."""
    return Decimal(format(number.normalize(), "f"))


def on_tick(price: Decimal, tick: Decimal) -> Decimal:
    """The nearest allowed price at or below this one."""
    return (price / tick).to_integral_value(ROUND_DOWN) * tick
