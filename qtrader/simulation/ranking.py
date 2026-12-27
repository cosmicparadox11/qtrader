"""Two larger models that say which stocks will do best against the others over the next 60 trading days.

`blend` is the average of five models learned here. `tabicl` is a transformer for tables that was trained by
others and is shown examples from the past. It runs in a folder of its own, because it needs PyTorch. Neither
has passed the desk's exam, and neither is offered to the desk. They only trade pretend money.

A row is one stock on one day. Its inputs are places among the stocks of that day, so nothing in a row
depends on a later day. The outcome is the stock's place by what it made over the 60 days that followed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import subprocess
import tempfile
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np

from qtrader.forecast.features import CATALOGUE, Stock, mean
from qtrader.forecast.questions import Data, Question
from qtrader.paths import ROOT
from qtrader.simulation.engine import Table
from qtrader.simulation.models import FEATURES

BEST = Question("best_60", "which stocks will do best over 60 days, against the others", "chance", 60)
LONGER = ["return_120", "year_but_month", "below_year_high", "biggest_day", "move_120"]
PAST = 40  # the last days' returns, which only one of the five looks at
INPUTS = len(FEATURES) + len(LONGER) + 7  # and two of the sector, five of the whole market
FEWEST = 20  # stocks a day needs before a place among them means anything
BEST_SHARE = 0.8  # a model speaks for the best fifth of the day
SEED, THREADS = 7, 4
KINDS = ("blend", "tabicl")
HELPER = Path(__file__).with_name("tabicl_helper.py")
LONGEST_ANSWER = 1800  # seconds


class CannotAnswer(RuntimeError):
    """The transformer's folder is missing, was changed, or gave no answer."""


# --- the rows -------------------------------------------------------------------------


def places(table: np.ndarray) -> np.ndarray:
    """Each value's place among the stocks of its day, from -0.5 for the lowest to 0.5 for the highest."""
    out = np.full(table.shape, np.nan)
    for i, row in enumerate(table):
        known = np.flatnonzero(np.isfinite(row))
        if len(known) > FEWEST:
            order = np.argsort(np.argsort(row[known], kind="stable"), kind="stable")
            out[i, known] = order / (len(known) - 1) - 0.5
    return out


def _spread(table: Table, name: str) -> np.ndarray:
    """One feature of every stock, by trading day."""
    out = np.full(table.close.shape, np.nan)
    for i, s in enumerate(table.stocks):
        values, at = CATALOGUE[name][1](s), np.searchsorted(table.days, s.days)
        known = at < len(table.days)
        known &= table.days[np.minimum(at, len(table.days) - 1)] == s.days
        out[at[known], i] = values[known]
    return out


def _average(values: np.ndarray) -> np.ndarray:
    """Of each day, and nan where no stock is known."""
    known = np.isfinite(values)
    count = known.sum(axis=1)
    return np.where(count, np.where(known, values, 0).sum(axis=1) / np.maximum(count, 1), np.nan)


def inputs(table: Table) -> np.ndarray:
    """Day by stock by input. The first INPUTS are what most models look at, then come the last 40 days."""
    found = {name: _spread(table, name) for name in [*FEATURES, *LONGER]}
    columns = [places(found[name]).astype(np.float32) for name in [*FEATURES, *LONGER]]
    sectors = np.array([table.sectors[s] for s in table.symbols])
    for name in ("return_20", "return_60"):  # how the stock's sector did
        values = np.full(table.close.shape, np.nan)
        for sector in np.unique(sectors):
            values[:, sectors == sector] = _average(found[name][:, sectors == sector])[:, None]
        columns.append(places(np.where(np.isfinite(found[name]), values, np.nan)))

    day = np.nan_to_num(_average(found["return_1"]))
    level = np.cumsum(day)

    def over(days: int) -> np.ndarray:
        out = np.zeros(len(level))
        out[days:] = level[days:] - level[:-days]
        return out

    above = np.where(np.isfinite(found["above_200"]), found["above_200"] > 0, np.nan)
    market = [
        over(20) * 5,
        over(60) * 3,
        over(250),
        np.nan_to_num(np.log(np.sqrt(np.maximum(mean(day**2, 20), 1e-10)))) + 4.5,
        np.nan_to_num(_average(above)) - 0.5,
    ]
    columns += [np.repeat(m[:, None], len(sectors), axis=1) for m in market]

    usual = np.maximum(np.exp(found["move_120"]), 0.004)
    own = np.nan_to_num(np.clip((found["return_1"] - day[:, None]) / usual, -4, 4))
    columns += [np.vstack([np.zeros((lag, own.shape[1])), own[: len(own) - lag]]) for lag in range(PAST)]
    return np.stack([c.astype(np.float32) for c in columns], axis=-1)


def build(stocks: Sequence[Stock], sectors: dict[str, str], days: Sequence[int], cost: float) -> Data:
    """Every stock on every day whose inputs are known. y is nan where the outcome is not known yet."""
    table, h = Table(stocks, sectors, days), BEST.days
    X, count = inputs(table), len(table.days)
    result = np.full(table.close.shape, np.nan)
    if count > h:
        result[:-h] = table.close[h:] / table.open[1 : count - h + 1] - 1 - cost
    keep, stock = np.nonzero(np.isfinite(X).all(axis=-1) & np.isfinite(table.close))
    return Data(
        BEST,
        list(stocks),
        stock,
        keep,  # which trading day
        table.days[keep],
        table.days[np.minimum(keep + h, count - 1)],
        X[keep, stock],
        places(result)[keep, stock],
        result[keep, stock],
        np.zeros(len(keep)),
    )


# --- keeping numbers -------------------------------------------------------------------


def pack(**arrays: np.ndarray) -> str:
    """Plain numbers as text. Reading them back can never run a program."""
    kept = io.BytesIO()
    np.savez_compressed(kept, **arrays)
    return base64.b64encode(kept.getvalue()).decode("ascii")


def unpack(text: str) -> dict[str, np.ndarray]:
    with np.load(io.BytesIO(base64.b64decode(text)), allow_pickle=False) as kept:
        return {name: kept[name] for name in kept.files}


# --- the five of the blend ---------------------------------------------------------------

TREES = {
    "learning_rate": 0.03, "feature_fraction": 0.6, "bagging_fraction": 0.6, "bagging_freq": 1,
    "lambda_l2": 10.0, "min_data_in_leaf": 1000, "verbosity": -1, "seed": SEED, "num_threads": THREADS,
    "deterministic": True, "force_row_wise": True,
}  # fmt: skip


def _deep_tree(X: np.ndarray, y: np.ndarray, day: np.ndarray) -> dict[str, Any]:
    import lightgbm

    settings = TREES | {"objective": "regression", "num_leaves": 31}
    return {"trees": lightgbm.train(settings, lightgbm.Dataset(X, y), 250).model_to_string()}


def _ranking_tree(X: np.ndarray, y: np.ndarray, day: np.ndarray) -> dict[str, Any]:
    """It learns to put the stocks of one day in order, and cares most about the top."""
    import lightgbm

    order = np.argsort(day, kind="stable")
    sizes = np.unique(day[order], return_counts=True)[1]
    fifth = np.minimum(((y + 0.5) * 5).astype(int), 4)
    settings = TREES | {"objective": "lambdarank", "num_leaves": 15, "lambdarank_truncation_level": 20}
    rows = lightgbm.Dataset(X[order], fifth[order], group=sizes)
    return {"trees": lightgbm.train(settings, rows, 200).model_to_string()}


def _random_trees(X: np.ndarray, y: np.ndarray, day: np.ndarray) -> dict[str, Any]:
    from sklearn.ensemble import ExtraTreesRegressor

    forest = ExtraTreesRegressor(
        200, min_samples_leaf=300, max_features=0.4, n_jobs=THREADS, random_state=SEED
    ).fit(X, y)
    trees = [e.tree_ for e in forest.estimators_]
    starts = np.cumsum([0] + [t.node_count for t in trees])
    return {
        "forest": pack(
            starts=starts[:-1],
            input=np.concatenate([t.feature for t in trees]).astype(np.int16),
            limit=np.concatenate([t.threshold for t in trees]),
            left=np.concatenate([t.children_left + s for t, s in zip(trees, starts, strict=False)]),
            right=np.concatenate([t.children_right + s for t, s in zip(trees, starts, strict=False)]),
            value=np.concatenate([t.value[:, 0, 0] for t in trees]),
        )
    }


def _through_forest(kept: dict[str, np.ndarray], X: np.ndarray) -> np.ndarray:
    total = np.zeros(len(X))
    for start in kept["starts"]:
        at = np.full(len(X), start)
        moving = np.flatnonzero(kept["input"][at] >= 0)  # below zero is a leaf
        while len(moving):
            node = at[moving]
            goes_left = X[moving, kept["input"][node]] <= kept["limit"][node]
            at[moving] = np.where(goes_left, kept["left"][node], kept["right"][node])
            moving = moving[kept["input"][at[moving]] >= 0]
        total += kept["value"][at]
    return total / len(kept["starts"])


def _net(X: np.ndarray, y: np.ndarray, day: np.ndarray, first: int) -> dict[str, Any]:
    """Three small neural networks. The newest days decide when each has learned enough."""
    from sklearn.neural_network import MLPRegressor

    middle, width = X.mean(axis=0), np.maximum(X.std(axis=0), 1e-6)
    Z, days = np.clip((X - middle) / width, -5, 5), np.unique(day)
    held = days[-min(250, len(days) // 3)]
    learn, check = np.flatnonzero(day < held - 90), day >= held  # with a gap, as outcomes take 60 days
    if not len(learn):
        raise ValueError("too few days for the neural networks to learn from")
    kept: dict[str, np.ndarray] = {"middle": middle, "width": width}
    for n in range(3):
        net = MLPRegressor(
            hidden_layer_sizes=(first, 32), alpha=1e-2, batch_size=min(2048, len(learn)),
            learning_rate_init=5e-4, random_state=n,
        )  # fmt: skip
        chance, best, worse = np.random.default_rng(n), -9.0, 0
        for _ in range(12):
            mixed = learn[chance.permutation(len(learn))]
            net.partial_fit(Z[mixed], y[mixed])
            said = net.predict(Z[check])
            fit = float(np.corrcoef(said, y[check])[0, 1]) if said.std() > 0 else -1.0
            if fit > best:
                best, worse = fit, 0
                for i, (w, b) in enumerate(zip(net.coefs_, net.intercepts_, strict=True)):
                    kept[f"w{n}{i}"], kept[f"b{n}{i}"] = w.copy(), b.copy()
            else:
                worse += 1
                if worse == 3:
                    break
    return {"net": pack(**kept)}


def _through_net(kept: dict[str, np.ndarray], X: np.ndarray) -> np.ndarray:
    Z, total = np.clip((X - kept["middle"]) / kept["width"], -5, 5), np.zeros(len(X))
    for n in range(3):
        a = np.maximum(Z @ kept[f"w{n}0"] + kept[f"b{n}0"], 0)
        a = np.maximum(a @ kept[f"w{n}1"] + kept[f"b{n}1"], 0)
        total += (a @ kept[f"w{n}2"] + kept[f"b{n}2"])[:, 0]
    return total / 3


def _answers(fitted: dict[str, Any], X: np.ndarray) -> np.ndarray:
    if "trees" in fitted:
        import lightgbm

        return np.asarray(lightgbm.Booster(model_str=fitted["trees"]).predict(X, num_threads=THREADS))
    if "forest" in fitted:
        return _through_forest(unpack(fitted["forest"]), X)
    return _through_net(unpack(fitted["net"]), X)


def fit_blend(data: Data, known: np.ndarray) -> dict[str, Any]:
    known = known[data.place[known] % 2 == 0]  # neighbouring days say nearly the same
    X, y, day = data.X[known], data.y[known].astype(np.float32), data.day[known]
    short = X[:, :INPUTS]
    return {
        "deep tree": _deep_tree(short, y, day),
        "ranking tree": _ranking_tree(short, y, day),
        "random trees": _random_trees(short, y, day),
        "neural net": _net(short, y, day, 64),
        "deep sequence net": _net(X, y, day, 128),
    }


def by_day(day: np.ndarray, value: np.ndarray) -> np.ndarray:
    """The place of each value among those of its day."""
    out = np.empty(len(value))
    for d in np.unique(day):
        mine = day == d
        out[mine] = places(value[mine][None])[0]
    return out


def answer_blend(fitted: dict[str, Any], data: Data, rows: np.ndarray) -> np.ndarray:
    X, day = data.X[rows], data.day[rows]
    said = [
        by_day(day, _answers(member, X if name == "deep sequence net" else X[:, :INPUTS]))
        for name, member in fitted.items()
    ]
    return np.mean(said, axis=0)


# --- the transformer -----------------------------------------------------------------------


def _folder(variant: dict[str, Any]) -> Path:
    return (ROOT / variant["folder"]).resolve()


def _python(folder: Path) -> Path | None:
    places_ = (folder / ".venv/Scripts/python.exe", folder / ".venv/bin/python")
    return next((p for p in places_ if p.is_file()), None)


def missing(variant: dict[str, Any]) -> str | None:
    """Why the transformer cannot take part on this computer, or None."""
    folder = _folder(variant)
    if _python(folder) is None or not (folder / variant["file"]).is_file():
        return "its folder with PyTorch and the model is not on this computer"
    return None


def fit_tabicl(variant: dict[str, Any], data: Data, known: np.ndarray, day: int) -> dict[str, Any]:
    """It does not learn. What is kept are the examples it will be shown, drawn from what was known."""
    count = min(variant["examples"], len(known))
    drawn = [
        np.sort(np.random.default_rng([day, n]).choice(known, count, replace=False))
        for n in range(variant["rounds"])
    ]
    rows = np.concatenate(drawn)
    return {
        "examples": pack(X=data.X[rows, :INPUTS].astype(np.float16), y=data.y[rows].astype(np.float32)),
        "rounds": variant["rounds"],
    }


def answer_tabicl(
    variant: dict[str, Any], fitted: dict[str, Any], data: Data, rows: np.ndarray
) -> np.ndarray:
    """Ask the transformer in a program of its own. It gets numbers and no name, key or address."""
    folder = _folder(variant)
    python, weights = _python(folder), folder / variant["file"]
    if why := missing(variant):
        raise CannotAnswer(f"tabicl cannot answer: {why}")
    with weights.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != variant["sha256"]:
            raise CannotAnswer(f"tabicl cannot answer: {weights} is not the file that was checked")
    shown = unpack(fitted["examples"])
    needed = ("SYSTEMROOT", "PATH", "TEMP", "TMP", "NUMBER_OF_PROCESSORS", "HOME", "USERPROFILE")
    clean = {k: os.environ[k] for k in needed if k in os.environ} | {"HF_HUB_OFFLINE": "1"}
    with tempfile.TemporaryDirectory(prefix="tabicl-") as name:
        asked, answered = Path(name, "asked.npz"), Path(name, "answered.npz")
        np.savez(asked, X=shown["X"], y=shown["y"], Q=data.X[rows, :INPUTS], rounds=fitted["rounds"])
        try:
            done = subprocess.run(
                [str(python), "-I", "-X", "utf8", str(HELPER), str(weights), str(asked), str(answered)],
                cwd=name, env=clean, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=LONGEST_ANSWER,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            raise CannotAnswer("tabicl took longer than half an hour") from None
        if done.returncode or not answered.is_file():
            raise CannotAnswer("tabicl gave no answer: " + (done.stderr.strip()[-300:] or "it stopped"))
        with np.load(answered, allow_pickle=False) as kept:
            said = kept["said"].astype(float)
    if said.shape != (len(rows),) or not np.isfinite(said).all():
        raise CannotAnswer("tabicl did not answer for every stock")
    return said


# --- as a model of the simulation -----------------------------------------------------------


class Ranker:
    """Works like models.Model. What it says is a place among the stocks, and not a chance."""

    trades, question, shape = True, BEST, (BEST.name, True)

    def __init__(self, name: str, question: str, variant: dict[str, Any], trades: bool):
        if name not in KINDS or question != BEST.name or not trades:
            raise ValueError(f"{name} cannot answer {question}")
        self.name, self.kind, self.variant = name, name, variant

    def rows(
        self, stocks: Sequence[Stock], cost: float, sectors: dict[str, str], days: Sequence[int]
    ) -> Data:
        return build(stocks, sectors, days, cost)

    def fit(self, data: Data, day: int) -> dict[str, Any]:
        known = np.flatnonzero(np.isfinite(data.y) & (data.ends < day))
        if self.kind == "blend":
            return {"model": fit_blend(data, known), "usual": 0.0}
        return {"model": fit_tabicl(self.variant, data, known, day), "usual": 0.0}

    def forecast(
        self, fitted: dict[str, Any], data: Data, first: int, last: int
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The rows, what the model says of each, and where the best fifth of that day begins."""
        rows = np.flatnonzero((data.day >= first) & (data.day <= last))
        if not len(rows):
            return rows, np.empty(0), np.empty(0)
        if self.kind == "blend":
            value = answer_blend(fitted["model"], data, rows)
        else:
            value = answer_tabicl(self.variant, fitted["model"], data, rows)
        day, line = data.day[rows], np.empty(len(rows))
        for d in np.unique(day):
            line[day == d] = np.quantile(value[day == d], BEST_SHARE)
        return rows, value, line

    @staticmethod
    def wants(value: np.ndarray, usual: np.ndarray) -> np.ndarray:
        return value > usual

    def score(
        self, data: Data, rows: np.ndarray, value: np.ndarray, usual: np.ndarray
    ) -> list[dict[str, Any]]:
        """By day. The error is the number of picks that ended in the worse half. Half of them is a guess."""
        y, result, day, found = data.y[rows], data.result[rows], data.day[rows], []
        for d in np.unique(day):
            mine = (day == d) & np.isfinite(y)
            if not mine.any():
                continue
            buys = self.wants(value[mine], usual[mine])
            place, made = y[mine], result[mine]
            found.append(
                {
                    "day": date.fromordinal(int(d)),
                    "forecasts": int(mine.sum()),
                    "error": float((place[buys] < 0).sum()),
                    "simple": float(buys.sum() / 2),
                    "picks": int(buys.sum()),
                    "won": int((made[buys] > 0).sum()),
                    "picked_net": float(made[buys].sum()),
                    "any_net": float(made.sum()),
                }
            )
        return found
