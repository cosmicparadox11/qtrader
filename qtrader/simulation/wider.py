"""One more account: the blend, choosing among the 1,000 most traded companies instead of the 200 on the list.

It follows the same rules as every other account and starts on the same day with the same money. Its model is
the blend of ranking.py, learned on more companies. Which companies take part is decided anew for each day, by
what was traded in the 60 days before it, so today's size plays no role in the past.

Asking the feed for every company each day would take most of an hour. So the model puts the companies in
order every fifth trading day, as in the test it comes from, and in between only the prices of the best ones
and of what the account holds are fetched.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.feeds.upstox import Upstox
from qtrader.forecast.features import CATALOGUE, Stock, mean
from qtrader.forecast.questions import Data
from qtrader.harness.settings import Wider, load_simulation
from qtrader.research import scan
from qtrader.simulation import ranking
from qtrader.simulation import run as simulation
from qtrader.simulation.engine import Account, Floor, Table
from qtrader.simulation.models import FEATURES, picks
from qtrader.simulation.ranking import BEST, INPUTS, LONGER, PAST, Ranker, _average, places
from qtrader.trading.orders import money

NAME = simulation.WIDE
UNKNOWN = "not known"  # the sector of a company that is on no list with sectors
YEAR = 260  # days of prices without which nothing is said of a company
LOOK_BACK = timedelta(days=1100)  # what the inputs of one day need, with room to spare
RECENT = timedelta(days=400)  # what the rules of an account need

JUMP = 0.45  # in a session, as a logarithm: more than the exchange lets nearly any share move
COMES_BACK, WITHIN = 0.12, 10
MOST_JUMPS = 3
SPLITS = (1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 10, 2 / 3)


# --- mistakes in the prices of small companies ----------------------------------------------


def _jumps(close: np.ndarray, opened: np.ndarray) -> np.ndarray:
    before = close[:-1]
    far = (np.abs(np.log(close[1:] / before)) > JUMP) | (np.abs(np.log(opened[1:] / before)) > JUMP)
    return np.flatnonzero(far) + 1


def clean(bars: np.ndarray) -> list[np.ndarray]:
    """The series of one company, cut where a jump cannot be a gain or a loss.

    Columns: day, open, high, low, close, volume.

    The feed mixes up some small companies, whose price then flips between two levels. Days after which the
    old price is back are taken out. A company with three or more jumps left is not used at all. A jump up, a
    jump after a long pause and a fall to the ratio of a split begin a new series. Any other fall is real.
    """
    at = 0
    while len(later := [j for j in _jumps(bars[:, 4], bars[:, 1]) if j > at]):
        j = later[0]
        after = np.abs(np.log(bars[j + 1 : j + 1 + WITHIN, 4] / bars[j - 1, 4]))
        back = np.flatnonzero(after < COMES_BACK)
        if len(back):
            bars = np.delete(bars, slice(j, j + 1 + back[0]), axis=0)
            at = max(0, j - 2)
        else:
            at = j
    found = _jumps(bars[:, 4], bars[:, 1])
    if len(found) >= MOST_JUMPS:
        return []
    cuts = []
    for j in found:
        before, opened, closed = bars[j - 1, 4], bars[j, 1], bars[j, 4]
        up = closed > before or opened > before * 1.5
        paused = bars[j, 0] - bars[j - 1, 0] > 10
        if up or paused or min(abs(opened / before / s - 1) for s in SPLITS) < 0.04:
            cuts.append(j)
    return np.split(bars, cuts)


# --- prices -------------------------------------------------------------------------------------


def _bars(
    connection: psycopg.Connection, symbols: Sequence[str], since: date, until: date
) -> dict[str, np.ndarray]:
    found = {}
    with connection.cursor(row_factory=tuple_row, binary=True) as cursor:
        for symbol in symbols:  # one at a time, as millions of rows at once would not fit
            rows = cursor.execute(
                "SELECT (day - DATE '0001-01-01' + 1)::float8, open::float8, high::float8, low::float8, "
                "close::float8, volume::float8 FROM sim.bars WHERE symbol = %s AND day BETWEEN %s AND %s "
                "ORDER BY day",
                (symbol, since, until),
            ).fetchall()
            if rows:
                found[symbol] = np.array(rows)
    return found


def _stock(symbol: str, bars: np.ndarray) -> Stock:
    return Stock(symbol, bars[:, 0].astype(int), *bars[:, 1:].T)


def _series(
    bars: dict[str, np.ndarray], days: np.ndarray, sectors: dict[str, str]
) -> tuple[list[Stock], dict[str, str]]:
    """Every unbroken series of a year or more. The newest of a company has its name, older ones a number."""
    stocks, known = [], {}
    for symbol, all_ in bars.items():
        parts = clean(all_[np.isin(all_[:, 0], days)])
        for back, part in enumerate(reversed(parts)):
            if len(part) >= YEAR:
                stocks.append(_stock(symbol if back == 0 else f"{symbol}#{back}", part))
                known[stocks[-1].symbol] = sectors[symbol]
    return stocks, known


# --- what the model looks at -----------------------------------------------------------------------


def rows(
    stocks: Sequence[Stock], sectors: dict[str, str], days: np.ndarray, companies: int, cost: float,
    wanted: np.ndarray,
) -> Data:  # fmt: skip
    """The same inputs as ranking.build, for the most traded companies of each day. wanted: day by day.

    One column at a time, because all days of all companies would not fit in the memory of a usual computer.
    """
    shape = (len(days), len(stocks))
    places_ = [np.searchsorted(days, s.days) for s in stocks]

    def put(work_out: Any) -> np.ndarray:
        out = np.full(shape, np.nan, np.float32)
        for i, s in enumerate(stocks):
            out[places_[i], i] = work_out(s)
        return out

    names = [*FEATURES, *LONGER]
    found = {name: put(CATALOGUE[name][1]) for name in names}
    traded = put(lambda s: mean(s.close * s.volume, 60))
    for name in names:
        traded[~np.isfinite(found[name])] = np.nan
    takes_part = np.zeros(shape, bool)
    for d, row in enumerate(traded):
        known = np.sort(row[np.isfinite(row)])
        if len(known) > ranking.FEWEST:
            takes_part[d] = row >= known[-min(companies, len(known))]
    at, stock = np.nonzero(takes_part & wanted[:, None])

    def only(values: np.ndarray) -> np.ndarray:
        return np.where(takes_part, values, np.nan)

    X, column = np.empty((len(at), INPUTS + PAST), np.float32), 0
    for name in names:
        X[:, column] = places(only(found[name]))[at, stock]
        column += 1
    groups = np.array([sectors[s.symbol] for s in stocks])
    for name in ("return_20", "return_60"):
        values = np.full(shape, np.nan, np.float32)
        for group in np.unique(groups):
            mine = groups == group
            values[:, mine] = _average(only(found[name])[:, mine])[:, None]
        X[:, column] = places(only(values))[at, stock]
        column += 1
    day = np.nan_to_num(_average(only(found["return_1"])))
    level = np.cumsum(day)

    def over(count: int) -> np.ndarray:
        out = np.zeros(len(level))
        out[count:] = level[count:] - level[:-count]
        return out

    above = _average(only((found["above_200"] > 0).astype(np.float32)))
    for values in (
        over(20) * 5,
        over(60) * 3,
        over(250),
        np.nan_to_num(np.log(np.sqrt(np.maximum(np.nan_to_num(mean(day**2, 20)), 1e-10)))) + 4.5,
        np.nan_to_num(above) - 0.5,
    ):
        X[:, column] = values[at]
        column += 1
    usual = np.maximum(np.exp(found["move_120"]), 0.004)
    own = np.nan_to_num(np.clip((found["return_1"] - day[:, None]) / usual, -4, 4))
    del found
    for lag in range(PAST):
        X[:, column] = np.where(at >= lag, own[np.maximum(at - lag, 0), stock], 0)
        column += 1

    opened, closed, h = put(lambda s: s.open), put(lambda s: s.close), BEST.days
    for d in range(1, len(days)):  # what no longer trades is sold at its last price
        gone = np.isnan(closed[d])
        closed[d, gone] = closed[d - 1, gone]
    result = np.full(shape, np.nan, np.float32)
    if len(days) > h:
        result[:-h] = closed[h:] / opened[1 : len(days) - h + 1] - 1 - cost
    return Data(
        BEST,
        list(stocks),
        stock,
        at,
        days[at],
        days[np.minimum(at + h, len(days) - 1)],
        X,
        places(only(result))[at, stock],
        result[at, stock].astype(float),
        np.zeros(len(at)),
    )


def model_of() -> Ranker:
    """The same blend under a name of its own, so that both can be told apart in the books."""
    wide = Ranker("blend", BEST.name, {}, True)
    wide.name = NAME
    return wide


# --- the account ----------------------------------------------------------------------------------------


def kept(connection: psycopg.Connection, run: int) -> dict[str, Any] | None:
    return connection.execute("SELECT * FROM sim.wider WHERE run = %s", (run,)).fetchone()


def _days(connection: psycopg.Connection, fund: str) -> np.ndarray:
    found = connection.execute("SELECT day FROM sim.bars WHERE symbol = %s ORDER BY day", (fund,)).fetchall()
    return np.array([r["day"].toordinal() for r in found])


def _sectors(connection: psycopg.Connection) -> dict[str, str]:
    return {r["symbol"]: r["sector"] for r in connection.execute("SELECT symbol, sector FROM sim.stocks")}


def _learn(terms: simulation.Terms, wide: Wider, symbols: Sequence[str], day: date) -> dict[str, Any]:
    """The model as it would have been learned on the close of this day, from all prices since the start."""
    with money() as connection:
        days = _days(connection, terms.all.fund)
        bars = _bars(connection, symbols, date.min, day)
        sectors = _sectors(connection)
    days = days[days <= day.toordinal()]
    stocks, groups = _series(bars, days, sectors)
    del bars
    sampled = np.arange(len(days)) % wide.learn_from_every == 0
    data = rows(stocks, groups, days, wide.companies, terms.cost, sampled)
    return model_of().fit(data, day.toordinal())


def _ask(
    run: dict[str, Any], terms: simulation.Terms, wide: Wider, symbols: Sequence[str], day: date,
    model: dict[str, Any],
) -> tuple[dict[str, tuple[float, float]], list[str], Data]:  # fmt: skip
    """What the model says of each company after this close, and the best of them in order."""
    with money() as connection:
        days = _days(connection, terms.all.fund)
        since = min(day - LOOK_BACK, run["live_after"] - LOOK_BACK)
        bars, sectors = _bars(connection, symbols, since, day), _sectors(connection)
    days = days[(days <= day.toordinal()) & (days >= since.toordinal())]
    stocks, groups = _series(bars, days, sectors)
    data = rows(
        stocks, groups, days, wide.companies, terms.cost, days >= run["live_after"].toordinal()
    )  # every day since the start, so that older forecasts can be scored
    wanted = model_of()
    which, value, line = wanted.forecast(
        {"model": model, "usual": 0.0}, data, day.toordinal(), day.toordinal()
    )
    if not len(which):
        raise simulation.CannotSimulate(f"too few of the {wide.companies} companies have prices for {day}")
    said = {
        data.stocks[data.stock[r]].symbol: (float(v), float(u))
        for r, v, u in zip(which, value, line, strict=True)
    }
    return said, picks(data, which, value, line, wanted.wants)[day.toordinal()], data


def _floor(
    connection: psycopg.Connection, terms: simulation.Terms, names: Sequence[str], day: date,
    account: Account,
) -> Floor:  # fmt: skip
    """The market as this account meets it, with nothing that came after `day`."""
    days = _days(connection, terms.all.fund)
    days = days[(days <= day.toordinal()) & (days >= (day - RECENT).toordinal())]
    bars, sectors = _bars(connection, sorted(set(names)), day - RECENT, day), _sectors(connection)
    stocks = []
    for symbol, all_ in bars.items():
        parts = clean(all_[np.isin(all_[:, 0], days)])
        if not parts:
            continue
        if held := account.holdings.get(symbol):  # a jump the feed made up is neither a gain nor a loss of it
            bought = date.fromisoformat(held.bought_on).toordinal()
            part = next((p for p in parts if p[0, 0] <= bought <= p[-1, 0]), parts[-1])
        else:
            part = parts[-1]
        stocks.append(_stock(symbol, part))
    own = {s.symbol: s.symbol if sectors[s.symbol] == UNKNOWN else sectors[s.symbol] for s in stocks}
    for symbol in {*account.holdings, *(o.symbol for o in account.orders)} - own.keys():  # it has no price
        stocks.append(_stock(symbol, np.array([[days[-1], *[np.nan] * 5]])))
        own[symbol] = symbol if sectors[symbol] == UNKNOWN else sectors[symbol]
    return Floor(Table(stocks, own, days), terms.market, terms.rules)


def _to_fetch(connection: psycopg.Connection, wide: Wider, symbols: Sequence[str]) -> list[str]:
    """The most traded companies, and those of the rest that were left alone for the longest time."""
    ordered = [
        r["symbol"]
        for r in connection.execute(
            "SELECT s.symbol, s.fetched_at, (SELECT avg(close * volume) FROM (SELECT close, volume "
            "FROM sim.bars b WHERE b.symbol = s.symbol ORDER BY day DESC LIMIT 60) t) AS traded "
            "FROM sim.stocks s WHERE s.symbol = ANY(%s) ORDER BY traded DESC NULLS LAST, s.symbol",
            (list(symbols),),
        ).fetchall()
    ]
    most, rest = ordered[: wide.kept_fresh], ordered[wide.kept_fresh :]
    waiting = connection.execute(
        "SELECT symbol FROM sim.stocks WHERE symbol = ANY(%s) ORDER BY fetched_at NULLS FIRST, symbol "
        "LIMIT %s",
        (rest, wide.others_each_time),
    ).fetchall()
    return most + [r["symbol"] for r in waiting]


def _fetch(feed: Upstox, symbols: Sequence[str], terms: simulation.Terms, wide: Wider, now: datetime) -> None:
    pace = simulation.Pace(float(wide.seconds_between_requests))
    simulation.refresh(feed, symbols, terms.all.fund, terms.all.history_from, terms.market, now, pace)


def _store_said(connection: psycopg.Connection, run: dict, day: date, fitted: dict | None, said: dict,
                now: datetime) -> None:  # fmt: skip
    simulation._store_today(connection, run, model_of(), day, {"fitted": fitted, "said": said}, now)


def _not_yet_open(terms: simulation.Terms, day: date, now: datetime) -> bool:
    return now < terms.market.next_open(terms.market.close_of(day))


def add(config: Path, clock: Any, feed: Upstox | None = None, say: simulation.Say = print) -> None:
    """Let the account join the simulation that is under way. Only before its first opening, so that everybody
    starts on the same day."""
    feed = feed or Upstox(None)
    with db.only_one(simulation.LOCK) as alone:
        if not alone:
            raise simulation.Busy("the simulation is being worked on in another window")
        with money() as connection:
            run = simulation.current(connection)
            if run is None or run["status"] != "running":
                raise simulation.CannotSimulate("there is no simulation that is ready for another account")
            if kept(connection, run["id"]):
                raise simulation.CannotSimulate("this account is already part of the simulation")
        terms, day = simulation.Terms(run), run["live_after"]
        wide = load_simulation(config).wider
        if wide is None:
            raise simulation.CannotSimulate("config/simulation.yaml has no part named wider")
        late = "the others have begun to trade. This account can join before the first opening only"
        if run["through"] != day or not _not_yet_open(terms, day, clock()):
            raise simulation.CannotSimulate(late)
        sectors = {s["feed_key"]: s["sector"] for s in scan.read_list(wide.sector_list)}
        listed = [
            (s["trading_symbol"], s["name"], sectors.get(s["instrument_key"], UNKNOWN), s["instrument_key"])
            for s in feed.companies()
        ]
        symbols = sorted(s[0] for s in listed)
        with money() as connection, connection.cursor() as cursor:
            cursor.executemany(  # what the 200 have already is left as it is
                "INSERT INTO sim.stocks (symbol, name, sector, feed_key) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (symbol) DO NOTHING",
                listed,
            )
        say(f"fetching real daily prices of {len(symbols)} companies. The first time takes about two hours")
        _fetch(feed, symbols, terms, wide, clock())
        say("the model learns from them, which takes some minutes")
        fitted = _learn(terms, wide, symbols, day)
        said, choice, _ = _ask(run, terms, wide, symbols, day, fitted["model"])
        account = Account(NAME, terms.amount)
        with money() as connection:
            floor = _floor(connection, terms, choice, day, account)
            floor.plan(account, len(floor.table.days) - 1, [c for c in choice if c in floor.table.column])
            now = clock()
            if not _not_yet_open(terms, day, now):
                raise simulation.CannotSimulate(late)
            connection.execute(
                "INSERT INTO sim.wider VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (run["id"], Jsonb(wide.model_dump(mode="json")), symbols, day, day, choice, now),
            )
            _store_said(connection, run, day, fitted, said, now)
            simulation._store_account(connection, run, "live", account, None)
            db.record_event(
                connection, "person", "simulation.wider", {"run": run["id"], "companies": len(symbols)}
            )


def follow(run: dict[str, Any], feed: Upstox, now: datetime, say: simulation.Say) -> None:
    """Take in every close that the other accounts have taken in."""
    with money() as connection:
        row = kept(connection, run["id"])
        if row is None or row["through"] >= run["through"]:
            return
        terms, wide = simulation.Terms(run), Wider.model_validate(row["terms"])
        state = connection.execute(
            "SELECT state FROM sim.accounts WHERE run = %s AND leg = 'live' AND account = %s",
            (run["id"], NAME),
        ).fetchone()["state"]
        days = _days(connection, terms.all.fund)
        began, done, last = (
            int(np.searchsorted(days, d.toordinal()))
            for d in (run["live_after"], row["through"], run["through"])
        )
        ahead = range(done + 1, last + 1)
        asks = [d for d in ahead if (d - began) % wide.ask_every == 0]
        account, choice = Account.load(NAME, state), row["choice"]
        needed = {*account.holdings, *(o.symbol for o in account.orders), *choice[: wide.candidates]}
        if asks:
            needed |= set(_to_fetch(connection, wide, row["symbols"]))
    say(f"fetching real daily prices of {len(needed)} companies for the wider list")
    _fetch(feed, sorted(needed), terms, wide, now)
    for d in ahead:
        day, fitted, said, data = date.fromordinal(int(days[d])), None, {}, None
        if d in asks:
            with money() as connection:
                newest = connection.execute(
                    "SELECT day, fitted FROM sim.fits WHERE run = %s AND model = %s "
                    "ORDER BY day DESC LIMIT 1",
                    (run["id"], NAME),
                ).fetchone()
            model = newest["fitted"]
            if d - int(np.searchsorted(days, newest["day"].toordinal())) >= wide.learn_every:
                say("the model of the wider list learns again")
                fitted = _learn(terms, wide, row["symbols"], day)
                model = fitted["model"]
            said, choice, data = _ask(run, terms, wide, row["symbols"], day, model)
        with money() as connection:
            names = [*choice[: wide.candidates], *account.holdings, *(o.symbol for o in account.orders)]
            floor = _floor(connection, terms, names, day, account)
            at = len(floor.table.days) - 1
            simulation._restate(account, floor.table, at - 1, terms.rules.most_gap)
            floor.step(account, at)
            floor.plan(account, at, [c for c in choice[: wide.candidates] if c in floor.table.column])
            simulation._store_line(connection, run, "live", NAME, floor.table, [at], [account.worth])
            simulation._store_account(connection, run, "live", account, None)
            if d in asks:
                _store_said(connection, run, day, fitted, said, now)
                simulation._score_live(connection, run, model_of(), data)
            connection.execute(
                "UPDATE sim.wider SET through = %s, choice = %s, asked_on = CASE WHEN %s THEN %s "
                "ELSE asked_on END WHERE run = %s",
                (day, choice, d in asks, day, run["id"]),
            )
