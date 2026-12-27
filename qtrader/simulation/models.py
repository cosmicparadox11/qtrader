"""The prediction models inside the simulation: learning, forecasting and keeping score, by day.

These models have not passed the desk's exam and never reach the desk. Here they are watched while they trade
pretend money. A model learns only from outcomes that were known before the day it is fitted on.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

import numpy as np

from qtrader.forecast import kinds
from qtrader.forecast.exam import chosen, misfit
from qtrader.forecast.features import Stock
from qtrader.forecast.questions import QUESTIONS, Data, build

# What these two look at. New features of the desk do not change them.
FEATURES = [
    "above_20", "above_200", "above_50", "below_high", "move_22", "move_5", "move_change",
    "return_1", "return_20", "return_5", "return_60", "strength", "volume",
]  # fmt: skip


class Model:
    """One model in one simulation. `variant` is fixed when the simulation starts."""

    def __init__(self, name: str, question: str, variant: dict[str, Any], trades: bool):
        self.name, self.question, self.variant, self.trades = name, QUESTIONS[question], variant, trades
        if kinds.ABOUT[name][0] != self.question.kind:
            raise ValueError(f"{name} cannot answer {question}")
        if trades and self.question.kind != "chance":
            raise ValueError(f"{name} says how much a price moves and not whether to buy")

    @property
    def shape(self) -> tuple[str, bool]:
        """Models with the same shape can share one table of rows."""
        return self.question.name, self.name in kinds.NEEDS_FEATURES

    wants = staticmethod(chosen)

    def rows(
        self,
        stocks: Sequence[Stock],
        cost: float,
        sectors: dict[str, str] | None = None,
        days: Sequence[int] | None = None,
    ) -> Data:
        """Only models that compare the stocks with each other need the sectors and the trading days."""
        return build(self.question, stocks, FEATURES if self.shape[1] else [], cost, open_too=True)

    def fit(self, data: Data, day: int) -> dict[str, Any]:
        """Learn on the close of `day`, from every outcome that was known the day before."""
        known = np.flatnonzero(np.isfinite(data.y) & (data.ends < day))
        return {
            "model": kinds.fit(self.name, self.variant, data, known),
            "usual": float(data.y[known].mean()),
        }

    def forecast(
        self, fitted: dict[str, Any], data: Data, first: int, last: int
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The rows from `first` to `last`, what the model says and what the simple baseline says."""
        rows = np.flatnonzero((data.day >= first) & (data.day <= last))
        value = np.asarray(kinds.predict(self.name, fitted["model"], data, rows), float)
        usual = data.usual[rows] if self.question.kind == "move" else np.full(len(rows), fitted["usual"])
        return rows, value, usual

    def score(
        self, data: Data, rows: np.ndarray, value: np.ndarray, usual: np.ndarray
    ) -> list[dict[str, Any]]:
        """How each day's forecasts turned out. A day counts once all its outcomes are known."""
        y, result, found = data.y[rows], data.result[rows], []
        move = self.question.kind == "move"
        for day in np.unique(data.day[rows]):
            mine = (data.day[rows] == day) & np.isfinite(y)
            if not mine.any():
                continue
            v, u, real, made = value[mine], usual[mine], y[mine], result[mine]
            ours, simple = (misfit(real, v), misfit(real, u)) if move else ((v - real) ** 2, (u - real) ** 2)
            buys = np.zeros(len(v), bool) if move else chosen(v, u)
            found.append(
                {
                    "day": date.fromordinal(int(day)),
                    "forecasts": int(mine.sum()),
                    "error": float(ours.sum()),
                    "simple": float(simple.sum()),
                    "picks": int(buys.sum()),
                    "won": int((made[buys] > 0).sum()),
                    "picked_net": float(made[buys].sum()),
                    "any_net": 0.0 if move else float(made.sum()),
                }
            )
        return found


Wants = Callable[[np.ndarray, np.ndarray], np.ndarray]


def picks(
    data: Data, rows: np.ndarray, value: np.ndarray, usual: np.ndarray, wants: Wants = chosen
) -> dict[int, list[str]]:
    """What the model would buy after each day's close, the most likely first."""
    found: dict[int, list[tuple[float, str]]] = {}
    for i in np.flatnonzero(wants(value, usual)):
        row = rows[i]
        found.setdefault(int(data.day[row]), []).append((-value[i], data.stocks[data.stock[row]].symbol))
    return {day: [symbol for _, symbol in sorted(some)] for day, some in found.items()}


def picks_in_order(said: dict[str, tuple[float, float]], wants: Wants = chosen) -> list[str]:
    """The same, from the stored forecasts of one day: symbol to what the model and the baseline said."""
    names = sorted(said)
    value, usual = (np.array([said[n][k] for n in names]) for k in (0, 1))
    return [n for _, n in sorted((-value[i], names[i]) for i in np.flatnonzero(wants(value, usual)))]
