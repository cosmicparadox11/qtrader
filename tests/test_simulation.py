"""The simulation: pretend money on real prices, with the agents and the models side by side."""

import hashlib
import shutil
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import psycopg
import pytest
import yaml
from conftest import _name, copy_of
from fake_desk import answer, read, work
from test_indicators import INDIA

from qtrader import db, watch
from qtrader.dashboard.server import build
from qtrader.forecast.features import Stock
from qtrader.harness.desk import Desk, Refused
from qtrader.markets.rulebook import Product, Side
from qtrader.office.company import load_company
from qtrader.paths import CONFIG, ROOT
from qtrader.research import scan
from qtrader.simulation import ranking, show, wider
from qtrader.simulation import run as simulation
from qtrader.simulation.engine import Account, Floor, Rules, Table, hold_fund, play
from qtrader.simulation.models import Model, picks
from qtrader.simulation.round import SimulationRound

RULES = Rules(2, 1, Decimal(3), 5, Decimal("0.02"), Decimal("0.001"))
COUNT, REPLAY = 24, 60
FUND = "NIFTYBEES"
SECTORS = ("Banks", "Power", "Metals", "Health")


# --- one account, by hand -----------------------------------------------------------


def flat(symbol, days=40, price=100.0, **changes):
    """A stock that moves 1 up and down each day and closes where it opened. changes: day=(o, h, l, c)."""
    rows = [changes.get(f"d{i}", (price, price + 1, price - 1, price)) for i in range(days)]
    o, h, low, c = (np.array(x, float) for x in zip(*rows, strict=True))
    return Stock(symbol, np.arange(738000, 738000 + days), o, h, low, c, np.full(days, 1e6))


def floor_of(*stocks, rules=RULES):
    sectors = {s.symbol: f"sector {s.symbol}" for s in stocks}
    return Floor(Table(stocks, sectors, stocks[0].days), INDIA, rules)


def bought(floor, symbol="A", amount=10000):
    account = Account("x", Decimal(amount))
    floor.plan(account, 20, [symbol])
    floor.step(account, 21)
    return account


def test_a_purchase_and_its_sale_cost_what_the_market_charges():
    floor = floor_of(flat("A"))
    account = bought(floor)
    h = account.holdings["A"]
    # Half of 10,000 pays for 48 at the limit of 102, with charges. The opening price is paid, 0.1% dearer.
    assert (h.quantity, h.paid, h.stop) == (48, Decimal("100.10"), Decimal("94.10"))
    paid = INDIA.cost(Side.BUY, Product.DELIVERY, h.paid, h.quantity).total
    assert account.cash == 10000 - h.paid * h.quantity - paid
    assert account.worth == account.cash + 100 * h.quantity
    for day in range(22, 26):
        floor.step(account, day)
    [sale] = account.closed
    out = INDIA.cost(Side.SELL, Product.DELIVERY, Decimal("99.90"), h.quantity).total
    assert (sale["because"], sale["sold"]) == ("time", Decimal("99.90"))
    assert sale["net"] == (Decimal("99.90") - h.paid) * h.quantity - paid - out
    assert account.worth == account.cash == 10000 + sale["net"]


@pytest.mark.parametrize(
    "bar, sold",
    [((99, 100, 90, 97), "94.10"), ((85, 86, 80, 84), "85"), ((99, 100, 94.2, 97), None)],
)
def test_a_stop_sells_at_the_stop_or_lower_if_it_opens_below(bar, sold):
    floor = floor_of(flat("A", d22=bar))
    account = bought(floor)
    floor.step(account, 22)
    if sold is None:
        assert "A" in account.holdings
    else:
        assert account.closed[0]["because"] == "stop"
        assert account.closed[0]["sold"] == (Decimal(sold) * Decimal("0.999")).quantize(Decimal("0.01"))


def test_it_does_not_run_after_a_price_or_break_its_rules():
    leap = floor_of(flat("A", d21=(103, 104, 102, 103)))
    account = bought(leap)
    assert (account.holdings, account.missed, account.cash) == ({}, ["A"], 10000)
    stocks = [flat("A"), flat("B"), flat("C"), flat("DEAR", price=9000.0)]
    floor = Floor(Table(stocks, {"A": "x", "B": "x", "C": "y", "DEAR": "z"}, stocks[0].days), INDIA, RULES)
    account = Account("x", Decimal(10000))
    floor.plan(account, 20, ["DEAR", "A", "B", "C"])
    assert [o.symbol for o in account.orders] == ["A", "C"]  # one of each sector, and none too dear
    floor.step(account, 21)
    assert account.cash >= 0


# --- nobody sees ahead ----------------------------------------------------------------


def walk(seed, days, start=60.0):
    chance = np.random.default_rng(seed)
    close = (start + 15 * (seed % 9)) * np.exp(
        np.cumsum(chance.normal(0.0004 * (seed % 5), 0.015, len(days)))
    )
    opened = close * (1 + chance.normal(0, 0.004, len(days)))
    high = np.maximum(opened, close) * (1 + abs(chance.normal(0, 0.006, len(days))))
    low = np.minimum(opened, close) * (1 - abs(chance.normal(0, 0.006, len(days))))
    prices = [np.round(x, 2) for x in (opened, high, low, close)]
    return Stock(
        f"S{seed:02d}", np.array(days), *prices, chance.integers(10**5, 10**6, len(days)).astype(float)
    )


def test_what_comes_later_changes_nothing_that_was_done_before():
    days = list(range(738000, 738700))
    stocks = [walk(i, days) for i in range(COUNT)]
    sectors = {s.symbol: s.symbol for s in stocks}

    def run(known, model):
        table = Table(known, sectors, known[0].days)
        floor, end = Floor(table, INDIA, RULES), len(known[0].days) - 1
        account, last = Account("rule", Decimal(10000)), min(end, 599)
        worth = play(floor, account, range(400, last + 1), table.strongest)
        data = model.rows(known, 0.008)
        fitted = model.fit(data, days[450])
        said = picks(data, *model.forecast(fitted, data, days[450], days[599]))
        return worth, account.closed, account.state(), said

    model = Model("logistic", "up_20", {"C": 0.01}, True)
    everything, cut = run(stocks, model), run([s.until(600) for s in stocks], model)
    assert everything == cut
    assert everything[1] and everything[3]  # there was something to compare


def test_an_account_that_was_stored_goes_on_as_if_it_never_stopped():
    days = list(range(738000, 738400))
    stocks = [walk(i, days) for i in range(COUNT)]
    floor = Floor(Table(stocks, {s.symbol: s.symbol for s in stocks}, days), INDIA, RULES)
    whole, half = Account("a", Decimal(10000)), Account("a", Decimal(10000))
    line = play(floor, whole, range(210, 390), floor.table.strongest)
    first = play(floor, half, range(210, 300), floor.table.strongest)
    again = Account.load("a", half.state())
    assert first + play(floor, again, range(300, 390), floor.table.strongest) == line
    assert half.closed + again.closed == whole.closed


def test_the_fund_is_bought_once():
    floor = floor_of(flat("A"))
    line = hold_fund(floor, Decimal(1000), {i: (100.0, 100.0 + i) for i in range(5)}, range(5))
    cost = INDIA.cost(Side.BUY, Product.DELIVERY, Decimal("100.10"), 9).total
    assert line[4] - line[0] == 9 * 4
    assert line[0] == 1000 - Decimal("100.10") * 9 - cost + 900


def test_after_a_split_an_account_is_worth_the_same():
    floor = floor_of(flat("A", price=50.0))
    account = Account("a", Decimal(1000))
    held = simulation.Account.load("a", account.state())
    held.holdings["A"] = simulation.Account.load(
        "a",
        {
            "cash": "0", "orders": [], "leaving": [], "missed": [],
            "holdings": [dict(symbol="A", quantity=7, bought_on="2026-01-01", paid="98", stop="90",
                              price="100", charges="1", held=2, why=None)],
        },
    ).holdings["A"]  # fmt: skip
    before = held.worth
    simulation._restate(held, floor.table, 20, RULES.most_gap)
    h = held.holdings["A"]
    assert (h.quantity, h.paid, h.stop, h.price) == (14, 49, 45, 50)
    assert held.worth == before
    simulation._restate(held, floor.table, 20, RULES.most_gap)
    assert held.holdings["A"].quantity == 14  # only once


# --- the whole of it, on made-up prices --------------------------------------------------


def calendar():
    found, day = [], date(2023, 6, 1)
    while day <= date(2027, 1, 8):
        if day.weekday() < 5 and (day.year < 2026 or INDIA.is_trading_day(day)):
            found.append(day)
        day += timedelta(days=1)
    return found


DAYS = calendar()


class Feed:
    """Stands in for Upstox. `split` halves the whole past of a stock from a day on."""

    def __init__(self):
        numbers = [d.toordinal() for d in DAYS]
        self.stocks = {f"k{i:02d}": walk(i, numbers) for i in range(COUNT)} | {"fund": walk(99, numbers)}
        self.split, self.broken = {}, {}

    def listed(self, symbol):
        return {"instrument_key": "fund"}

    def companies(self):
        return [
            {"trading_symbol": s["symbol"], "name": s["name"], "instrument_key": s["feed_key"]}
            for s in LISTED
        ]

    def daily_bars(self, key, start, end):
        s, found = self.stocks[key], []
        by = Decimal(2) if key in self.split and end >= self.split[key] else Decimal(1)
        for i, day in enumerate(DAYS):
            if start <= day <= end:
                prices = [
                    (Decimal(str(x[i])) / by).quantize(Decimal("0.01"))
                    for x in (s.open, s.high, s.low, s.close)
                ]
                found.append((day, *self.broken.get((key, day), (prices, int(s.volume[i])))))
                if day == DAYS[150]:  # the real feed gives a few days twice
                    found.append(found[-1])
        return found


LISTED = [
    dict(symbol=f"S{i:02d}", name=f"Firm {i}", sector=SECTORS[i % 4], feed_key=f"k{i:02d}")
    for i in range(COUNT)
]


def evening(day):
    return INDIA.close_of(day) + timedelta(hours=3)


def quiet(_):
    pass


@pytest.fixture(scope="module")
def config(tmp_path_factory):
    folder = tmp_path_factory.mktemp("sim") / "config"
    shutil.copytree(CONFIG, folder)
    path = folder / "simulation.yaml"
    terms = yaml.safe_load(path.read_text("utf-8")) | {"replay_sessions": REPLAY, "luck_runs": 20}
    terms["models"]["tabicl"]["variant"]["folder"] = "not-on-this-computer"
    terms["wider"] |= {
        "companies": 22, "kept_fresh": 22, "others_each_time": 1, "candidates": 12, "ask_every": 2,
        "seconds_between_requests": "0",
    }  # fmt: skip
    path.write_text(yaml.safe_dump(terms), "utf-8")
    return folder


@pytest.fixture(scope="module")
def prepared(server, template, config):
    """A simulation that has played the past and is ready to go on after 24 December 2026."""
    patch = pytest.MonkeyPatch()
    name = _name("simulated")
    with copy_of(server, template, name) as address:
        patch.setenv("QTRADER_DATABASE_URL", address)
        patch.setattr(scan, "read_list", lambda _: LISTED)
        patch.setattr(simulation, "BETWEEN_REQUESTS", 0)
        feed = Feed()
        feed.broken["k03", DAYS[100]] = ([Decimal(0)] * 4, 0)
        feed.broken["k04", DAYS[200]] = ([Decimal(9)] * 4, -5)
        simulation.begin(config, Decimal(10000), evening(date(2026, 12, 24)))
        simulation.work(config, evening(date(2026, 12, 24)), feed, quiet)
        db.close_idle()
        patch.undo()
        yield name


@pytest.fixture
def world(server, prepared, config, request, monkeypatch, tmp_path):
    name = _name(f"{abs(hash(request.node.nodeid)):x}")
    with copy_of(server, prepared, name) as address:
        monkeypatch.setenv("QTRADER_DATABASE_URL", address)
        yield World(config, tmp_path)


class World:
    def __init__(self, config, root):
        self.config, self.root, self.feed, self.now = config, root, Feed(), evening(date(2026, 12, 24))

    def go_on(self, day):
        self.now = evening(day)
        return simulation.work(self.config, self.now, self.feed, quiet)

    def all(self, query, *values):
        with db.connect() as connection:
            return connection.execute(query, values).fetchall()

    def account(self, name, leg="live"):
        [row] = self.all("SELECT state FROM sim.accounts WHERE account = %s AND leg = %s", name, leg)
        return Account.load(name, row["state"])

    def desk(self):
        return Desk(root=self.root, config=self.config, clock=lambda: self.now)

    def choose(self, **changes):
        """The agents' whole turn. Returns its report."""
        team = SimulationRound(self.desk())
        step = team.start("plan")
        while "agents" in step:
            [order] = step["agents"]
            assert work(team.desk, order, **(changes if order["agent"] == "sim-trader" else {})).startswith(
                "Accepted"
            )
            step = team.next()
        return step["report"]


MONDAY, TUESDAY, WEDNESDAY = date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30)


def test_the_past_is_played_and_then_everybody_starts_again(world):
    [run] = world.all("SELECT * FROM sim.runs")
    assert (run["status"], run["through"], run["live_after"]) == ("running", *[date(2026, 12, 24)] * 2)
    replayed = {r["account"]: r["n"] for r in world.all(
        "SELECT account, count(*) AS n FROM sim.equity WHERE leg = 'replay' GROUP BY account")}  # fmt: skip
    names = {"blend", "logistic", "lightgbm", "rule", "fund", "luck", "luck_low", "luck_high"}
    assert replayed == dict.fromkeys(names, REPLAY)  # the agents took no part in the past
    for name in ("agents", "blend", "logistic", "lightgbm", "rule"):
        account = world.account(name)
        assert (account.cash, account.holdings) == (10000, {})
    [last] = world.all(
        "SELECT worth FROM sim.equity WHERE account = 'rule' AND leg = 'replay' ORDER BY day DESC LIMIT 1"
    )
    held = world.account("rule", "replay")
    won = world.all("SELECT sum(net) AS net FROM sim.trades WHERE account = 'rule'")[0]["net"] or 0
    open_ = sum((h.price - h.paid) * h.quantity - h.charges for h in held.holdings.values())
    assert last["worth"] == held.worth == 10000 + won + open_


def test_mistakes_of_the_feed_are_not_used(world):
    [row] = world.all("SELECT min(day) AS first FROM sim.bars WHERE symbol = 'S03'")
    assert row["first"] == DAYS[101]
    assert not world.all("SELECT 1 FROM sim.bars WHERE symbol = 'S04' AND day = %s", DAYS[200])
    assert len(world.all("SELECT 1 FROM sim.bars WHERE symbol = 'S05' AND day = %s", DAYS[150])) == 1


def test_what_the_agents_choose_is_bought_at_the_next_opening(world):
    report = world.choose()
    assert len(report["buys"]) == 1 and len(report["struck_off_by_the_checker"]) == 1
    assert world.account("agents").holdings == {}  # nothing is bought yet
    symbol = report["buys"][0]["symbol"]
    # Make sure that it does not open too high
    i, stock = DAYS.index(MONDAY), world.feed.stocks[f"k{symbol[1:]}"]
    stock.open[i], stock.high[i] = stock.close[i - 1], max(stock.high[i], stock.close[i - 1])
    stock.low[i] = min(stock.low[i], stock.close[i - 1])
    world.go_on(MONDAY)
    [held] = world.account("agents").holdings.values()
    opened = Decimal(str(stock.open[i]))
    assert held.symbol == symbol and held.bought_on == "2026-12-28" and held.why == "It rises steadily."
    assert opened < held.paid < opened * Decimal("1.01")
    scores = world.all("SELECT DISTINCT leg, model FROM sim.scores WHERE leg = 'live'")
    assert scores == []  # no outcome is known after one day

    report = world.choose(buys=[], sells=[{"symbol": symbol, "why": "Its reason is gone."}], summary="Sells.")
    assert [s["symbol"] for s in report["sells"]] == [symbol]
    world.go_on(TUESDAY)
    assert world.account("agents").holdings == {}
    [sale] = world.all("SELECT * FROM sim.trades WHERE leg = 'live' AND account = 'agents'")
    assert sale["because"] == "chosen" and sale["sold_on"] == TUESDAY


def test_a_choice_made_after_the_opening_does_not_count(world):
    opens = INDIA.next_open(world.now)
    world.now = opens - timedelta(minutes=2)
    team = SimulationRound(world.desk())
    step = team.start("plan")
    world.now = opens + timedelta(minutes=1)
    while "agents" in step:
        assert work(team.desk, step["agents"][0]).startswith("Accepted")
        step = team.next()
    with pytest.raises(Refused, match="has opened since"):
        SimulationRound(world.desk()).start("plan")
    world.go_on(MONDAY)
    assert world.account("agents").holdings == {} and world.account("agents").cash == 10000


def test_several_days_at_once_are_the_same_as_one_at_a_time(world, server, prepared, monkeypatch):
    world.go_on(WEDNESDAY)
    query = "SELECT account, day, worth FROM sim.equity WHERE leg = 'live' ORDER BY account, day"
    at_once = world.all(query)
    assert len({r["day"] for r in at_once}) == 3
    db.close_idle()
    with copy_of(server, prepared, _name("daily")) as address:
        monkeypatch.setenv("QTRADER_DATABASE_URL", address)
        for day in (MONDAY, TUESDAY, WEDNESDAY):
            world.go_on(day)
        assert world.all(query) == at_once


def test_a_split_after_the_purchase_loses_nothing(world):
    world.go_on(MONDAY)
    held = next(
        (h for n in ("rule", "logistic", "lightgbm") for h in world.account(n).holdings.values()), None
    )
    assert held, "somebody bought something"
    world.feed.split[f"k{held.symbol[1:]}"] = TUESDAY
    world.go_on(TUESDAY)
    now = [world.account(n).holdings.get(held.symbol) for n in ("rule", "logistic", "lightgbm")]
    sold = world.all("SELECT quantity FROM sim.trades WHERE leg = 'live' AND symbol = %s", held.symbol)
    assert {h.quantity for h in now if h} | {t["quantity"] for t in sold} >= {held.quantity * 2}


def test_agents_may_only_choose_from_the_page_and_quote_it(world):
    team = SimulationRound(world.desk())
    [order] = team.start("plan")["agents"]
    page = read(team.desk, order["task_id"])
    first = page["candidates"][0]["symbol"]
    real = page["candidates"][0]["price"]

    def hand_in(**changes):
        return team.desk.submit(order["task_id"], "sim-trader", answer("sim-trader", page, **changes))

    def buy(symbol, why):
        return [{"symbol": symbol, "why": why}]

    for changes, said in (
        ({"buys": buy("TCS", "It rises steadily.")}, "not among the candidates"),
        ({"buys": buy(first, "It will reach 98765.43 soon."), "sells": buy(first, "Enough.")}, "98765.43"),
    ):
        answered = hand_in(**changes)
        assert answered.startswith("Rejected") and said in answered, changes
    assert hand_in(buys=buy(first, f"It stands at {real} and rises."), sells=[]).startswith("Accepted")


def test_only_the_books_of_the_simulation_change_and_no_agent_can_write_them(world):
    before = world.all(
        "SELECT (SELECT count(*) FROM trade.orders) AS o, (SELECT count(*) FROM trade.equity) AS e"
    )
    world.go_on(MONDAY)
    after = world.all(
        "SELECT (SELECT count(*) FROM trade.orders) AS o, (SELECT count(*) FROM trade.equity) AS e"
    )
    assert before == after and not world.all("SELECT 1 FROM market.bars")
    for change in (
        "UPDATE sim.accounts SET state = '{}'", "DELETE FROM sim.trades", "UPDATE sim.runs SET amount = 1",
        "INSERT INTO sim.equity SELECT run, leg, account, day + 9, worth FROM sim.equity",
        "UPDATE sim.scores SET error = 0", "UPDATE sim.bars SET close = 1", "DELETE FROM sim.forecasts",
    ):  # fmt: skip
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as connection:
            connection.execute(change)


def test_one_at_a_time_and_with_enough_money(world):
    with pytest.raises(simulation.CannotSimulate, match="is under way"):
        simulation.begin(world.config, Decimal(10000), world.now)
    assert simulation.stop(world.now) and not simulation.stop(world.now)
    with pytest.raises(simulation.CannotSimulate, match="at least"):
        simulation.begin(world.config, Decimal(500), world.now)
    with pytest.raises(Refused, match="no simulation is under way"):
        SimulationRound(world.desk()).start("plan")
    simulation.begin(world.config, Decimal(25000), world.now)
    with pytest.raises(Refused, match="still being prepared"):
        SimulationRound(world.desk()).start("plan")


def test_the_page_shows_it_and_each_rank_sees_what_it_may(world):
    world.choose()
    world.go_on(TUESDAY)
    with db.connect() as connection:
        page = show.page(connection, world.now)
    assert page["run"]["amount"] == "10000.00" and page["live"]["days"] == ["2026-12-28", "2026-12-29"]
    for leg in ("live", "replay"):
        lines = page[leg]["lines"]
        assert {len(line) for line in lines.values()} == {len(page[leg]["days"])}
        for a in page[leg]["accounts"]:
            assert a["gain_pct"] == lines[a["account"]][-1]
    assert {m["model"] for m in page["models"]} == {"blend", "logistic", "lightgbm", "log_har", "garch"}
    assert page["run"]["looks_ahead"]["blend"] == 60 and "tabicl" not in page["run"]["looks_ahead"]
    assert any(n.startswith("tabicl takes no part") for n in page["run"]["notes"])
    company = load_company(world.config)
    may = {role for role in company.staff if company.may_open(role, "simulation")}
    assert {"ceo", "sim-trader", "sim-checker", "ml-engineer", "portfolio-manager", "cro"} <= may
    assert not {"web-engineer", "signal-scout", "trade-ops"} & may
    assert build(8700, world.root, world.config, ROOT, lambda: world.now)


def test_the_watch_has_it_go_on_after_a_close_and_only_then(world, monkeypatch):
    started = []

    class Program:
        returncode = None

        def __init__(self, command, **options):
            started.append((command, options["env"]))

        def poll(self):
            return self.returncode

    monkeypatch.setattr(watch.subprocess, "Popen", Program)
    monkeypatch.setenv("UPSTOX_ANALYTICS_TOKEN", "secret")
    simulator = watch.Simulator(world.root)
    assert simulator.check(world.now) == [] and not started
    assert simulator.check(evening(MONDAY)) == [] and len(started) == 1
    assert started[0][0][-1] == "simulate" and "UPSTOX_ANALYTICS_TOKEN" not in started[0][1]
    assert simulator.check(evening(MONDAY)) == [] and len(started) == 1  # it is still at work
    simulator.program.returncode = 1
    assert "could not go on" in simulator.check(evening(MONDAY))[0]
    assert len(started) == 2


def test_a_stock_that_jumps_about_gets_less_money():
    wild = {f"d{i}": (100, 105, 95, 100) for i in range(40)}
    calm = replace(RULES, calm=Decimal("0.05"))
    for bars, share in ((wild, 0.5), ({}, 1)):  # a usual range of 10 and of 2, at a price of 100
        whole = bought(floor_of(flat("A", **bars))).holdings["A"].quantity
        less = bought(floor_of(flat("A", **bars), rules=calm)).holdings["A"].quantity
        assert whole * share - 1 <= less <= whole * share


def test_older_prices_come_in_parts_and_without_the_feeds_mistakes():
    asked, until = [], date(2026, 12, 24)
    prices = {
        date(2009, 1, 1): 900, date(2009, 1, 2): 100, date(2009, 1, 5): 0, date(2009, 1, 6): 101,
        date(2024, 1, 1): 100, date(2024, 1, 2): 40,
    }  # fmt: skip

    class Old:
        def daily_bars(self, key, start, end):
            asked.append((start, end))
            if end.year < 2009:
                raise simulation.FeedError("Upstox refused it (400)")
            return [(d, [Decimal(p)] * 4, 5) for d, p in prices.items() if start <= d <= end]

    class NoWait:
        def wait(self):
            pass

    found = simulation._history(Old(), "k", date(1995, 1, 1), until, NoWait())
    assert [r[0] for r in found] == [d for d in prices if d not in (date(2009, 1, 1), date(2009, 1, 5))]
    assert all(end - start < timedelta(days=3650) for start, end in asked)
    assert all(a[0] - b[1] == timedelta(days=1) for a, b in zip(asked, asked[1:], strict=False))

    class Down:
        def daily_bars(self, key, start, end):
            raise simulation.FeedError("no answer (400)")

    with pytest.raises(simulation.FeedError):  # the newest part has to be there
        simulation._history(Down(), "k", date(1995, 1, 1), until, NoWait())


# --- the two that compare the stocks with each other -----------------------------------------


@pytest.fixture(scope="module")
def ranked():
    days = list(range(738000, 738760))
    stocks = [walk(i, days) for i in range(COUNT)]
    sectors = {s.symbol: SECTORS[i % 4] for i, s in enumerate(stocks)}
    return stocks, sectors, days, ranking.build(stocks, sectors, days, 0.008)


def test_the_places_of_a_day_do_not_depend_on_later_days(ranked):
    stocks, sectors, days, data = ranked
    cut = ranking.build([s.until(700) for s in stocks], sectors, days[:700], 0.008)
    old = data.day <= days[699]
    assert old.sum() == len(cut.day) and np.array_equal(data.X[old], cut.X)
    ripe = np.isfinite(cut.y)
    assert np.array_equal(data.y[old][ripe], cut.y[ripe]) and (cut.ends[ripe] <= days[699]).all()
    assert not np.isfinite(cut.y[cut.day > days[699 - 60]]).any()


def test_a_ranker_learns_only_from_outcomes_that_were_known(ranked):
    *_, days, data = ranked
    model, day = ranking.Ranker("blend", "best_60", {}, True), days[640]
    changed = replace(data, y=np.where(data.ends >= day, -data.y, data.y))
    one, other = model.fit(data, day), model.fit(changed, day)
    assert one == other
    rows, value, line = model.forecast(one, data, day, day)
    assert len(rows) == COUNT and model.wants(value, line).sum() == 5  # the best fifth of 24


def test_the_stored_forest_and_nets_say_what_they_said_when_they_learned(ranked, monkeypatch):
    from sklearn.ensemble import ExtraTreesRegressor

    *_, data = ranked
    rows = np.flatnonzero(np.isfinite(data.y))
    X, y, day = data.X[rows, : ranking.INPUTS], data.y[rows].astype(np.float32), data.day[rows]
    forest = ExtraTreesRegressor(200, min_samples_leaf=300, max_features=0.4, random_state=ranking.SEED)
    kept = ranking._random_trees(X, y, day)
    assert np.allclose(ranking._answers(kept, X), forest.fit(X, y).predict(X))
    assert np.isfinite(ranking._answers(ranking._net(X, y, day, 64), X)).all()


def test_the_transformer_gets_examples_from_the_past_and_nothing_secret(ranked, monkeypatch, tmp_path):
    *_, days, data = ranked
    (tmp_path / ".venv/bin").mkdir(parents=True)
    (tmp_path / ".venv/bin/python").write_text("")
    (tmp_path / "model.ckpt").write_bytes(b"weights")
    variant = {"folder": str(tmp_path), "file": "model.ckpt", "examples": 500, "rounds": 2,
               "sha256": hashlib.sha256(b"weights").hexdigest()}  # fmt: skip
    model, day, seen = ranking.Ranker("tabicl", "best_60", variant, True), days[640], []
    monkeypatch.setenv("UPSTOX_ANALYTICS_TOKEN", "secret")

    def answer_for(command, env, **_):
        with np.load(command[-2]) as asked:
            seen.append((dict(asked), env))
            np.savez(command[-1], said=np.arange(len(asked["Q"]), dtype=float))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(ranking.subprocess, "run", answer_for)
    fitted = model.fit(data, day)
    assert fitted == model.fit(replace(data, y=np.where(data.ends >= day, 9, data.y)), day)
    rows, value, line = model.forecast(fitted, data, day, day)
    asked, env = seen[0]
    assert asked["X"].shape == (1000, ranking.INPUTS) and len(value) == len(rows) == COUNT
    assert "UPSTOX_ANALYTICS_TOKEN" not in env and not any("QTRADER" in k for k in env)
    (tmp_path / "model.ckpt").write_bytes(b"another")
    with pytest.raises(ranking.CannotAnswer, match="not the file that was checked"):
        model.forecast(fitted, data, day, day)
    (tmp_path / "model.ckpt").unlink()
    with pytest.raises(ranking.CannotAnswer, match="not on this computer"):
        model.forecast(fitted, data, day, day)


def test_the_large_models_are_not_offered_to_the_desk():
    from qtrader.forecast import kinds
    from qtrader.forecast.questions import QUESTIONS

    assert not {*ranking.KINDS} & {*kinds.ABOUT} and ranking.BEST.name not in QUESTIONS


def test_a_day_that_is_only_half_published_waits(world):
    for i in range(6):
        world.feed.broken[f"k{i:02d}", MONDAY] = ([Decimal(9)] * 4, -1)
    assert world.go_on(MONDAY)["through"] == date(2026, 12, 24)
    world.feed.broken.clear()
    assert world.go_on(MONDAY)["through"] == MONDAY


# --- the account with the wider list ----------------------------------------------------------


def join(world, monkeypatch, at=None):
    monkeypatch.setattr(scan, "read_list", lambda _: LISTED[:12])
    wider.add(world.config, lambda: at or world.now, world.feed, quiet)


def test_the_wider_account_starts_with_the_others_and_changes_none_of_them(
    world, server, prepared, monkeypatch
):
    others = (
        "SELECT account, day, worth FROM sim.equity WHERE leg = 'live' AND account <> 'wide' ORDER BY 1, 2"
    )
    monkeypatch.setattr(simulation, "BETWEEN_REQUESTS", 0)
    for day in (MONDAY, TUESDAY, WEDNESDAY):
        world.go_on(day)
    without = world.all(others)
    db.close_idle()
    lines = []
    for closes in ((MONDAY, TUESDAY, WEDNESDAY), (WEDNESDAY,)):  # day by day, and all at once
        with copy_of(server, prepared, _name(f"wide{len(closes)}")) as address:
            monkeypatch.setenv("QTRADER_DATABASE_URL", address)
            world.now = evening(date(2026, 12, 24))
            join(world, monkeypatch)
            planned = world.account("wide")
            assert planned.cash == 10000 and not planned.holdings and planned.orders
            for day in closes:
                world.go_on(day)
            assert world.all(others) == without
            lines.append(world.all("SELECT day, worth FROM sim.equity WHERE account = 'wide' ORDER BY day"))
            [row] = world.all("SELECT through, asked_on FROM sim.wider")
            assert (row["through"], row["asked_on"]) == (WEDNESDAY, TUESDAY)  # asked every second day here
            assert {r["day"] for r in world.all("SELECT day FROM sim.forecasts WHERE model = 'wide'")} == {
                date(2026, 12, 24), TUESDAY,
            }  # fmt: skip
            with db.connect() as connection:
                page = show.page(connection, world.now)
            assert len(page["live"]["lines"]["wide"]) == 3 and page["wider"]["companies"] == 22
            assert "wide" not in {m["model"] for m in world.choose() and page["models"]}
            db.close_idle()
    assert len(lines[0]) == 3 and lines[0] == lines[1]


def test_the_wider_account_cannot_join_late_or_twice(world, monkeypatch):
    with pytest.raises(simulation.CannotSimulate, match="before the first opening"):
        join(world, monkeypatch, INDIA.next_open(world.now))
    join(world, monkeypatch)
    with pytest.raises(simulation.CannotSimulate, match="already part"):
        join(world, monkeypatch)
    assert not world.all("SELECT 1 FROM sim.accounts WHERE account = 'wide' AND leg = 'replay'")


def test_trouble_with_the_wider_list_holds_up_nobody_else(world, monkeypatch):
    monkeypatch.setattr(simulation, "BETWEEN_REQUESTS", 0)
    join(world, monkeypatch)

    def broken(*_):
        raise simulation.CannotSimulate("the feed is silent")

    with monkeypatch.context() as patch:
        patch.setattr(wider, "_fetch", broken)
        with pytest.raises(simulation.CannotSimulate, match="silent"):
            world.go_on(MONDAY)
    [run] = world.all("SELECT through FROM sim.runs")
    assert run["through"] == MONDAY
    with db.connect() as connection:
        assert simulation.due(connection, world.now)  # so the watch tries again
        page = show.page(connection, world.now)
    assert page["live"]["lines"].get("wide") is None
    world.go_on(MONDAY)
    with db.connect() as connection:
        assert not simulation.due(connection, world.now)


def bars_of(*closes):
    return np.array([[738000 + i, c, c * 1.01, c * 0.99, c, 1000] for i, c in enumerate(closes)], float)


@pytest.mark.parametrize(
    "closes, parts",
    [
        ([100] * 5 + [400, 410] + [101] * 5, [10]),  # two wrong days are taken out
        ([100] * 5 + [400] * 12, [5, 12]),  # a jump up is no gain
        ([100] * 5 + [50] * 12, [5, 12]),  # a split nobody worked in is no loss
        ([100] * 5 + [42] * 12, [17]),  # any other fall is a real one
        ([10] * 12 + [40] * 12 + [10] * 12 + [40] * 12, []),  # two companies mixed up
    ],
)
def test_jumps_the_feed_made_up_are_neither_gains_nor_losses(closes, parts):
    assert [len(p) for p in wider.clean(bars_of(*closes))] == parts


def test_the_most_traded_of_each_day_take_part_and_later_days_change_nothing():
    days = np.arange(738000, 738500)
    stocks = [walk(i, list(days)) for i in range(COUNT)]
    late = stocks[0].volume.copy()
    late[:350], late[350:] = 1.0, 1e9  # hardly traded at first, and then more than all others
    stocks[0] = replace(stocks[0], volume=late)
    sectors = {s.symbol: s.symbol for s in stocks}
    data = wider.rows(stocks, sectors, days, 22, 0.008, np.ones(len(days), bool))
    asked = {int(d): {data.stocks[s].symbol for s in data.stock[data.place == d]} for d in (340, 480)}
    assert len(asked[340]) == len(asked[480]) == 22
    assert "S00" not in asked[340] and "S00" in asked[480]
    cut = wider.rows([s.until(400) for s in stocks], sectors, days[:400], 22, 0.008, np.ones(400, bool))
    before = data.place < 400
    assert np.array_equal(cut.X, data.X[before]) and np.array_equal(cut.stock, data.stock[before])
    known = np.isfinite(cut.y)
    assert np.array_equal(cut.y[known], data.y[before][known]) and not known[cut.place >= 340].any()
