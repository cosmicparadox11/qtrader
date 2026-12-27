"""Technical indicators, computed by code so that no agent has to do arithmetic.

An indicator that needs more history than there is gets left out. It is never estimated.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

MINIMUM_BARS = 30
YEAR = 252


@dataclass(frozen=True)
class Bar:
    day: date
    closed_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int


def sma(values: Sequence[float], length: int) -> float | None:
    return sum(values[-length:]) / length if len(values) >= length else None


def rsi(closes: Sequence[float], length: int = 14) -> float | None:
    """Wilder's relative strength index."""
    if len(closes) <= length:
        return None
    changes = [b - a for a, b in zip(closes, closes[1:], strict=False)]
    gain = sum(max(c, 0) for c in changes[:length]) / length
    loss = sum(max(-c, 0) for c in changes[:length]) / length
    for change in changes[length:]:
        gain = (gain * (length - 1) + max(change, 0)) / length
        loss = (loss * (length - 1) + max(-change, 0)) / length
    if gain == loss == 0:
        return 50.0
    return 100 * gain / (gain + loss)


def atr(bars: Sequence[Bar], length: int = 14) -> float | None:
    """Wilder's average true range."""
    if len(bars) <= length:
        return None
    ranges = [
        max(bar.high - bar.low, abs(bar.high - before.close), abs(bar.low - before.close))
        for before, bar in zip(bars, bars[1:], strict=False)
    ]
    value = sum(ranges[:length]) / length
    for true_range in ranges[length:]:
        value = (value * (length - 1) + true_range) / length
    return value


def volatility(closes: Sequence[float], length: int = 20) -> float | None:
    """Yearly volatility in percent, from daily log returns."""
    if len(closes) <= length:
        return None
    recent = closes[-length - 1 :]
    returns = [math.log(b / a) for a, b in zip(recent, recent[1:], strict=False)]
    mean = sum(returns) / length
    variance = sum((r - mean) ** 2 for r in returns) / (length - 1)
    return math.sqrt(variance * YEAR) * 100


def swing_levels(bars: Sequence[Bar], lookback: int = 120, reach: int = 5) -> list[float]:
    """Highs and lows that stood out from the `reach` bars on each side."""
    recent = bars[-lookback:]
    levels = set()
    for i in range(reach, len(recent) - reach):
        window = recent[i - reach : i + reach + 1]
        if recent[i].high == max(b.high for b in window):
            levels.add(round(recent[i].high, 2))
        if recent[i].low == min(b.low for b in window):
            levels.add(round(recent[i].low, 2))
    return sorted(levels)


def compute(bars: Sequence[Bar]) -> dict[str, float]:
    """Every indicator the history allows, rounded to 2 decimals."""
    if len(bars) < MINIMUM_BARS:
        raise ValueError(f"{len(bars)} daily bars, at least {MINIMUM_BARS} needed")
    closes = [b.close for b in bars]
    volumes = [float(b.volume) for b in bars]
    average_range, average_volume = atr(bars), sma(volumes, 20)
    year = bars[-YEAR:] if len(bars) >= YEAR else None
    values = {
        "close": closes[-1],
        "change_1d_pct": (closes[-1] / closes[-2] - 1) * 100,
        "sma_20": sma(closes, 20),
        "sma_50": sma(closes, 50),
        "sma_200": sma(closes, 200),
        "rsi_14": rsi(closes),
        "atr_14": average_range,
        "atr_14_pct": average_range and average_range / closes[-1] * 100,
        "volatility_20d_pct": volatility(closes),
        "high_20d": max(b.high for b in bars[-20:]),
        "low_20d": min(b.low for b in bars[-20:]),
        "high_52w": year and max(b.high for b in year),
        "low_52w": year and min(b.low for b in year),
        "volume_vs_20d_avg": volumes[-1] / average_volume if average_volume else None,
    }
    return {name: round(value, 2) for name, value in values.items() if value is not None}
