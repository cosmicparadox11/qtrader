"""The models. Each one is fitted to rows of past data and comes out as plain numbers that can be stored."""

from __future__ import annotations

from typing import Any

import numpy as np

from qtrader.forecast.features import Stock, daily_variance, mean
from qtrader.forecast.questions import Data

SEED = 7
VARIANTS: dict[str, list[dict[str, Any]]] = {
    "log_har": [{"lags": [1, 5, 22]}, {"lags": [1, 5, 22, 66]}],
    "garch": [{"window": 0}, {"window": 1000}],
    "average": [{"lags": [1, 5, 22], "window": 0}, {"lags": [1, 5, 22, 66], "window": 1000}],
    "logistic": [{"C": 0.01}, {"C": 0.1}, {"C": 1.0}],
    "lightgbm": [{"leaves": leaves, "least": least} for leaves in (4, 12) for least in (100, 300)],
}
ABOUT = {
    "log_har": ("move", "a regression on the moves of the last day, week and month. The classic to beat"),
    "garch": ("move", "one large move makes the next more likely, and calm returns over time"),
    "average": ("move", "the average of log_har and garch"),
    "logistic": ("chance", "a straight-line rule over the features you choose"),
    "lightgbm": ("chance", "many small decision trees over the features you choose"),
}
NEEDS_FEATURES = ("logistic", "lightgbm")


# --- how much will it move ----------------------------------------------------


def _lags(s: Stock, lags: list[int]) -> np.ndarray:
    variance = daily_variance(s)
    return np.column_stack([np.log(mean(variance, n)) for n in lags])


def _market_moves(data: Data, tables: list[np.ndarray]) -> list[np.ndarray]:
    """What the first two columns were on average over all stocks, on each day of each stock."""
    days, place = np.unique(np.concatenate([s.days for s in data.stocks]), return_inverse=True)
    moves = np.concatenate([t[:, :2] for t in tables])
    known = np.isfinite(moves).all(axis=1)
    count = np.maximum(np.bincount(place[known], minlength=len(days)), 1)
    middle = np.column_stack(
        [np.bincount(place[known], moves[known, i], minlength=len(days)) / count for i in (0, 1)]
    )
    return np.split(middle[place], np.cumsum([len(s) for s in data.stocks])[:-1])


def _har_rows(data: Data, rows: np.ndarray, lags: list[int], market: bool = False) -> np.ndarray:
    tables = [_lags(s, lags) for s in data.stocks]
    if market:
        tables = [np.column_stack(t) for t in zip(tables, _market_moves(data, tables), strict=True)]
    out = np.empty((len(rows), tables[0].shape[1]))
    for number, table in enumerate(tables):
        mine = data.stock[rows] == number
        out[mine] = table[data.place[rows][mine]]
    return np.column_stack([np.ones(len(rows)), out])


def _fit_har(data: Data, rows: np.ndarray, lags: list[int], market: bool = False) -> dict[str, Any]:
    """With `market`, it also looks at how much all stocks moved on average on the last day and week."""
    X, y = _har_rows(data, rows, lags, market), np.log(data.y[rows])
    weights = np.linalg.lstsq(X, y, rcond=None)[0]
    spread = float(np.var(y - X @ weights))
    return {"lags": lags, "weights": weights.tolist(), "spread": spread} | (
        {"market": True} if market else {}
    )


def _har(fitted: dict[str, Any], data: Data, rows: np.ndarray) -> np.ndarray:
    # The average of a variance is above what the average of its logarithm says, by half the spread.
    X = _har_rows(data, rows, fitted["lags"], fitted.get("market", False))
    return np.exp(X @ np.array(fitted["weights"]) + fitted["spread"] / 2)


def _returns(s: Stock) -> np.ndarray:
    return np.diff(np.log(s.close), prepend=np.log(s.close[0]))


def _squares(s: Stock, ranges: bool) -> np.ndarray:
    """How much each day moved: from its close alone, or from its whole range, which says far more."""
    if not ranges:
        return _returns(s) ** 2
    moves = daily_variance(s)
    return np.where(np.isnan(moves), _returns(s) ** 2, moves)


def _filter(r2: np.ndarray, usual: float, a: float, b: float) -> np.ndarray:
    """The variance expected for the day after each day."""
    out, now, base = np.empty(len(r2)), usual, usual * (1 - a - b)
    for i, value in enumerate(r2):
        now = base + a * value + b * now
        out[i] = now
    return out


def _fit_garch(data: Data, rows: np.ndarray, window: int, ranges: bool = False) -> dict[str, Any]:
    """One pair of weights per stock. Its long-run variance is the average of the days it was fitted on."""
    from scipy.optimize import minimize

    stocks = {}
    for number, s in enumerate(data.stocks):
        places = data.place[rows][data.stock[rows] == number]
        if len(places) < 250:
            continue
        r2 = _squares(s, ranges)[1 : places.max() + 1]
        r2 = r2[-window:] if window else r2
        usual = float(r2.mean())

        def misfit(x: np.ndarray, r2: np.ndarray = r2, usual: float = usual) -> float:
            a, b = x
            if a < 0 or b < 0 or a + b >= 0.999:
                return 1e9
            expected = np.concatenate([[usual], _filter(r2, usual, a, b)[:-1]])
            return float(np.mean(np.log(expected) + r2 / expected))

        best = minimize(misfit, [0.08, 0.88], method="Nelder-Mead", options={"maxiter": 60, "xatol": 1e-3})
        scale = float(np.nanmean(daily_variance(s)[places])) / usual
        stocks[s.symbol] = {"a": float(best.x[0]), "b": float(best.x[1]), "usual": usual, "scale": scale}
    if not stocks:
        raise ValueError("no stock has enough days for GARCH")
    return {"stocks": stocks} | ({"ranges": True} if ranges else {})


def _garch(fitted: dict[str, Any], data: Data, rows: np.ndarray) -> np.ndarray:
    out, h = np.full(len(rows), np.nan), data.question.days
    for number, s in enumerate(data.stocks):
        mine = data.stock[rows] == number
        known = fitted["stocks"].get(s.symbol)
        if known is None or not mine.any():
            continue
        a, b, usual = known["a"], known["b"], known["usual"]
        tomorrow = _filter(_squares(s, fitted.get("ranges", False)), usual, a, b)[data.place[rows][mine]]
        fade = np.mean([(a + b) ** k for k in range(h)])
        out[mine] = (usual + (tomorrow - usual) * fade) * known["scale"]
    return np.where(np.isnan(out), data.usual[rows], out)


# --- how likely is it ------------------------------------------------------------


def _fit_logistic(data: Data, rows: np.ndarray, C: float) -> dict[str, Any]:
    from sklearn.linear_model import LogisticRegression

    X = data.X[rows]
    middle, width = X.mean(axis=0), np.maximum(X.std(axis=0), 1e-9)
    model = LogisticRegression(C=C, max_iter=500).fit((X - middle) / width, data.y[rows])
    return {
        "middle": middle.tolist(),
        "width": width.tolist(),
        "weights": model.coef_[0].tolist(),
        "start": float(model.intercept_[0]),
    }


def _logistic(fitted: dict[str, Any], data: Data, rows: np.ndarray) -> np.ndarray:
    X = np.clip((data.X[rows] - np.array(fitted["middle"])) / np.array(fitted["width"]), -5, 5)
    return 1 / (1 + np.exp(-(X @ np.array(fitted["weights"]) + fitted["start"])))


def _fit_trees(data: Data, rows: np.ndarray, leaves: int, least: int) -> dict[str, Any]:
    import lightgbm

    settings = {
        "objective": "binary", "num_leaves": leaves, "min_data_in_leaf": least, "learning_rate": 0.03,
        "feature_fraction": 0.7, "bagging_fraction": 0.7, "bagging_freq": 1, "lambda_l2": 5.0,
        "verbosity": -1, "seed": SEED, "num_threads": 2, "deterministic": True, "force_row_wise": True,
    }  # fmt: skip
    booster = lightgbm.train(settings, lightgbm.Dataset(data.X[rows], data.y[rows]), num_boost_round=80)
    return {"trees": booster.model_to_string()}


def _trees(fitted: dict[str, Any], data: Data, rows: np.ndarray) -> np.ndarray:
    import lightgbm

    return np.asarray(lightgbm.Booster(model_str=fitted["trees"]).predict(data.X[rows], num_threads=2))


def fit(kind: str, variant: dict[str, Any], data: Data, rows: np.ndarray) -> dict[str, Any]:
    market, ranges = variant.get("market", False), variant.get("ranges", False)
    if kind == "log_har":
        return _fit_har(data, rows, variant["lags"], market)
    if kind == "garch":
        return _fit_garch(data, rows, variant["window"], ranges)
    if kind == "average":
        return {
            "har": _fit_har(data, rows, variant["lags"], market),
            "garch": _fit_garch(data, rows, variant["window"], ranges),
        }
    if len(np.unique(data.y[rows])) < 2:
        raise ValueError("the outcome was always the same")
    if kind == "logistic":
        return _fit_logistic(data, rows, variant["C"])
    return _fit_trees(data, rows, variant["leaves"], variant["least"])


def predict(kind: str, fitted: dict[str, Any], data: Data, rows: np.ndarray) -> np.ndarray:
    if kind == "average":
        return (_har(fitted["har"], data, rows) + _garch(fitted["garch"], data, rows)) / 2
    return {"log_har": _har, "garch": _garch, "logistic": _logistic, "lightgbm": _trees}[kind](
        fitted, data, rows
    )
