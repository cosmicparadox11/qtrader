"""What a model may look at. A feature of a day uses only prices up to that day's close.

`looks_ahead` proves it. It cuts the history short and works every feature out again. A value that changes
when the future is taken away has seen the future.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from qtrader.tools.indicators import Bar


@dataclass(frozen=True)
class Stock:
    symbol: str
    days: np.ndarray  # as ordinals
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray

    @classmethod
    def of(cls, symbol: str, bars: Sequence[Bar]) -> Stock:
        columns = [np.array([float(getattr(b, n)) for b in bars]) for n in ("open", "high", "low", "close")]
        days = np.array([b.day.toordinal() for b in bars])
        return cls(symbol, days, *columns, np.array([float(b.volume) for b in bars]))

    def until(self, count: int) -> Stock:
        return Stock(self.symbol, *(getattr(self, n)[:count] for n in COLUMNS))

    def __len__(self) -> int:
        return len(self.days)


COLUMNS = ("days", "open", "high", "low", "close", "volume")


def mean(values: np.ndarray, length: int) -> np.ndarray:
    """The average of the last `length` values, and nan until there are that many."""
    out = np.full(len(values), np.nan)
    if len(values) >= length:
        total = np.cumsum(np.insert(np.nan_to_num(values), 0, 0.0))
        out[length - 1 :] = (total[length:] - total[:-length]) / length
        bad = np.flatnonzero(np.isnan(values))
        for i in bad:
            out[i : i + length] = np.nan
    return out


def highest(values: np.ndarray, length: int) -> np.ndarray:
    out = np.full(len(values), np.nan)
    if len(values) >= length:
        out[length - 1 :] = np.lib.stride_tricks.sliding_window_view(values, length).max(axis=1)
    return out


def change(values: np.ndarray, length: int) -> np.ndarray:
    out = np.full(len(values), np.nan)
    out[length:] = np.log(values[length:] / values[:-length])
    return out


def daily_variance(s: Stock) -> np.ndarray:
    """How much one day moved, from its open, high, low and close (Garman and Klass) and the gap before it."""
    inside = 0.5 * np.log(s.high / s.low) ** 2 - (2 * np.log(2) - 1) * np.log(s.close / s.open) ** 2
    out = np.full(len(s), np.nan)
    out[1:] = np.maximum(inside[1:] + np.log(s.open[1:] / s.close[:-1]) ** 2, 1e-8)
    return out


def _strength(s: Stock) -> np.ndarray:
    moves = change(s.close, 1)
    up, down = mean(np.maximum(moves, 0), 14), mean(np.maximum(-moves, 0), 14)
    return up / np.maximum(up + down, 1e-12)


def _before(values: np.ndarray, days: int) -> np.ndarray:
    out = np.full(len(values), np.nan)
    out[days:] = values[:-days]
    return out


def _biggest_day(s: Stock) -> np.ndarray:
    moves = change(s.close, 1)
    moves[0] = 0.0
    return highest(moves, 20)


Feature = Callable[[Stock], np.ndarray]
CATALOGUE: dict[str, tuple[str, Feature]] = {
    "return_1": ("the last day's return", lambda s: change(s.close, 1)),
    "return_5": ("the return over 5 days", lambda s: change(s.close, 5)),
    "return_20": ("the return over 20 days", lambda s: change(s.close, 20)),
    "return_60": ("the return over 60 days", lambda s: change(s.close, 60)),
    "strength": ("rises against falls over 14 days, from 0 to 1", _strength),
    "above_20": ("distance from the 20-day average", lambda s: np.log(s.close / mean(s.close, 20))),
    "above_50": ("distance from the 50-day average", lambda s: np.log(s.close / mean(s.close, 50))),
    "above_200": ("distance from the 200-day average", lambda s: np.log(s.close / mean(s.close, 200))),
    "below_high": ("distance from the 60-day high", lambda s: np.log(s.close / highest(s.high, 60))),
    "move_5": ("the usual daily move over 5 days", lambda s: np.log(mean(daily_variance(s), 5)) / 2),
    "move_22": ("the usual daily move over 22 days", lambda s: np.log(mean(daily_variance(s), 22)) / 2),
    "move_change": (
        "the move of the last 5 days against the last 66",
        lambda s: np.log(mean(daily_variance(s), 5) / mean(daily_variance(s), 66)) / 2,
    ),
    "volume": (
        "the last 5 days' volume against the last 60",
        lambda s: np.log(np.maximum(mean(s.volume, 5), 1) / np.maximum(mean(s.volume, 60), 1)),
    ),
    "return_120": ("the return over 120 days", lambda s: change(s.close, 120)),
    "year_but_month": (
        "the return over a year without its last month",
        lambda s: _before(change(s.close, 230), 20),
    ),
    "below_year_high": ("distance from the 250-day high", lambda s: np.log(s.close / highest(s.high, 250))),
    "biggest_day": ("the best day of the last 20", _biggest_day),
    "move_120": ("the usual daily move over 120 days", lambda s: np.log(mean(daily_variance(s), 120)) / 2),
}


def matrix(stock: Stock, names: Sequence[str]) -> np.ndarray:
    return np.column_stack([CATALOGUE[name][1](stock) for name in names])


def looks_ahead(stocks: Sequence[Stock], names: Sequence[str]) -> list[str]:
    """The features that change when the future is cut off."""
    guilty = []
    for name in names:
        feature = CATALOGUE[name][1]
        for stock in stocks:
            whole = feature(stock)
            cuts = np.linspace(len(stock) // 2, len(stock) - 1, 12).astype(int)
            if any(
                not np.allclose(feature(stock.until(cut))[-30:], whole[cut - 30 : cut], 1e-6, 1e-9, True)
                for cut in cuts
            ):
                guilty.append(name)
                break
    return guilty
