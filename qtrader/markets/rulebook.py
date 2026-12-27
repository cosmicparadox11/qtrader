"""Loads a market's rules and answers calendar, tick size and cost questions from them.

Anything a rulebook does not state raises MarketDataMissing. The desk stops rather than guesses.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from qtrader.paths import CONFIG

MARKETS_DIR = CONFIG / "markets"
PAISA = Decimal("0.01")


class MarketDataMissing(LookupError):
    """The rulebook does not cover this question, so the answer must not be guessed."""


class Session(StrEnum):
    CLOSED = "closed"
    PRE_OPEN = "pre_open"
    REGULAR = "regular"
    CLOSING_AUCTION = "closing_auction"
    POST_CLOSE = "post_close"


class Product(StrEnum):
    DELIVERY = "delivery"
    INTRADAY = "intraday"


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Hours(_Strict):
    start: time
    end: time

    @model_validator(mode="after")
    def _ordered(self) -> Hours:
        if self.start >= self.end:
            raise ValueError("a session must end after it starts")
        return self


class Holiday(_Strict):
    day: date
    name: str


class SpecialSession(_Strict):
    """A session on a day that is otherwise closed, such as Muhurat trading. No hours means not announced."""

    day: date
    name: str
    hours: Hours | None = None


class EarlyClose(_Strict):
    day: date
    name: str
    close: time


class TickSlab(_Strict):
    """Applies up to `limit`. `inclusive` says whether a price equal to the limit is in this slab."""

    limit: Decimal | None = None
    inclusive: bool = True
    tick: Decimal


class Percent(_Strict):
    """A charge as a percentage of trade value, by side."""

    buy: Decimal = Decimal(0)
    sell: Decimal = Decimal(0)


class ShareFee(_Strict):
    """A regulator's charge for each share, by side. `cap` is the most it takes from one order."""

    name: str
    buy: Decimal = Decimal(0)
    sell: Decimal = Decimal(0)
    cap: Decimal | None = None

    def on(self, side: Side, quantity: int) -> Decimal:
        fee = getattr(self, side) * quantity
        return fee if self.cap is None else min(fee, self.cap)


class ProductCosts(_Strict):
    brokerage_pct: Decimal
    brokerage_least: Decimal = Decimal(0)
    brokerage_cap: Decimal | None = None
    depository_fee: Decimal = Decimal(0)
    transaction_tax_pct: Percent
    exchange_pct: Percent
    regulator_pct: Percent
    regulator_per_share: list[ShareFee] = []
    stamp_duty_pct: Percent


class OrderRules(_Strict):
    allowed_series: list[str] = []
    price_band_required: bool = False
    short_selling: list[Product] = []
    order_types: list[str] = ["limit"]
    max_orders_per_second: int
    static_ip_required: bool = False
    daily_login_required: bool = False


class CostBreakdown(_Strict):
    brokerage: Decimal
    transaction_tax: Decimal
    exchange: Decimal
    regulator: Decimal
    stamp_duty: Decimal
    service_tax: Decimal
    depository: Decimal

    @property
    def total(self) -> Decimal:
        return sum((getattr(self, name) for name in type(self).model_fields), Decimal(0))


class Costs(_Strict):
    service_tax_pct: Decimal
    service_tax_on: list[Literal["brokerage", "exchange", "regulator"]]
    products: dict[Product, ProductCosts]

    def charge(self, side: Side, product: Product, price: Decimal, quantity: int) -> CostBreakdown:
        """Every charge on one order, in the market's currency."""
        rates, value = self.products[product], price * quantity

        def percent(rate: Decimal) -> Decimal:
            return value * rate / 100

        brokerage = max(percent(rates.brokerage_pct), rates.brokerage_least) if quantity else Decimal(0)
        if rates.brokerage_cap is not None:
            brokerage = min(brokerage, rates.brokerage_cap)
        exchange = percent(getattr(rates.exchange_pct, side))
        regulator = percent(getattr(rates.regulator_pct, side))
        regulator += sum(fee.on(side, quantity) for fee in rates.regulator_per_share)
        taxed = {"brokerage": brokerage, "exchange": exchange, "regulator": regulator}
        parts = {
            "brokerage": brokerage,
            "transaction_tax": percent(getattr(rates.transaction_tax_pct, side)),
            "exchange": exchange,
            "regulator": regulator,
            "stamp_duty": percent(getattr(rates.stamp_duty_pct, side)),
            "service_tax": sum(taxed[name] for name in self.service_tax_on) * self.service_tax_pct / 100,
            "depository": rates.depository_fee if side is Side.SELL else Decimal(0),
        }
        return CostBreakdown(**{k: v.quantize(PAISA, ROUND_HALF_UP) for k, v in parts.items()})


class Market(_Strict):
    code: str
    name: str
    country: str = Field(min_length=2, max_length=2)
    enabled: bool
    currency: str = Field(min_length=3, max_length=3)
    timezone: str
    settlement_days: int
    verified_on: date
    sources: list[str] = Field(min_length=1)
    before_enabling: list[str] = []
    sessions: dict[Session, Hours]
    holidays: dict[int, list[Holiday]]
    early_closes: list[EarlyClose] = []
    special_sessions: list[SpecialSession] = []
    tick_slabs: list[TickSlab]
    order_rules: OrderRules
    costs: Costs | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Market:
        ZoneInfo(self.timezone)
        if Session.REGULAR not in self.sessions:
            raise ValueError("a market needs a regular session")
        for year, days in self.holidays.items():
            if any(h.day.year != year for h in days):
                raise ValueError(f"a holiday listed under {year} falls in another year")
        limits = [s.limit for s in self.tick_slabs]
        if not limits or limits[-1] is not None or None in limits[:-1] or limits[:-1] != sorted(limits[:-1]):
            raise ValueError("tick slabs must rise and end with one open slab")
        if not self.enabled and not self.before_enabling:
            raise ValueError("a disabled market must say what is needed before enabling it")
        return self

    @cached_property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    # --- calendar -------------------------------------------------------

    def holiday(self, day: date) -> Holiday | None:
        if day.year not in self.holidays:
            raise MarketDataMissing(f"{self.code} has no holiday list for {day.year}. Add it before trading.")
        return next((h for h in self.holidays[day.year] if h.day == day), None)

    def is_trading_day(self, day: date) -> bool:
        """A normal trading day. Special sessions do not count."""
        holiday = self.holiday(day)
        return day.weekday() < 5 and holiday is None

    def regular_close(self, day: date) -> time:
        early = next((e for e in self.early_closes if e.day == day), None)
        return early.close if early else self.sessions[Session.REGULAR].end

    def session_at(self, moment: datetime) -> Session:
        if moment.tzinfo is None:
            raise ValueError("times must carry a time zone")
        local = moment.astimezone(self.tz)
        day, clock = local.date(), local.time()
        if not self.is_trading_day(day):
            special = next((s for s in self.special_sessions if s.day == day and s.hours), None)
            inside = special and special.hours.start <= clock < special.hours.end
            return Session.REGULAR if inside else Session.CLOSED
        early = self.regular_close(day) != self.sessions[Session.REGULAR].end
        for session, hours in self.sessions.items():
            end = self.regular_close(day) if session is Session.REGULAR else hours.end
            if early and session in (Session.CLOSING_AUCTION, Session.POST_CLOSE):
                continue
            if hours.start <= clock < end:
                return session
        return Session.CLOSED

    def close_of(self, day: date) -> datetime:
        return datetime.combine(day, self.regular_close(day), self.tz)

    def last_close(self, moment: datetime) -> datetime:
        """The most recent regular close at or before this moment."""
        day = moment.astimezone(self.tz).date()
        while not self.is_trading_day(day) or self.close_of(day) > moment:
            day -= timedelta(days=1)
        return self.close_of(day)

    def next_close(self, moment: datetime) -> datetime:
        """The first regular close after this moment."""
        day = moment.astimezone(self.tz).date()
        while not self.is_trading_day(day) or self.close_of(day) <= moment:
            day += timedelta(days=1)
        return self.close_of(day)

    def next_open(self, moment: datetime) -> datetime:
        """The first regular open after this moment."""
        day, start = moment.astimezone(self.tz).date(), self.sessions[Session.REGULAR].start
        while not self.is_trading_day(day) or datetime.combine(day, start, self.tz) <= moment:
            day += timedelta(days=1)
        return datetime.combine(day, start, self.tz)

    def sessions_since(self, day: date, until: date) -> int:
        """How many trading days have begun after `day`, up to and including `until`."""
        steps = range(1, (until - day).days + 1)
        return sum(self.is_trading_day(day + timedelta(days=n)) for n in steps)

    # --- prices and costs -----------------------------------------------

    def tick_for(self, reference_price: Decimal) -> Decimal:
        """Tick size for a price. For NSE the reference is the last close of the previous month."""
        for slab in self.tick_slabs:
            if slab.limit is None or reference_price < slab.limit:
                return slab.tick
            if slab.inclusive and reference_price == slab.limit:
                return slab.tick
        raise AssertionError("unreachable: the last slab is open")

    def cost(self, side: Side, product: Product, price: Decimal, quantity: int) -> CostBreakdown:
        if self.costs is None or product not in self.costs.products:
            raise MarketDataMissing(f"{self.code} has no verified charges for {product} trades")
        return self.costs.charge(side, product, price, quantity)

    def round_trip(self, product: Product, value: Decimal, price: Decimal) -> Decimal:
        """What buying and then selling about this much at this price costs, as a share of the money."""
        quantity = max(int(value / price), 1)
        return sum(self.cost(side, product, price, quantity).total for side in Side) / (price * quantity)


@lru_cache
def load_market(code: str, folder: Path = MARKETS_DIR) -> Market:
    path = folder / f"{code.lower()}.yaml"
    if not path.is_file():
        raise MarketDataMissing(f"no rulebook for market {code}")
    market = Market.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if market.code != code:
        raise ValueError(f"{path.name} describes {market.code}, not {code}")
    return market


def load_markets(folder: Path = MARKETS_DIR) -> dict[str, Market]:
    return {code: load_market(code, folder) for code in sorted(p.stem.upper() for p in folder.glob("*.yaml"))}
