"""Runs the simulation: fetches real prices, plays the past once, then follows every new close.

A run has two legs, and every account starts each of them with the same money. In the replay the models trade
the last two years as if they were new. After that it follows real prices as they come. A close that is taken
in late still uses only what was known by then. The agents take part only from then on: they may remember the
past, so a test on it would prove nothing.
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import psycopg
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from qtrader import db
from qtrader.feeds.source import HISTORY
from qtrader.feeds.upstox import FeedError, Upstox
from qtrader.forecast.features import Stock
from qtrader.harness.settings import Simulation, load_research, load_simulation
from qtrader.markets import Market, load_market
from qtrader.markets.rulebook import Product
from qtrader.research import scan
from qtrader.risk.settings import load_limits
from qtrader.simulation import ranking
from qtrader.simulation.engine import Account, Floor, Rules, Table, by_luck, hold_fund, paise, play
from qtrader.simulation.models import Model, picks
from qtrader.simulation.ranking import Ranker
from qtrader.trading.orders import money

AGENTS, RULE, FUND, LUCK, WIDE = "agents", "rule", "fund", "luck", "wide"
LOCK = "simulation"
FEEDS_AT_ONCE = 4
FEWEST_DAYS = 756  # before the replay, so that a model has about three years to learn from
MOST_MISSING = 0.1  # share of the stocks that may lack a day's prices
RESTATED = Decimal("0.02")  # a stored close that differs by more was changed by a split or a bonus issue
BIG_MOVE = 0.25
PART = timedelta(days=3285)  # nine years, as the feed refuses more than ten at once
BETWEEN_REQUESTS = 0.2  # seconds, when years of prices are fetched
NO_MARKET_JUMPS = 0.45  # in a day, as a logarithm. Only looked for in what is older than ten years

Say = Callable[[str], None]


class CannotSimulate(ValueError):
    """Why there is no simulation to start or to go on with."""


class Busy(CannotSimulate):
    """Another window is at it."""


# --- starting and stopping ---------------------------------------------------------


def current(connection: psycopg.Connection) -> dict[str, Any] | None:
    return connection.execute("SELECT * FROM sim.runs WHERE status <> 'stopped'").fetchone()


def begin(config: Path, amount: Decimal | None, now: datetime) -> dict[str, Any]:
    terms = load_simulation(config)
    amount = terms.amount if amount is None else amount
    if amount != amount.quantize(Decimal("0.01")) or amount >= 10**12:
        raise CannotSimulate("give the amount in rupees, with at most two decimals")
    if amount < terms.least_amount:
        raise CannotSimulate(f"the amount must be at least {terms.least_amount}: less buys almost no share")
    with money() as connection:
        if known := current(connection):
            raise CannotSimulate(
                f"a simulation with {known['amount']:,.2f} is under way. To start another, end it first "
                "with: uv run python -m qtrader simulate --stop"
            )
        research = load_research(config)
        kept = terms.model_dump(mode="json")
        # Whoever lacks the transformer's folder can still run a simulation. The page says it is left out.
        left_out = {
            name: why
            for name, m in terms.models.items()
            if name == "tabicl" and (why := ranking.missing(m.variant))
        }
        kept["models"] = {n: m for n, m in kept["models"].items() if n not in left_out}
        kept |= {
            "left_out": left_out,
            "market": research.market,
            "slippage_pct": str(load_limits(config).paper_slippage_pct),
        }
        row = connection.execute(
            "INSERT INTO sim.runs (amount, terms, started_at) VALUES (%s, %s, %s) RETURNING *",
            (amount, Jsonb(kept), now),
        ).fetchone()
        db.record_event(connection, "person", "simulation.started", {"run": row["id"], "amount": str(amount)})
    return row


def stop(now: datetime) -> bool:
    with money() as connection:
        row = connection.execute(
            "UPDATE sim.runs SET status = 'stopped', stopped_at = %s, doing = NULL "
            "WHERE status <> 'stopped' RETURNING id",
            (now,),
        ).fetchone()
        if row:
            db.record_event(connection, "person", "simulation.stopped", {"run": row["id"]})
    return row is not None


def due(connection: psycopg.Connection, now: datetime) -> bool:
    """Whether there is a close that the simulation has not taken in yet."""
    run = current(connection)
    if run is None:
        return False
    if run["status"] == "preparing":
        return True
    if run["through"] < load_market(run["terms"]["market"]).last_close(now).date():
        return True
    wider = connection.execute("SELECT through FROM sim.wider WHERE run = %s", (run["id"],)).fetchone()
    return wider is not None and wider["through"] < run["through"]


# --- one run and its rules ------------------------------------------------------------


class Terms:
    """What a run started with. The files in config/ may have changed since."""

    def __init__(self, run: dict[str, Any]):
        kept = dict(run["terms"])
        self.market: Market = load_market(kept.pop("market"))
        self.left_out: dict[str, str] = kept.pop("left_out", {})
        if "calm_pct" not in kept:  # runs before 26 December 2026 had neither of these
            kept |= {"calm_pct": None, "history_from": None}
        slippage = Decimal(kept.pop("slippage_pct")) / 100
        self.all = Simulation.model_validate(kept)
        self.amount: Decimal = run["amount"]
        self.rules = Rules(
            self.all.positions, self.all.per_sector, self.all.stop_ranges, self.all.sessions,
            self.all.most_gap_pct / 100, slippage, self.all.calm_pct and self.all.calm_pct / 100,
        )  # fmt: skip
        # The models learn with what a place in an account of this size really pays.
        place = self.amount / self.all.positions
        charges = self.market.round_trip(Product.DELIVERY, place, Decimal(100))
        self.cost = float(charges + 2 * slippage)
        self.models: list[Model | Ranker] = [
            (Ranker if name in ranking.KINDS else Model)(name, m.question, m.variant, m.trades)
            for name, m in self.all.models.items()
        ]

    def refit(self, model: Model | Ranker) -> int:
        """After how many trading days it learns again."""
        return self.all.models[model.name].refit_sessions or self.all.refit_sessions


def _tell(run: dict[str, Any], say: Say, text: str) -> None:
    say(text)
    with money() as connection:
        connection.execute("UPDATE sim.runs SET doing = %s WHERE id = %s", (text, run["id"]))


# --- real prices --------------------------------------------------------------------------


def _list_stocks(run: dict[str, Any], terms: Terms, feed: Upstox, config: Path) -> list[str]:
    """The stocks of this run. They are fixed at its start."""
    if run["symbols"]:
        return run["symbols"]
    listed = scan.read_list(load_research(config).stock_list)
    fund = terms.all.fund
    rows = [(s["symbol"], s["name"], s["sector"], s["feed_key"]) for s in listed if s["symbol"] != fund]
    rows.append((fund, "the index fund", "fund", feed.listed(fund)["instrument_key"]))
    symbols = sorted(r[0] for r in rows if r[0] != fund)
    with money() as connection, connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO sim.stocks (symbol, name, sector, feed_key) VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (symbol) DO UPDATE SET name = excluded.name, sector = excluded.sector, "
            "feed_key = excluded.feed_key",
            rows,
        )
        connection.execute("UPDATE sim.runs SET symbols = %s WHERE id = %s", (symbols, run["id"]))
    run["symbols"] = symbols
    return symbols


class Pace:
    """Asking for twenty years of 200 stocks at full speed would break the feed's limit for a minute."""

    def __init__(self, seconds: float):
        self.lock, self.next, self.seconds = threading.Lock(), 0.0, seconds

    def wait(self) -> None:
        with self.lock:
            mine = max(self.next, time.monotonic())
            self.next = mine + self.seconds
        time.sleep(max(0.0, mine - time.monotonic()))


def _history(feed: Upstox, key: str, since: date | None, until: date, pace: Pace) -> list:
    """All daily prices since then, newest part first, because one request covers at most ten years."""
    if since is None:
        return feed.daily_bars(key, until - HISTORY, until)
    rows, end = [], until
    while end >= since:
        start = max(since, end - PART)
        pace.wait()
        try:
            part = feed.daily_bars(key, start, end)
        except FeedError as error:
            if rows and "(400)" in str(error):  # this is how the feed says that it has nothing older
                break
            raise
        if not part:
            break
        rows, end = part + rows, start - timedelta(days=1)
    return _believable(rows, until - HISTORY)


def _believable(rows: list, recent: date) -> list:
    """What is older than ten years holds mistakes: days without a price, and splits nobody worked in.

    Such a day is left out, and so is everything before a jump that no market makes.
    """
    old = [r for r in rows if r[0] < recent and min(r[1]) > 0 and r[2] >= 0]
    new = [r for r in rows if r[0] >= recent]
    after = old + new[:1]
    for i in range(len(old), 0, -1):
        if i == len(after):
            continue
        before = float(after[i - 1][1][3])
        moves = [float(p) / before for p in (after[i][1][0], after[i][1][3]) if p > 0]
        if any(abs(math.log(m)) > NO_MARKET_JUMPS for m in moves):
            return old[i:] + new
    return old + new


def _fetch(
    feed: Upstox, stock: dict[str, Any], since: date | None, until: date, now: datetime, pace: Pace
) -> None:
    """Bring one stock up to date. If the feed has changed its past, all of it is fetched again."""
    last, problem = stock["last"], None
    reached = stock["history_from"]
    if since and (reached is None or reached > since):
        last = None
    asked = since if last is None else reached
    try:
        if last:
            pace.wait()
            rows = feed.daily_bars(stock["feed_key"], last, until)
            if rows and (rows[0][0], rows[0][1][3]) != (last, stock["close"]):
                last = None
        if last is None:
            rows, asked = _history(feed, stock["feed_key"], since, until, pace), since
    except FeedError as error:
        rows, problem, asked = [], str(error), reached
    rows = list({row[0]: row for row in rows}.values())  # the feed gives some days twice
    # A price of zero is a mistake in the history, and so nothing before it is used.
    bad = [i for i, (_, prices, _) in enumerate(rows) if min(prices) <= 0]
    rows = rows[bad[-1] + 1 :] if bad else rows
    with money() as connection, connection.cursor() as cursor:
        if rows and last is None:
            cursor.execute("DELETE FROM sim.bars WHERE symbol = %s", (stock["symbol"],))
        with cursor.copy("COPY sim.bars FROM STDIN") as copy:
            for day, (opened, high, low, closed), volume in rows:
                if (last is None or day > last) and volume >= 0:  # below zero is a mistake of the feed
                    top, bottom = max(opened, high, closed), min(opened, low, closed)
                    copy.write_row((stock["symbol"], day, opened, top, bottom, closed, volume))
        cursor.execute(
            "UPDATE sim.stocks SET fetched_at = %s, problem = %s, history_from = %s WHERE symbol = %s",
            (now, problem, asked, stock["symbol"]),
        )


def refresh(
    feed: Upstox, symbols: Sequence[str], fund: str, since: date | None, market: Market, now: datetime,
    pace: Pace | None = None,
) -> None:  # fmt: skip
    """Fetch what is missing up to the last close. The fund comes first and says which day is the newest."""
    until, pace = market.last_close(now).date(), pace or Pace(BETWEEN_REQUESTS)
    with money() as connection:
        rows = connection.execute(
            "SELECT s.*, b.day AS last, b.close FROM sim.stocks s LEFT JOIN LATERAL (SELECT day, close "
            "FROM sim.bars WHERE symbol = s.symbol ORDER BY day DESC LIMIT 1) b ON true "
            "WHERE s.symbol = ANY(%s) ORDER BY s.symbol",
            ([*symbols, fund],),
        ).fetchall()

    def short(stock: dict[str, Any]) -> bool:
        return since is not None and (stock["history_from"] is None or stock["history_from"] > since)

    own = next(r for r in rows if r["symbol"] == fund)
    if own["last"] != until or short(own):
        _fetch(feed, own, since, until, now, pace)
    with money() as connection:
        newest = connection.execute(
            "SELECT max(day) AS day FROM sim.bars WHERE symbol = %s", (fund,)
        ).fetchone()["day"]
    if newest is None:
        raise CannotSimulate(f"the feed gave no prices for {fund}. Try again later")
    late = [r for r in rows if r["symbol"] != fund and (r["last"] is None or r["last"] < newest or short(r))]
    with ThreadPoolExecutor(FEEDS_AT_ONCE) as together:
        list(together.map(lambda s: _fetch(feed, s, since, newest, now, pace), late))


class Prices:
    """Everything stored for one run, as the models and the accounts need it."""

    def __init__(
        self, connection: psycopg.Connection, symbols: Sequence[str], fund: str, since: date = date.min
    ):
        with connection.cursor(row_factory=tuple_row, binary=True) as cursor:
            rows = cursor.execute(
                "SELECT symbol, day - DATE '0001-01-01' + 1, open::float8, high::float8, low::float8, "
                "close::float8, volume::float8 FROM sim.bars WHERE symbol = ANY(%s) AND day >= %s "
                "ORDER BY symbol, day",
                ([*symbols, fund], since),
            ).fetchall()
            sectors = dict(cursor.execute("SELECT symbol, sector FROM sim.stocks").fetchall())
        found: dict[str, list[tuple]] = {}
        for row in rows:
            found.setdefault(row[0], []).append(row[1:])
        stocks = {
            name: Stock(name, *(np.array(c) for c in zip(*some, strict=True))) for name, some in found.items()
        }
        if fund not in stocks:
            raise CannotSimulate(f"there are no prices for {fund}")
        own = stocks.pop(fund)
        self.stocks = list(stocks.values())
        self.table = Table(self.stocks, sectors, own.days)  # the fund trades on every trading day
        self.fund = {i: (float(own.open[i]), float(own.close[i])) for i in range(len(own))}

    @property
    def days(self) -> np.ndarray:
        return self.table.days

    def complete(self, day: int) -> bool:
        """Whether the feed has published this day for nearly every stock."""
        return float(np.isnan(self.table.close[day]).mean()) <= MOST_MISSING

    def big_moves(self, first: int) -> list[str]:
        """Changes of more than a quarter in a day. They count as real, although a few are demergers."""
        close, found = self.table.close, []
        for i in range(first, len(self.days)):
            with np.errstate(invalid="ignore"):
                move = close[i] / close[i - 1] - 1
            found += [
                f"{self.table.symbols[c]} {move[c]:+.0%} on {self.table.date(i):%d %b %Y}"
                for c in np.flatnonzero(np.abs(move) > BIG_MOVE)
            ]
        return found


# --- the replay ------------------------------------------------------------------------------


def _learn(
    model: Model | Ranker, stocks: list[Stock], sectors: dict[str, str], cost: float, days: np.ndarray,
    first: int, every: int,
) -> dict[str, Any]:  # fmt: skip
    """One model through the whole replay, learning again every so often. Runs in a process of its own."""
    data, last = model.rows(stocks, cost, sectors, days), len(days) - 1
    scores, bought = [], {}
    for start in range(first, last, every):
        fitted = model.fit(data, int(days[start]))
        until = min(start + every, last) - 1
        out = model.forecast(fitted, data, int(days[start]), int(days[until]))
        scores += model.score(data, *out)
        bought |= picks(data, *out, model.wants) if model.trades else {}
    return {"scores": scores, "picks": bought} | _today(model, data, int(days[last]))


def _today(
    model: Model | Ranker, data: Any, day: int, fitted: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What the model says after the close of `day`. It learns again first if it is given nothing."""
    new = fitted is None
    fitted = fitted or model.fit(data, day)
    rows, value, usual = model.forecast(fitted, data, day, day)
    said = {
        data.stocks[data.stock[row]].symbol: (float(v), float(u))
        for row, v, u in zip(rows, value, usual, strict=True)
    }
    wanted = picks(data, rows, value, usual, model.wants).get(day, []) if model.trades else []
    return {"fitted": fitted if new else None, "said": said, "wanted": wanted}


def _luck(
    stocks: list[Stock], sectors: dict[str, str], days: np.ndarray, market: str, rules: Rules,
    amount: Decimal, start: int, part: Sequence[int], runs: int,
) -> np.ndarray:  # fmt: skip
    floor = Floor(Table(stocks, sectors, days), load_market(market), rules)
    return by_luck(floor, amount, start, part, runs)


def _beats(ended: Decimal, luck: np.ndarray) -> float:
    return round(100 * float((luck[:, -1] < float(ended)).mean()), 1)


def _workers() -> int:
    """At most half of the computer, because the watch and the person use it too."""
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def _replay(run: dict[str, Any], terms: Terms, prices: Prices, now: datetime, say: Say) -> None:
    table, amount, sessions = prices.table, terms.amount, terms.all.replay_sessions
    first = len(prices.days) - sessions
    if first < FEWEST_DAYS:
        raise CannotSimulate(
            f"the models need {FEWEST_DAYS + sessions} days of prices, and there are {len(prices.days)}"
        )
    floor, part = Floor(table, terms.market, terms.rules), list(range(first, len(prices.days)))
    _tell(run, say, f"the models learn and trade {sessions} past days, which takes a few minutes")

    def job(m: Model | Ranker) -> tuple:
        return _learn, m, prices.stocks, table.sectors, terms.cost, prices.days, first - 1, terms.refit(m)

    with ProcessPoolExecutor(_workers()) as together:
        jobs = {m.name: together.submit(*job(m)) for m in terms.models if isinstance(m, Model)}
        random = together.submit(
            _luck, prices.stocks, table.sectors, prices.days, terms.market.code, terms.rules, amount,
            first - 1, part, terms.all.luck_runs,
        )  # fmt: skip
        learned, luck = {name: j.result() for name, j in jobs.items()}, random.result()
    for m in terms.models:
        if isinstance(m, Ranker):  # one at a time, each in a new process, because they need much memory
            _tell(run, say, f"{m.name} learns and trades {sessions} past days")
            with ProcessPoolExecutor(1) as alone:
                learned[m.name] = alone.submit(*job(m)).result()

    choosers: dict[str, Callable[[int], list[str]]] = {
        m.name: lambda day, found=learned[m.name]["picks"]: found.get(int(prices.days[day]), [])
        for m in terms.models
        if m.trades
    }
    choosers[RULE] = table.strongest
    last = len(prices.days) - 1
    with money() as connection:
        lines = {}
        for name, choose in choosers.items():
            account = Account(name, amount)
            floor.plan(account, first - 1, choose(first - 1))
            lines[name] = play(floor, account, part, choose, plan_last=False)
            _store_account(connection, run, "replay", account, _beats(account.worth, luck))
        lines[FUND] = hold_fund(floor, amount, prices.fund, part)
        for name, line in lines.items():
            _store_line(connection, run, "replay", name, table, part, line)
        _store_state(connection, run, "replay", FUND, {}, _beats(lines[FUND][-1], luck))
        _store_luck(connection, run, "replay", table, part, luck, part)
        for m in terms.models:
            _store_scores(connection, run, "replay", m.name, learned[m.name]["scores"])
            _store_today(connection, run, m, table.date(last), learned[m.name], now)

        # From here on nobody knows what comes next. Everyone begins again with the same money.
        for name in [*choosers, AGENTS]:
            account = Account(name, amount)
            if name != AGENTS:
                wanted = table.strongest(last) if name == RULE else learned[name]["wanted"]
                floor.plan(account, last, wanted)
            _store_account(connection, run, "live", account, None)
        notes = [
            f"{floor.dear(amount, last)} of {len(prices.stocks)} stocks cost more than one place in the "
            "account, so nobody can buy them"
        ]
        notes += [f"{name} takes no part: {why}" for name, why in terms.left_out.items()]
        if moves := prices.big_moves(first):
            notes.append(
                "moves of more than a quarter in one day count as real, although some are companies that "
                "split off a part: " + ", ".join(moves)
            )
        day = table.date(last)
        connection.execute(
            "UPDATE sim.runs SET status = 'running', replay_from = %s, live_after = %s, through = %s, "
            "doing = NULL, notes = %s WHERE id = %s AND status = 'preparing'",
            (table.date(first), day, day, Jsonb(notes), run["id"]),
        )
        db.record_event(connection, "simulation", "simulation.running", {"run": run["id"], "after": str(day)})


# --- every new close ----------------------------------------------------------------------------


def _restate(account: Account, table: Table, day: int, most_gap: Decimal) -> None:
    """After a split or a bonus issue the feed changes the past, so there are more shares at a lower price.

    What an account knows of the last close is compared with what is stored for it now. A part of a share is
    paid out.
    """

    def ratio(symbol: str, known: Decimal) -> Decimal:
        closes = table.close[: day + 1, table.column[symbol]] if symbol in table.column else np.array([])
        closes = closes[np.isfinite(closes)]
        found = known / paise(closes[-1]) if len(closes) else Decimal(1)
        return found if abs(found - 1) > RESTATED else Decimal(1)

    for symbol, h in list(account.holdings.items()):
        if (by := ratio(symbol, h.price)) != 1:
            whole = int(h.quantity * by + Decimal("0.001"))  # 1.9999 shares are 2, by rounding of the prices
            h.paid, h.stop, h.price = (paise(v / by) for v in (h.paid, h.stop, h.price))
            account.cash += max((h.quantity * by - whole) * h.price, Decimal(0)).quantize(Decimal("0.01"))
            h.quantity = whole
            if not whole:
                del account.holdings[symbol]
    for order in account.orders:
        if (by := ratio(order.symbol, order.limit / (1 + most_gap))) != 1:
            order.quantity = max(int(order.quantity * by), 1)
            order.limit, order.range = paise(order.limit / by), paise(order.range / by)


def choice_for(connection: psycopg.Connection, run: dict[str, Any], day: date, market: Market) -> dict | None:
    """What the agents chose on this close, if they were done before the market opened again."""
    opens = market.next_open(market.close_of(day))
    row = connection.execute(
        "SELECT choice FROM sim.rounds WHERE run = %s AND day = %s AND status = 'done' AND finished_at < %s "
        "ORDER BY finished_at DESC LIMIT 1",
        (run["id"], day, opens),
    ).fetchone()
    return row and row["choice"]


def _accounts(connection: psycopg.Connection, run: dict[str, Any]) -> list[Account]:
    rows = connection.execute(
        "SELECT account, state FROM sim.accounts WHERE run = %s AND leg = 'live' AND account <> %s "
        "ORDER BY account",
        (run["id"], WIDE),  # wider.py moves that one
    ).fetchall()
    return [Account.load(r["account"], r["state"]) for r in rows if "cash" in r["state"]]


def _advance(run: dict[str, Any], terms: Terms, prices: Prices, day: int, now: datetime) -> None:
    """Take in one new close: the accounts first, then what the models say now, then how they did."""
    table, floor = prices.table, Floor(prices.table, terms.market, terms.rules)
    today, before = table.date(day), table.date(day - 1)
    began = int(np.searchsorted(prices.days, run["live_after"].toordinal())) + 1
    part = list(range(began, day + 1))
    with money() as connection:
        fits = connection.execute(
            "SELECT DISTINCT ON (model) * FROM sim.fits WHERE run = %s ORDER BY model, day DESC", (run["id"],)
        ).fetchall()
    known = {f["model"]: f for f in fits}
    said, tables = {}, {}
    for m in terms.models:
        if m.shape not in tables:
            tables[m.shape] = m.rows(prices.stocks, terms.cost, table.sectors, prices.days)
        age = day - int(np.searchsorted(prices.days, known[m.name]["day"].toordinal()))
        fitted = known[m.name] if age < terms.refit(m) else None
        old = fitted and {"model": fitted["fitted"], "usual": fitted["usual"]}
        said[m.name] = _today(m, tables[m.shape], int(prices.days[day]), old)
    luck = by_luck(floor, terms.amount, began - 1, part, terms.all.luck_runs)

    with money() as connection:
        for account in _accounts(connection, run):
            _restate(account, table, day - 1, terms.rules.most_gap)
            if account.name == AGENTS and (choice := choice_for(connection, run, before, terms.market)):
                account.leaving = [s["symbol"] for s in choice["sells"] if s["symbol"] in account.holdings]
                kept = [b for b in choice["buys"] if b.get("kept")]
                why = {b["symbol"]: b["why"] for b in kept}
                floor.plan(account, day - 1, [b["symbol"] for b in kept], why)
            floor.step(account, day)
            if account.name == RULE:
                floor.plan(account, day, table.strongest(day))
            elif account.name != AGENTS:
                floor.plan(account, day, said[account.name]["wanted"])
            _store_line(connection, run, "live", account.name, table, [day], [account.worth])
            _store_account(connection, run, "live", account, _beats(account.worth, luck))
        fund = hold_fund(floor, terms.amount, prices.fund, part)[-1:]
        _store_line(connection, run, "live", FUND, table, [day], fund)
        _store_state(connection, run, "live", FUND, {}, _beats(fund[0], luck))
        _store_luck(connection, run, "live", table, part, luck, [day])
        for m in terms.models:
            _store_today(connection, run, m, today, said[m.name], now)
            _score_live(connection, run, m, tables[m.shape])
        connection.execute("UPDATE sim.runs SET through = %s WHERE id = %s", (today, run["id"]))


def _score_live(
    connection: psycopg.Connection, run: dict[str, Any], model: Model | Ranker, data: Any
) -> None:
    """Score the stored forecasts of each day whose outcomes are all in."""
    rows = connection.execute(
        "SELECT day, symbol, value, usual FROM sim.forecasts f WHERE run = %(r)s AND model = %(m)s "
        "AND NOT EXISTS (SELECT 1 FROM sim.scores s WHERE s.run = f.run AND s.leg = 'live' "
        "AND s.model = f.model AND s.day = f.day)",
        {"r": run["id"], "m": model.name},
    ).fetchall()
    if not rows:
        return
    first = min(r["day"] for r in rows).toordinal()
    recent = np.flatnonzero(data.day >= first)
    place = {(int(data.day[i]), data.stocks[data.stock[i]].symbol): i for i in recent}
    found = [(place.get((r["day"].toordinal(), r["symbol"])), r["value"], r["usual"]) for r in rows]
    found = [f for f in found if f[0] is not None and np.isfinite(data.y[f[0]])]
    if not found:
        return
    index, value, usual = (np.array(c) for c in zip(*found, strict=True))
    # The last days of a stock that skipped a session come in late, so a day waits until most are there.
    counts = {day: sum(r["day"] == day for r in rows) for day in {r["day"] for r in rows}}
    scores = model.score(data, index, value, usual)
    ripe = [s for s in scores if s["forecasts"] >= (1 - MOST_MISSING) * counts[s["day"]]]
    _store_scores(connection, run, "live", model.name, ripe)


# --- storing ---------------------------------------------------------------------------------------


def _store_state(
    connection: psycopg.Connection, run: dict, leg: str, name: str, state: dict[str, Any], beats: float | None
) -> None:
    connection.execute(
        "INSERT INTO sim.accounts VALUES (%s, %s, %s, %s, %s) ON CONFLICT (run, leg, account) "
        "DO UPDATE SET state = excluded.state, beats = excluded.beats",
        (run["id"], leg, name, Jsonb(state), beats),
    )


def _store_account(
    connection: psycopg.Connection, run: dict, leg: str, account: Account, beats: float | None
) -> None:
    _store_state(connection, run, leg, account.name, account.state(), beats)
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO sim.trades (run, leg, account, symbol, quantity, bought_on, paid, sold_on, sold, "
            "charges, net, because, why) VALUES (%(run)s, %(leg)s, %(account)s, %(symbol)s, %(quantity)s, "
            "%(bought_on)s, %(paid)s, %(sold_on)s, %(sold)s, %(charges)s, %(net)s, %(because)s, %(why)s)",
            [t | {"run": run["id"], "leg": leg, "account": account.name} for t in account.closed],
        )
    account.closed = []


def _store_line(
    connection: psycopg.Connection, run: dict, leg: str, name: str, table: Table, days: Sequence[int],
    line: Sequence[Any],
) -> None:  # fmt: skip
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO sim.equity VALUES (%s, %s, %s, %s, %s)",
            [(run["id"], leg, name, table.date(d), w) for d, w in zip(days, line, strict=True)],
        )


def _store_luck(
    connection: psycopg.Connection, run: dict, leg: str, table: Table, part: Sequence[int],
    luck: np.ndarray, wanted: Sequence[int],
) -> None:  # fmt: skip
    """The middle account of those that chose at random, and between which values most of them lay."""
    places = [part.index(d) for d in wanted]
    for name, share in ((LUCK, 50), ("luck_low", 10), ("luck_high", 90)):
        line = [paise(v) for v in np.percentile(luck[:, places], share, axis=0)]
        _store_line(connection, run, leg, name, table, wanted, line)
    ended = sorted(round(float(v), 2) for v in luck[:, -1])
    _store_state(connection, run, leg, LUCK, {"ended": ended}, None)


def _store_scores(connection: psycopg.Connection, run: dict, leg: str, name: str, scores: list[dict]) -> None:
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO sim.scores VALUES (%(run)s, %(leg)s, %(model)s, %(day)s, %(forecasts)s, %(error)s, "
            "%(simple)s, %(picks)s, %(won)s, %(picked_net)s, %(any_net)s)",
            [s | {"run": run["id"], "leg": leg, "model": name} for s in scores],
        )


def _store_today(
    connection: psycopg.Connection,
    run: dict,
    model: Model | Ranker,
    day: date,
    said: dict[str, Any],
    now: datetime,
) -> None:
    if fitted := said["fitted"]:
        connection.execute(
            "INSERT INTO sim.fits VALUES (%s, %s, %s, %s, %s)",
            (run["id"], model.name, day, Jsonb(fitted["model"]), fitted["usual"]),
        )
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO sim.forecasts VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [(run["id"], model.name, day, s, v, u, now) for s, (v, u) in said["said"].items()],
        )


# --- everything that is due --------------------------------------------------------------------------


def work(config: Path, now: datetime, feed: Upstox | None = None, say: Say = print) -> dict[str, Any]:
    """Prepare the simulation, or take in every close since the last time. It may run as often as you like."""
    feed = feed or Upstox(None)  # daily prices are answered without a key
    with db.only_one(LOCK) as alone:
        if not alone:
            raise Busy("the simulation is being worked on in another window")
        with money() as connection:
            run = current(connection)
        if run is None:
            raise CannotSimulate("no simulation is under way. Start one with --amount 10000")
        terms = Terms(run)
        symbols = _list_stocks(run, terms, feed, config)
        _tell(run, say, f"fetching real daily prices of {len(symbols)} stocks")
        refresh(feed, symbols, terms.all.fund, terms.all.history_from, terms.market, now)
        with money() as connection:
            prices = Prices(connection, symbols, terms.all.fund)
        if run["status"] == "preparing":
            _replay(run, terms, prices, now, say)
        else:
            first = int(np.searchsorted(prices.days, run["through"].toordinal())) + 1
            for day in range(first, len(prices.days)):
                if not prices.complete(day):
                    say(f"the prices of {prices.table.date(day):%d %b %Y} are not all published yet")
                    break
                _tell(run, say, f"taking in {prices.table.date(day):%d %b %Y}")
                _advance(run, terms, prices, day, now)
        with money() as connection:
            run = current(connection)
        if run["status"] == "running":  # last, so that trouble with it holds up nobody else
            from qtrader.simulation import wider

            wider.follow(run, feed, now, lambda text: _tell(run, say, text))
        with money() as connection:
            connection.execute("UPDATE sim.runs SET doing = NULL WHERE id = %s", (run["id"],))
            return connection.execute("SELECT * FROM sim.runs WHERE id = %s", (run["id"],)).fetchone()
