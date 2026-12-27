"""Keeps the models: which one is on trial, which one the desk may read, and how each forecast turned out.

`daily` runs after each close, without any agent. It writes the day's forecasts, scores the ones whose outcome
is known, promotes a model that proved itself live and switches off one that no longer does.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from pydantic import BaseModel, ConfigDict, Field

from qtrader import db
from qtrader.forecast import kinds
from qtrader.forecast.exam import chosen, misfit
from qtrader.forecast.features import Stock, daily_variance, matrix, mean
from qtrader.forecast.questions import QUESTIONS, Data, outcomes
from qtrader.harness.settings import _read, load_settings, load_watchlist
from qtrader.markets import Market, load_market
from qtrader.markets.rulebook import Product
from qtrader.tools import bars as price_history
from qtrader.tools.backtest import MOST_BARS, POSITION
from qtrader.tools.bars import DataProblem

RECENT = 60  # trading days the daily check looks at
FEWEST = 20
MOST_STRANGE = 0.20  # share of inputs outside what the model was trained on


class ExamLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    least_days: int = Field(gt=300)
    least_stocks: int = Field(gt=0)
    shadow_days: int = Field(ge=20)
    retire_after_days: int = Field(gt=0)
    checks: dict[str, float]


def load_limits(config: Path) -> ExamLimits:
    return ExamLimits.model_validate(_read(config / "forecasts.yaml"))


# --- prices ----------------------------------------------------------------------


def costs(market: Market, config: Path) -> float:
    """What buying and selling costs together, as a share of the money: charges and slippage."""
    charges = market.round_trip(Product.DELIVERY, POSITION, Decimal(100))  # one price stands for all stocks
    return float(charges + 2 * load_settings(config).backtest_slippage_pct / 100)


def stocks_of(connection: psycopg.Connection, config: Path, now: datetime) -> tuple[list[dict], list[str]]:
    """The home market's watchlist stocks with prices that can be trusted, and what is wrong with the rest."""
    home = load_settings(config).home_market
    market, good, wrong = load_market(home), [], []
    for symbol in load_watchlist(config).get(home, []):
        try:
            row = price_history.find_instrument(connection, home, symbol)
            history = price_history.load_bars(connection, row["id"], now, MOST_BARS)
            history = price_history.usable_history(market, symbol, history, now)
        except DataProblem as problem:
            wrong.append(str(problem))
            continue
        sha = price_history.fingerprint(history)
        good.append(
            {"id": row["id"], "stock": Stock.of(symbol, history), "sha": sha, "made_up": row["is_synthetic"]}
        )
    real = [g for g in good if not g["made_up"]]
    return real or good, wrong  # made-up prices are only for a desk that has nothing else


def fingerprint(stocks: Sequence[dict]) -> str:
    return hashlib.sha256("".join(s["sha"] for s in stocks).encode()).hexdigest()


def ranges(X: np.ndarray) -> list[list[float]]:
    """Between which values nearly all training rows lay, by feature."""
    return [[float(v) for v in np.quantile(column, [0.005, 0.995])] for column in X.T]


# --- the daily work -----------------------------------------------------------------


def _latest(question: Any, stock: Stock, features: Sequence[str]) -> Data | None:
    """One row: the last day, whose outcome nobody knows yet."""
    X = matrix(stock, features)[-1:] if features else np.zeros((1, 0))
    usual = mean(daily_variance(stock), 20)[-1:]
    if len(stock) < 67 or not (np.isfinite(X).all() and np.isfinite(usual).all()):
        return None
    zero = np.zeros(1)
    place = np.array([len(stock) - 1])
    return Data(
        question, [stock], np.zeros(1, int), place, stock.days[-1:], stock.days[-1:], X, zero, zero, usual
    )


def daily(config: Path, now: datetime) -> list[str]:
    """Everything that is due. It may run as often as it likes: work that is done already is left alone."""
    with db.connect() as connection:
        versions = connection.execute(
            "SELECT v.*, e.made_up FROM models.versions v "
            "JOIN models.experiments e ON e.id = v.experiment_id WHERE v.status <> 'retired' ORDER BY v.id"
        ).fetchall()
        if not versions:
            return []
        stocks, wrong = stocks_of(connection, config, now)
        cost, limits = costs(load_market(load_settings(config).home_market), config), load_limits(config)
        for version in versions:
            if stocks and version["made_up"] and not stocks[0]["made_up"]:
                _retire(
                    connection, version, "it learned from made-up prices, and there are real ones now", now
                )
                continue
            for item in stocks:
                _forecast(connection, version, item, now)
                _score(connection, version, item, cost, now)
            _decide(connection, version, limits, now)
    return [f"no forecast: {w}" for w in wrong]


def _forecast(connection: psycopg.Connection, version: dict, item: dict, now: datetime) -> None:
    question = QUESTIONS[version["question"]]
    data = _latest(question, item["stock"], version["features"])
    if data is None:
        return
    value = float(kinds.predict(version["kind"], version["fitted"]["model"], data, np.array([0]))[0])
    usual = float(data.usual[0]) if question.kind == "move" else version["fitted"]["usual"]
    connection.execute(
        "INSERT INTO models.forecasts (version_id, instrument_id, day, value, usual, at) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (version["id"], item["id"], day_of(item["stock"].days[-1]), value, usual, now),
    )


def day_of(ordinal: int) -> Any:
    return datetime.fromordinal(int(ordinal)).date()


def _score(connection: psycopg.Connection, version: dict, item: dict, cost: float, now: datetime) -> None:
    waiting = connection.execute(
        "SELECT day FROM models.forecasts WHERE version_id = %s AND instrument_id = %s AND outcome IS NULL",
        (version["id"], item["id"]),
    ).fetchall()
    if not waiting:
        return
    stock = item["stock"]
    y, result = outcomes(QUESTIONS[version["question"]], stock, cost)
    place = {day_of(d): i for i, d in enumerate(stock.days)}
    for row in waiting:
        i = place.get(row["day"])
        if i is None or math.isnan(y[i]):
            continue
        made = None if math.isnan(result[i]) else float(result[i])
        connection.execute(
            "UPDATE models.forecasts SET outcome = %s, result = %s, scored_at = %s "
            "WHERE version_id = %s AND instrument_id = %s AND day = %s",
            (float(y[i]), made, now, version["id"], item["id"], row["day"]),
        )


def record_of(connection: psycopg.Connection, version: dict, days: int | None = None) -> dict[str, Any]:
    """How a model's live forecasts turned out, against the simple baseline."""
    rows = connection.execute(
        "SELECT day, value, usual, outcome, result FROM models.forecasts "
        "WHERE version_id = %s AND outcome IS NOT NULL ORDER BY day",
        (version["id"],),
    ).fetchall()
    every = sorted({r["day"] for r in rows})
    if days:
        rows = [r for r in rows if r["day"] in set(every[-days:])]
    if not rows:
        return {"days": 0, "forecasts": 0}
    value, usual, outcome = (np.array([float(r[k]) for r in rows]) for k in ("value", "usual", "outcome"))
    if QUESTIONS[version["question"]].kind == "move":
        ours, theirs = misfit(outcome, value), misfit(outcome, usual)
        skill, picks = 1 - ours.mean() / max(theirs.mean(), 1e-12), None
    else:
        skill = 1 - np.mean((value - outcome) ** 2) / max(np.mean((usual - outcome) ** 2), 1e-12)
        bought = chosen(value, usual)
        picks = (
            float(np.mean([r["result"] for r, b in zip(rows, bought, strict=True) if b]))
            if bought.any()
            else None
        )
    found = {
        "days": len({r["day"] for r in rows}),
        "forecasts": len(rows),
        "skill_pct": round(100 * float(skill), 1),
    }
    return found | ({"picks_net_pct": round(100 * picks, 2)} if picks is not None else {})


def _strange(connection: psycopg.Connection, version: dict, now: datetime) -> float:
    """The share of recent inputs that lie outside what the model was trained on."""
    known = version["fitted"]["ranges"]
    if not known:
        return 0.0
    outside, total = 0, 0
    for row in connection.execute(
        "SELECT DISTINCT instrument_id FROM models.forecasts WHERE version_id = %s", (version["id"],)
    ).fetchall():
        history = price_history.load_bars(connection, row["instrument_id"], now, 400)
        X = matrix(Stock.of("x", history), version["features"])[-20:]
        for column, (low, high) in zip(X.T, known, strict=True):
            outside += int(((column < low) | (column > high)).sum())
            total += len(column)
    return outside / max(total, 1)


def _retire(connection: psycopg.Connection, version: dict, why: str, now: datetime) -> None:
    connection.execute(
        "UPDATE models.versions SET status = 'retired', retired_on = %s, why = %s WHERE id = %s",
        (now.date(), why, version["id"]),
    )
    db.record_event(connection, "model-check", "model.retired", {"model": version["id"], "why": why})


def _decide(connection: psycopg.Connection, version: dict, limits: ExamLimits, now: datetime) -> None:
    """Only this code changes a model's status, and only by what its live forecasts showed."""
    today = now.date()
    live = record_of(connection, version, RECENT)

    def retire(row: dict, why: str) -> None:
        _retire(connection, row, why, now)

    if (today - version["shadow_from"]).days > limits.retire_after_days * 365 / 250:
        return retire(version, "it is too old. A newer one has to pass the exam")
    if version["status"] == "active":
        if live["days"] >= FEWEST and live["skill_pct"] <= 0:
            return retire(version, f"over the last {live['days']} days it did no better than the baseline")
        if (strange := _strange(connection, version, now)) > MOST_STRANGE:
            return retire(version, f"{strange:.0%} of its inputs are unlike anything it was trained on")
        return None
    if live["days"] < limits.shadow_days:
        return None
    if live["skill_pct"] <= 0 or live.get("picks_net_pct", 1) <= 0:
        return retire(version, f"it did not beat the baseline in {live['days']} days of live forecasts")
    for old in connection.execute(
        "SELECT * FROM models.versions WHERE question = %s AND status = 'active'", (version["question"],)
    ).fetchall():
        if record_of(connection, old, RECENT).get("skill_pct", 0) >= live["skill_pct"]:
            return retire(version, f"model {old['id']} did better over the same days")
        retire(old, f"model {version['id']} did better")
    connection.execute(
        "UPDATE models.versions SET status = 'active', active_from = %s WHERE id = %s", (today, version["id"])
    )
    db.record_event(connection, "model-check", "model.active", {"model": version["id"]} | live)
    return None


# --- what the desk reads ----------------------------------------------------------------


def forecasts_for(connection: psycopg.Connection, instrument_id: int) -> list[dict[str, Any]]:
    """What the models in use say about a stock since its latest close. Never one that is on trial."""
    rows = connection.execute(
        "SELECT v.*, f.day, f.value, f.usual FROM models.versions v "
        "JOIN models.forecasts f ON f.version_id = v.id AND f.instrument_id = %(i)s "
        "WHERE v.status = 'active' AND f.day = (SELECT max(trading_date) FROM market.bars "
        "  WHERE instrument_id = %(i)s) ORDER BY v.question",
        {"i": instrument_id},
    ).fetchall()
    found = []
    for row in rows:
        question = QUESTIONS[row["question"]]
        if question.kind == "move":
            value, usual = (f"{100 * math.sqrt(row[k]):.2f}% a day" for k in ("value", "usual"))
        else:
            value, usual = (f"{100 * row[k]:.0f}% likely" for k in ("value", "usual"))
        found.append(
            {
                "forecast": question.asks,
                "model": f"{row['kind']} {row['id']}",
                "made_on": str(row["day"]),
                "says": value,
                "simple_baseline_says": usual,
                "live_record": record_of(connection, row, RECENT),
            }
        )
    return found


def versions(connection: psycopg.Connection) -> list[dict[str, Any]]:
    """Every model that forecasts now, on trial or in use."""
    rows = connection.execute(
        "SELECT * FROM models.versions WHERE status <> 'retired' ORDER BY id"
    ).fetchall()
    return [
        {
            "model": row["id"],
            "question": row["question"],
            "kind": row["kind"],
            "features": row["features"],
            "status": "on trial" if row["status"] == "shadow" else "in use",
            "live_record": record_of(connection, row),
        }
        for row in rows
    ]


def short(row: dict[str, Any]) -> dict[str, Any]:
    """One attempt in a line: what it was and which checks it failed."""
    result = row["result"]
    return {
        "experiment": row["id"],
        "question": row["question"],
        "model": row["kind"],
        "features": row["features"],
        "passed": row["passed"],
        "skill_pct": result["skill_pct"],
        "failed": [
            f"{c['check']}: {c['seen']}, needed {c['needed']}" for c in result["checks"] if not c["passed"]
        ],
    }


def whole(row: dict[str, Any]) -> dict[str, Any]:
    result = row["result"]
    kept = {k: result[k] for k in ("variant", "variants", "periods", "rows", "numbers", "checks")}
    return short(row) | kept
