"""Order checks for a market. Each returns every problem found, so a caller can show them all.

These are the exchange's and regulator's rules. The desk's own limits come on top, in qtrader/risk/engine.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from qtrader.markets.rulebook import Market, MarketDataMissing, Product, Session, Side


@dataclass(frozen=True)
class Instrument:
    """What the exchange's daily security file says about a stock."""

    symbol: str
    currency: str
    tick_size: Decimal
    series: str | None = None
    previous_close: Decimal | None = None
    price_band_pct: Decimal | None = None
    price_band: tuple[Decimal, Decimal] | None = None  # today's limits, when the price feed states them
    in_closing_auction: bool = False
    lot_size: int = 1


@dataclass(frozen=True)
class OrderRequest:
    side: Side
    product: Product
    order_type: str
    quantity: int
    price: Decimal | None
    held_quantity: int = 0
    orders_this_second: int = 0


Check = Callable[[Market, Instrument, OrderRequest, datetime], str | None]


def market_enabled(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    if not market.enabled:
        return f"{market.name} is switched off. Still needed: {'; '.join(market.before_enabling)}"
    return None


def session_open(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    session = market.session_at(now)
    if session is Session.REGULAR or (session is Session.CLOSING_AUCTION and stock.in_closing_auction):
        return None
    local = now.astimezone(market.tz)
    holiday = market.holiday(local.date())
    reason = f"holiday: {holiday.name}" if holiday else str(session).replace("_", " ")
    return f"{market.code} is not open for this order at {local:%d %b %Y %H:%M} local time ({reason})"


def currency_matches(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    if stock.currency != market.currency:
        return f"{stock.symbol} is priced in {stock.currency}, but {market.code} trades in {market.currency}"
    return None


def series_allowed(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    allowed = market.order_rules.allowed_series
    if allowed and stock.series not in allowed:
        return f"series {stock.series} is not allowed, only {', '.join(allowed)}"
    return None


def order_type_allowed(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    if order.order_type not in market.order_rules.order_types:
        return f"{order.order_type} orders are not allowed from an algo on {market.code}"
    return None


def quantity_valid(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    if order.quantity <= 0 or order.quantity % stock.lot_size:
        return f"quantity {order.quantity} is not a positive multiple of {stock.lot_size}"
    return None


def price_on_tick(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    if order.price is None:
        return "a limit order needs a price" if order.order_type == "limit" else None
    if order.price <= 0 or order.price % stock.tick_size:
        return f"price {order.price} is not on the {stock.tick_size} tick"
    return None


def price_in_band(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    if stock.price_band is not None:
        low, high = stock.price_band
    elif stock.price_band_pct is not None and stock.previous_close is not None:
        width = stock.previous_close * stock.price_band_pct / 100
        low, high = stock.previous_close - width, stock.previous_close + width
    else:
        return "today's price band is missing" if market.order_rules.price_band_required else None
    if order.price is None:
        return None
    if not low <= order.price <= high:
        return f"price {order.price} is outside today's band of {low:.2f} to {high:.2f}"
    return None


def short_selling_allowed(
    market: Market, stock: Instrument, order: OrderRequest, now: datetime
) -> str | None:
    is_short = order.side is Side.SELL and order.quantity > order.held_quantity
    if is_short and order.product not in market.order_rules.short_selling:
        return (
            f"selling {order.quantity} with {order.held_quantity} held is a short sale, "
            f"not allowed for {order.product}"
        )
    return None


def order_rate_ok(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> str | None:
    limit = market.order_rules.max_orders_per_second
    if order.orders_this_second >= limit:
        return f"already sent {order.orders_this_second} orders this second, and the desk's limit is {limit}"
    return None


CHECKS: tuple[Check, ...] = (
    market_enabled,
    session_open,
    currency_matches,
    series_allowed,
    order_type_allowed,
    quantity_valid,
    price_on_tick,
    price_in_band,
    short_selling_allowed,
    order_rate_ok,
)


def check_order(market: Market, stock: Instrument, order: OrderRequest, now: datetime) -> list[str]:
    """Every rule this order breaks. An empty list means it passes. Missing data counts as a failure."""
    problems = []
    for check in CHECKS:
        try:
            problem = check(market, stock, order, now)
        except MarketDataMissing as missing:
            problem = str(missing)
        if problem and problem not in problems:
            problems.append(problem)
    return problems
