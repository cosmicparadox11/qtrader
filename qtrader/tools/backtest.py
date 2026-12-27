"""Tests a few fixed trading rules on a stock's own past, so that the quant judges evidence and not a feeling.

The rules and their settings are fixed here. An agent cannot search for a setting that happens to look good.
Each rule decides after a day's close and buys at the next day's opening price. Every trade pays the
market's charges and slippage. If a day's low touches the stop, the trade is sold there, or at the open if
that is lower.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any

from qtrader.markets import Market
from qtrader.markets.rulebook import Product
from qtrader.tools.indicators import Bar

HOLDS = (5, 10, 20)  # sessions, as the desk itself holds
STOP_RANGES = 2.0  # the stop is this many average daily ranges below the price paid
POSITION = Decimal(100000)  # the charges depend a little on the size
FEWEST = 10  # with fewer trades than this, a result says nothing
WARM_UP = 200
MOST_BARS = 2500

Signal = Callable[[int], bool]


def _averages(values: Sequence[float], length: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    total = 0.0
    for i, value in enumerate(values):
        total += value - (values[i - length] if i >= length else 0)
        if i >= length - 1:
            out[i] = total / length
    return out


def _smoothed(values: Sequence[float], length: int) -> list[float | None]:
    """Wilder's average, one value per input."""
    out: list[float | None] = [None] * len(values)
    if len(values) < length:
        return out
    now = sum(values[:length]) / length
    out[length - 1] = now
    for i in range(length, len(values)):
        now = (now * (length - 1) + values[i]) / length
        out[i] = now
    return out


def _rsi(closes: Sequence[float], length: int = 2) -> list[float | None]:
    changes = [0.0] + [b - a for a, b in zip(closes, closes[1:], strict=False)]
    gains = _smoothed([max(c, 0) for c in changes[1:]], length)
    losses = _smoothed([max(-c, 0) for c in changes[1:]], length)
    out: list[float | None] = [None]
    for gain, loss in zip(gains, losses, strict=True):
        out.append(None if gain is None else 50.0 if gain == loss == 0 else 100 * gain / (gain + loss))
    return out


def _ranges(bars: Sequence[Bar], length: int = 14) -> list[float | None]:
    true = [
        max(bar.high - bar.low, abs(bar.high - before.close), abs(bar.low - before.close))
        for before, bar in zip(bars, bars[1:], strict=False)
    ]
    return [None, *_smoothed(true, length)]


def signals(bars: Sequence[Bar]) -> dict[str, tuple[str, Signal]]:
    """Each rule: what it says in words, and whether it says buy after the close of day i."""
    closes = [b.close for b in bars]
    short, middle, long = (_averages(closes, n) for n in (20, 50, 200))
    strength = _rsi(closes)
    return {
        "trend": (
            "the 20-day average has just risen above the 50-day average",
            lambda i: short[i] > middle[i] and short[i - 1] <= middle[i - 1],
        ),
        "breakout": (
            "the close is above the highest close of the 50 days before",
            lambda i: closes[i] > max(closes[i - 50 : i]),
        ),
        "pullback": (
            "the price is above its 200-day average, and fell so fast that its 2-day RSI is below 10",
            lambda i: closes[i] > long[i] and strength[i] < 10,
        ),
    }


def _trades(
    bars: Sequence[Bar], buy: Signal, hold: int, ranges: Sequence[float | None], cost: float, slip: float
) -> list[tuple[int, float]]:
    """(day of the signal, net result in percent), one trade at a time."""
    done, i = [], WARM_UP
    while i < len(bars) - hold - 1:  # only trades that had the time to finish
        if not buy(i):
            i += 1
            continue
        paid = bars[i + 1].open * (1 + slip)
        stop, sold, last = paid - STOP_RANGES * ranges[i], None, i + hold
        for day in range(i + 1, i + hold + 1):
            opened = bars[day].open if day > i + 1 else paid
            if opened <= stop or bars[day].low <= stop:
                sold, last = min(opened, stop), day
                break
        if sold is None:
            sold = bars[last].close
        done.append((i, (sold * (1 - slip) / paid - 1) * 100 - cost))
        i = last
    return done


def _sum_up(trades: list[tuple[int, float]]) -> dict[str, Any]:
    results = [r for _, r in trades]
    if not results:
        return {"trades": 0}
    return {
        "trades": len(results),
        "won_pct": round(100 * sum(r > 0 for r in results) / len(results), 1),
        "average_net_pct": round(sum(results) / len(results), 2),
        "worst_pct": round(min(results), 2),
    }


def run_tests(
    bars: Sequence[Bar], market: Market, slippage_pct: Decimal, conversion_pct: Decimal = Decimal(0)
) -> list[dict[str, Any]]:
    """Every rule with every holding time, on the earlier two thirds and the later third.

    `conversion_pct` is what changing money costs each way, for a stock in another currency than the desk's.
    """
    ranges, slip = _ranges(bars), float(slippage_pct) / 100
    price = Decimal(str(bars[-1].close))
    cost = market.round_trip(Product.DELIVERY, POSITION, price) * 100 + 2 * conversion_pct
    split = WARM_UP + (len(bars) - WARM_UP) * 2 // 3
    found = []
    for hold in HOLDS:
        any_day = _trades(bars, lambda i: True, hold, ranges, float(cost), slip)
        for rule, (words, buy) in signals(bars).items():
            trades = _trades(bars, buy, hold, ranges, float(cost), slip)
            earlier = _sum_up([t for t in trades if t[0] < split])
            later = _sum_up([t for t in trades if t[0] >= split])
            total, usual = _sum_up(trades), _sum_up(any_day)
            result = {
                "test": f"{rule}_{hold}",
                "rule": words,
                "sessions": hold,
                "buys_now": bool(buy(len(bars) - 1)),
                "earlier": earlier,
                "later": later,
                "all_years": total,
                "buying_on_any_day_average_net_pct": usual.get("average_net_pct"),
            }
            if total["trades"] < FEWEST or not earlier["trades"] or not later["trades"]:
                result["verdict"] = "too few trades"
            elif min(earlier["average_net_pct"], later["average_net_pct"]) > 0 and (
                total["average_net_pct"] > usual["average_net_pct"]
            ):
                result["verdict"] = "worked"
            else:
                result["verdict"] = "did not work"
            found.append(result)
    return found
