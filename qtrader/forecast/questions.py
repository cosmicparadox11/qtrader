"""What a model is asked, and what really happened. Only this file looks at the days that follow."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np

from qtrader.forecast.features import Stock, daily_variance, matrix, mean

STOP_MOVES, TARGET_MOVES, LONGEST = 2.0, 3.0, 20  # the desk's own kind of exit, in usual daily ranges


@dataclass(frozen=True)
class Question:
    name: str
    asks: str
    kind: Literal["move", "chance"]
    days: int


QUESTIONS = {
    q.name: q
    for q in (
        Question("move_1", "how much the price will move tomorrow", "move", 1),
        Question("move_5", "how much the price will move a day, over the next 5 days", "move", 5),
        Question("move_22", "how much the price will move a day, over the next 22 days", "move", 22),
        Question(
            "up_5", "whether buying tomorrow and selling after 5 days makes money after costs", "chance", 5
        ),
        Question(
            "up_20", "whether buying tomorrow and selling after 20 days makes money after costs", "chance", 20
        ),
        Question(
            "target_first",
            "whether a trade reaches its target before its stop, within 20 days",
            "chance",
            LONGEST,
        ),
    )
}


@dataclass
class Data:
    question: Question
    stocks: list[Stock]
    stock: np.ndarray  # which stock each row is about
    place: np.ndarray  # which day of that stock
    day: np.ndarray
    ends: np.ndarray  # the last day the outcome depends on
    X: np.ndarray
    y: np.ndarray  # the outcome: a variance, or 1 and 0
    result: np.ndarray  # what the trade made after costs, for a chance
    usual: np.ndarray  # the simple forecast for a move: the last 20 days


def outcomes(question: Question, s: Stock, cost: float) -> tuple[np.ndarray, np.ndarray]:
    """The outcome of each day and the result of the trade. nan where it is not known yet."""
    n, h = len(s), question.days
    y, result = np.full(n, np.nan), np.full(n, np.nan)
    if question.kind == "move":
        ahead = mean(daily_variance(s), h)
        y[:-h] = ahead[h:]
        return y, result
    if question.name.startswith("up"):
        result[: n - h] = s.close[h:] / s.open[1 : n - h + 1] - 1 - cost
        y[: n - h] = result[: n - h] > 0
        return y, result
    reach = np.sqrt(mean(daily_variance(s), 14))
    for i in range(n - h):
        if np.isnan(reach[i]):
            continue
        paid = s.open[i + 1]
        stop, target = paid * (1 - STOP_MOVES * reach[i]), paid * (1 + TARGET_MOVES * reach[i])
        sold, won = s.close[i + h], 0.0
        for j in range(i + 1, i + h + 1):
            if s.low[j] <= stop:  # if both were touched on one day, the stop counts
                sold = stop if j == i + 1 else min(stop, s.open[j])
                break
            if s.high[j] >= target:
                sold, won = target, 1.0
                break
        y[i], result[i] = won, sold / paid - 1 - cost
    return y, result


def build(
    question: Question, stocks: Sequence[Stock], names: Sequence[str], cost: float, open_too: bool = False
) -> Data:
    """Every day of every stock whose features and outcome are known, in order of time.

    With `open_too`, also the days whose outcome is not known yet. Nothing may learn from those: y is nan.
    """
    parts = []
    for number, s in enumerate(stocks):
        y, result = outcomes(question, s, cost)
        X = matrix(s, names) if names else np.zeros((len(s), 0))
        usual = mean(daily_variance(s), 20)
        keep = np.flatnonzero((np.isfinite(y) | open_too) & np.isfinite(X).all(axis=1) & np.isfinite(usual))
        keep = keep[keep >= 66]
        ends = s.days[np.minimum(keep + question.days, len(s) - 1)]
        parts.append(
            (
                np.full(len(keep), number),
                keep,
                s.days[keep],
                ends,
                X[keep],
                y[keep],
                result[keep],
                usual[keep],
            )
        )
    joined = [np.concatenate(p) for p in zip(*parts, strict=True)]
    order = np.argsort(joined[2], kind="stable")
    return Data(question, list(stocks), *(column[order] for column in joined))
