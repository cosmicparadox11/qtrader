"""The exam a model has to pass. It is written to fail models that are lucky, leaky or overfitted.

Training rows whose outcome reaches into the test days are removed (purging), and a gap is left after the test
days (embargo). The edge is judged once per holding period, so that overlapping trades do not count twice.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import date
from itertools import combinations
from typing import Any

import numpy as np

from qtrader.forecast import kinds
from qtrader.forecast.features import looks_ahead
from qtrader.forecast.questions import Data

FOLDS, GROUPS, HELD_OUT = 6, 6, 2
Split = tuple[np.ndarray, np.ndarray]


# --- splitting time ------------------------------------------------------------


def walk_forward(data: Data, folds: int = FOLDS, start: int | None = None) -> list[Split]:
    """Train on everything before, test on the next stretch. The first 40% is only ever trained on."""
    days = np.unique(data.day)
    if start is not None:  # a downloaded model may only be tested on days after it was made
        days = days[days >= start]
        edges = np.linspace(0, len(days), folds + 1).astype(int)
    else:
        edges = np.linspace(int(len(days) * 0.4), len(days), folds + 1).astype(int)
    splits = []
    for a, b in zip(edges, edges[1:], strict=False):
        if b <= a:
            continue
        test = np.flatnonzero((data.day >= days[a]) & (data.day <= days[b - 1]))
        splits.append((np.flatnonzero(data.ends < days[a]), test))
    return splits


def mixed_splits(data: Data) -> list[Split]:
    """Every choice of 2 of 6 stretches for testing, trained on the rest (combinatorial purged)."""
    days = np.unique(data.day)
    edges = np.linspace(0, len(days), GROUPS + 1).astype(int)
    gap = data.question.days
    splits = []
    for held in combinations(range(GROUPS), HELD_OUT):
        test, clean = np.zeros(len(data.day), bool), np.ones(len(data.day), bool)
        for g in held:
            first, last = days[edges[g]], days[edges[g + 1] - 1]
            mine = (data.day >= first) & (data.day <= last)
            until = data.ends[mine].max()
            after = days[min(np.searchsorted(days, until) + gap, len(days) - 1)]
            test |= mine
            clean &= (data.ends < first) | (data.day > after)
        splits.append((np.flatnonzero(clean), np.flatnonzero(test)))
    return splits


# --- judging forecasts -----------------------------------------------------------


@dataclass
class Judged:
    gains: np.ndarray  # one number per holding period: how much better than the baseline
    skill: float  # share of the baseline's error that is gone
    more: dict[str, float]


def misfit(actual: np.ndarray, forecast: np.ndarray) -> np.ndarray:
    """The usual loss for a variance (QLIKE). 0 is perfect."""
    ratio = actual / forecast
    return ratio - np.log(ratio) - 1


def _by_period(
    data: Data, rows: np.ndarray, values: np.ndarray, keep: np.ndarray | None = None
) -> np.ndarray:
    """The average of the rows of a day, for one day in every holding period. A day with nothing counts 0."""
    days = np.unique(data.day[rows])[:: data.question.days]
    out = np.zeros(len(days))
    for i, day in enumerate(days):
        mine = data.day[rows] == day
        mine = mine if keep is None else mine & keep
        out[i] = values[mine].mean() if mine.any() else 0.0
    return out


def chosen(p: np.ndarray, usual: np.ndarray) -> np.ndarray:
    """A forecast speaks for buying when success is likelier than not, and likelier than usual."""
    return (p > 0.5) & (p > usual)


def judge(data: Data, rows: np.ndarray, forecast: np.ndarray, usual: np.ndarray) -> Judged:
    y = data.y[rows]
    if data.question.kind == "move":
        ours, theirs = misfit(y, forecast), misfit(y, usual)
        return Judged(_by_period(data, rows, theirs - ours), float(1 - ours.mean() / theirs.mean()), {})
    ours, theirs = np.mean((forecast - y) ** 2), np.mean((usual - y) ** 2)
    buys, result = chosen(forecast, usual), data.result[rows]
    picked, every = _by_period(data, rows, result, buys), _by_period(data, rows, result)
    more = {
        "auc": auc(y, forecast),
        "calibration_error": calibration_error(y, forecast),
        "share_bought": float(buys.mean()),
        "average_net_pct": float(result[buys].mean() * 100) if buys.any() else 0.0,
        "buying_always_net_pct": float(result.mean() * 100),
    }
    # The baseline is the better of buying every time and doing nothing.
    baseline = every if every.mean() > 0 else np.zeros(len(every))
    return Judged(picked - baseline, float(1 - ours / theirs), more)


def auc(y: np.ndarray, p: np.ndarray) -> float:
    from scipy.stats import rankdata

    good = y > 0.5
    if good.all() or not good.any():
        return 0.5
    return float((rankdata(p)[good].mean() - (good.sum() + 1) / 2) / (~good).sum())


def calibration_error(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    """In ten groups of equal size, the average gap between the forecast and what happened."""
    groups = np.array_split(np.argsort(p, kind="stable"), bins)
    return float(sum(abs(p[g].mean() - y[g].mean()) * len(g) for g in groups if len(g)) / len(p))


def deflated(gains: np.ndarray, attempts: int, others: list[float]) -> float:
    """The probability that the edge is above what the best of this many lucky attempts would show.

    Bailey and Lopez de Prado, The Deflated Sharpe Ratio (2014).
    """
    from scipy.stats import kurtosis, norm, skew  # slow to load, and the desk's tools must start fast

    n = len(gains)
    if n < 10 or gains.std() < 1e-12:
        return 0.0
    ratio = gains.mean() / gains.std(ddof=1)
    # With few earlier attempts, their spread is taken from theory instead: 1 over the number of periods.
    spread = math.sqrt(max(np.var(others, ddof=1) if len(others) > 2 else 0.0, 1 / n))
    lucky = 0.0
    if attempts > 1:
        euler = 0.5772156649
        lucky = spread * (
            (1 - euler) * norm.ppf(1 - 1 / attempts) + euler * norm.ppf(1 - 1 / (attempts * math.e))
        )
    bend = 1 - skew(gains) * ratio + (kurtosis(gains, fisher=False) - 1) / 4 * ratio**2
    return float(norm.cdf((ratio - lucky) * math.sqrt(n - 1) / math.sqrt(max(bend, 1e-9))))


def overfitting(table: np.ndarray, blocks: int = 8) -> float:
    """How often the variant that looks best on half the time does not beat the baseline on the other half.

    The probability of loss from Bailey, Borwein, Lopez de Prado and Zhu, The Probability of Backtest
    Overfitting (2016). Their rank measure needs many different variants, and there are only a few here.
    """
    parts = np.array_split(np.arange(len(table)), blocks)
    if min(map(len, parts)) < 1:
        return 1.0
    lost = []
    for half in combinations(range(blocks), blocks // 2):
        inside = table[np.concatenate([parts[i] for i in half])]
        outside = table[np.concatenate([parts[i] for i in range(blocks) if i not in half])]
        best = int(np.argmax(inside.mean(axis=0) / np.maximum(inside.std(axis=0), 1e-12)))
        lost.append(outside[:, best].mean() <= 0)
    return float(np.mean(lost))


# --- the exam ------------------------------------------------------------------------


def _out_of_sample(
    kind: str, variant: dict[str, Any], data: Data, splits: list[Split]
) -> tuple[np.ndarray, ...]:
    rows, forecasts, usual = [], [], []
    for train, test in splits:
        fitted = kinds.fit(kind, variant, data, train)
        rows.append(test)
        forecasts.append(kinds.predict(kind, fitted, data, test))
        base = data.usual[test] if data.question.kind == "move" else np.full(len(test), data.y[train].mean())
        usual.append(base)
    return tuple(np.concatenate(part) for part in (rows, forecasts, usual))


def examine(
    kind: str,
    data: Data,
    features: list[str],
    limits: dict[str, float],
    earlier: list[float],
    earlier_attempts: int,
    start: int | None = None,
) -> dict[str, Any]:
    """Test every variant of a model, pick the best and check it. Says what it saw at each check."""
    judged = []
    for variant in kinds.VARIANTS[kind]:
        out = _out_of_sample(kind, variant, data, walk_forward(data, start=start))
        judged.append(judge(data, *out))
    ratios = [float(j.gains.mean() / max(j.gains.std(), 1e-12)) for j in judged]
    best = int(np.argmax(ratios))
    mine, variant = judged[best], kinds.VARIANTS[kind][best]
    attempts = earlier_attempts + len(judged)
    won = []
    for split in mixed_splits(data) if start is None else []:
        result = judge(data, *_out_of_sample(kind, variant, data, [split]))
        won.append(bool(result.gains.mean() > 0))
    real = deflated(mine.gains, attempts, earlier + ratios)
    luck = overfitting(np.column_stack([j.gains for j in judged]))
    guilty = looks_ahead(data.stocks, features)

    def check(name: str, passed: bool, seen: Any, needed: str) -> dict[str, Any]:
        return {"check": name, "passed": bool(passed), "seen": seen, "needed": needed}

    n = len(mine.gains)
    checks = [
        check("no feature sees the future", not guilty, ", ".join(guilty) or "none does", "none"),
        check("smaller error than the baseline", mine.skill > 0, _pct(mine.skill), "above 0%"),
        check(
            "the edge is real after counting every attempt",
            real >= limits["deflated_probability"],
            f"{real:.2f} after {attempts} attempts and {n} periods",
            f"at least {limits['deflated_probability']}",
        ),
        check(
            "the best variant holds up on other days",
            luck <= limits["most_overfitting"],
            f"{luck:.2f}",
            f"at most {limits['most_overfitting']}",
        ),
    ]
    if won:
        share = sum(won) / len(won)
        needed = f"at least {limits['splits_won']}"
        checks.append(
            check("wins on mixed splits of time", share >= limits["splits_won"], f"{share:.2f}", needed)
        )
    if data.question.kind == "chance":
        gap, seen = mine.more["calibration_error"], mine.more["auc"]
        limit = limits["most_calibration_error"]
        checks += [
            check("its picks make money after costs", mine.more["average_net_pct"] > 0,
                  f"{mine.more['average_net_pct']:.2f}% a trade", "above 0%"),
            check("beats both buying every time and doing nothing", mine.gains.mean() > 0,
                  f"{mine.gains.mean() * 100:.2f}% a period", "above 0%"),
            check("stated chances come true", gap <= limit, f"{gap:.3f}", f"at most {limit}"),
            check("not too good to be true", seen <= limits["implausible_auc"], f"{seen:.2f}",
                  f"at most {limits['implausible_auc']}"),
        ]  # fmt: skip
    return {
        "variant": variant,
        "variants": len(judged),
        "ratios": [round(r, 6) for r in ratios],
        "periods": n,
        "rows": len(data.y),
        "skill_pct": round(mine.skill * 100, 2),
        "numbers": {k: round(v, 4) for k, v in mine.more.items()},
        "checks": checks,
        "passed": all(c["passed"] for c in checks),
    }


def challenge(kind: str, variant: dict[str, Any], data: Data) -> dict[str, Any]:
    """Three more ways to catch a model out, which the engineer does not see beforehand."""
    splits = walk_forward(data)
    rows, forecast, usual = _out_of_sample(kind, variant, data, splits)
    real = judge(data, rows, forecast, usual).skill

    def parts(names: np.ndarray, label: Any) -> list[dict[str, Any]]:
        found = []
        for value in np.unique(names):
            mine = names == value
            if mine.sum() >= 50:
                judged = judge(data, rows[mine], forecast[mine], usual[mine])
                skill = round(judged.skill * 100, 1)
                found.append({"part": label(value), "days": int(mine.sum()), "skill_pct": skill})
        return found

    # A model that still looks good after its lessons were shuffled learned from the test, not from the past.
    mixed = replace(data, y=data.y.copy())
    shuffled, random = [], np.random.default_rng(kinds.SEED)
    for train, test in splits:
        mixed.y[:] = data.y
        mixed.y[train] = random.permutation(data.y[train])
        shuffled.append(_out_of_sample(kind, variant, mixed, [(train, test)]))
    joined = tuple(np.concatenate(part) for part in zip(*shuffled, strict=True))
    nonsense = judge(data, *joined).skill
    years = np.array([date.fromordinal(int(d)).year for d in data.day[rows]])
    return {
        "skill_pct": round(real * 100, 1),
        "skill_pct_after_shuffling_what_it_learns_from": round(nonsense * 100, 1),
        "by_year": parts(years, lambda y: str(int(y))),
        "by_stock": parts(data.stock[rows], lambda i: data.stocks[int(i)].symbol),
        "better_than_shuffled": bool(real > nonsense),
    }


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"
