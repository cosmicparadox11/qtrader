"""The forward test: fair terms, a fair split, and numbers that follow from the books."""

from datetime import date, timedelta

import psycopg
import pytest
import yaml
from floor import D, Floor
from test_cycle import Office

from qtrader import db
from qtrader.feeds.upstox import FeedError
from qtrader.forecast import registry
from qtrader.harness.settings import ForwardTest, load_forward_test
from qtrader.markets import load_market
from qtrader.trading import forward

KEY = "NSE_EQ|INF000A01011"
TERMS = {"weeks": 8, "closed_trades": 50, "fund": "NIFTYBEES", "least_in_each_group": 10}


class Fund:
    """A price feed that only knows the fund. It gains one rupee a trading day."""

    def __init__(self):
        self.down = False

    def listed(self, symbol):
        return {"instrument_key": KEY, "trading_symbol": symbol}

    def daily_bars(self, key, start, end):
        if self.down:
            raise FeedError("Upstox did not answer")
        market, rows, day = load_market("IN_NSE"), [], date(2026, 12, 1)
        while day <= end:
            if market.is_trading_day(day):
                close = D(300 + len(rows))
                if day >= start:
                    rows.append((day, [close] * 4, 1000))
                else:
                    rows.append(None)
            day += timedelta(days=1)
        return [r for r in rows if r]


def owner(query, *values):
    with psycopg.connect(db.database_url()) as connection:
        connection.execute(query, values)


@pytest.fixture
def floor(demo):
    """The floor, with DEMO on the watchlist as if it were a real stock."""
    floor = Floor(demo)
    path = floor.config / "watchlist.yaml"
    path.write_text(yaml.safe_dump({"IN_NSE": ["DEMO"], "US_EQ": []}), "utf-8")
    owner("UPDATE market.instruments SET is_synthetic = false WHERE symbol = 'DEMO'")
    floor.rules_checked()
    floor.step()
    return floor


def card(floor):
    with db.connect() as connection:
        return forward.scorecard(connection, floor.config, floor.now)


def test_a_test_needs_real_stocks_and_a_fund(floor):
    with pytest.raises(forward.CannotStart, match="UPSTOX_ANALYTICS_TOKEN"):
        forward.start(None, floor.config, floor.now)
    owner("UPDATE market.instruments SET is_synthetic = true WHERE symbol = 'DEMO'")
    with pytest.raises(forward.CannotStart, match="made-up stocks prove nothing. Take DEMO off"):
        forward.start(Fund(), floor.config, floor.now)
    assert card(floor) is None


def test_the_terms_are_fixed_at_the_start_and_cannot_be_soft(floor):
    forward.start(Fund(), floor.config, floor.now)
    with pytest.raises(forward.CannotStart, match="running already"):
        forward.start(Fund(), floor.config, floor.now)
    (floor.config / "forward_test.yaml").write_text(yaml.safe_dump(TERMS | {"weeks": 30}), "utf-8")
    assert card(floor)["weeks_needed"] == 8
    for softer in ({"weeks": 2}, {"closed_trades": 5}, {"least_in_each_group": 1}):
        with pytest.raises(ValueError):
            ForwardTest.model_validate(TERMS | softer)
    assert load_forward_test().model_dump() == TERMS


def test_the_desk_and_the_fund_are_measured_from_the_same_moment(floor):
    floor.buy()  # before the test, so its result does not count as one of the test's trades
    floor.step()
    forward.start(Fund(), floor.config, floor.now)
    begun = floor.rows("SELECT equity FROM forward.tests")[0]["equity"]
    floor.step(price="1359")
    floor.step()
    assert floor.held() == 0
    floor.buy(entry="1362", stop="1330", target="1420")
    floor.step(price="1360")
    floor.step(price="1329")
    floor.step()
    floor.step(now=floor.now + timedelta(minutes=2))
    found = card(floor)
    equity = floor.rows("SELECT equity FROM trade.equity ORDER BY at DESC LIMIT 1")[0]["equity"]
    assert found["desk_pct"] == f"{(equity / begun - 1) * 100:.2f}" and D(found["desk_pct"]) < 0
    everything = found["groups"][0]
    assert (everything["trades"], everything["won"]) == (1, 0)
    trade = floor.rows("SELECT result, average_cost FROM trade.positions ORDER BY ticket_id DESC LIMIT 1")[0]
    assert everything["average_pct"] == f"{trade['result'] / trade['average_cost']:.2f}"  # 100 shares
    assert found["verdict"] == "too early to say" and not found["finished"]

    fund = Fund()
    fund.down = True
    floor.now += timedelta(days=2)
    assert "did not answer" in forward.refresh(fund, floor.now)[0]
    assert forward.refresh(Fund(), floor.now) == []
    closes = floor.rows("SELECT close FROM forward.fund WHERE day >= '2026-12-24' ORDER BY day")
    assert len(closes) == 3  # 24, 28 and 29 December. The start is the close before the test began
    assert card(floor)["fund_pct"] == f"{(closes[-1]['close'] / closes[0]['close'] - 1) * 100:.2f}"
    assert forward.stop(floor.now) and not forward.stop(floor.now)
    assert card(floor)["stopped_at"]


def test_a_verdict_needs_the_weeks_and_the_trades(floor, monkeypatch):
    forward.start(Fund(), floor.config, floor.now)
    floor.now += timedelta(weeks=9)
    assert card(floor)["verdict"] == "too early to say"  # nine weeks, and no trade


def test_the_comparison_of_the_models_is_careful():
    terms = ForwardTest.model_validate(TERMS)
    good, bad = [2.0, 1.5, 2.5, 1.8, 2.2] * 3, [-1.0, -0.5, -1.5, -0.8, -1.2] * 3
    assert forward._models_say(good[:9], bad, terms).startswith("too few trades")
    assert forward._models_say(good, bad, terms) == "the trades made with the models did better"
    assert forward._models_say(bad, good, terms) == "the trades made with the models did worse"
    mixed = [3.0, -3.0, 2.0, -2.5, 0.5] * 3
    assert forward._models_say(mixed, mixed[::-1], terms) == "no clear difference"
    low, high = forward.interval(mixed)
    assert low < 0 < high


def test_forecasts_are_hidden_in_about_half_of_the_cycles(floor, monkeypatch):
    with db.connect() as connection:
        assert forward.shows_models(connection, "C-2026-0001") is None  # no test, no model
    forward.start(Fund(), floor.config, floor.now)
    with db.connect() as connection:
        assert forward.shows_models(connection, "C-2026-0001") is None  # nothing to hide
    monkeypatch.setattr(forward, "running", lambda c: True)

    class InUse:
        def execute(self, *_):
            return self

        def fetchone(self):
            return {"yes": 1}

    shown = [forward.shows_models(InUse(), f"C-2027-{n:04d}") for n in range(400)]
    assert 160 < sum(shown) < 240
    assert shown == [forward.shows_models(InUse(), f"C-2027-{n:04d}") for n in range(400)]


@pytest.mark.parametrize("shown", [None, True, False])
def test_hidden_means_hidden_and_the_cycle_replays(demo, monkeypatch, shown):
    office = Office(demo)
    monkeypatch.setattr(registry, "forecasts_for", lambda c, i: [{"question": "FORECAST-MARK", "says": "up"}])
    monkeypatch.setattr(forward, "shows_models", lambda c, cycle: shown)
    pages, do = {}, office.do

    def watched(order):
        material = office.desk.tasks[order["task_id"]].material
        pages[order["agent"]] = str(material.pages)
        return do(order)

    office.do = watched
    if shown is not False:
        office.answers["research-head"] = {"forecasts": "The model agrees with the chart."}
    office.cycle()
    for role in ("research-head", "portfolio-manager"):
        assert ("FORECAST-MARK" in pages[role]) == (shown is not False)
    assert office.rows("SELECT with_models FROM desk.cycles") == [{"with_models": shown}]
    assert office.same() == []


def test_agents_cannot_touch_the_test(demo):
    for command in (
        "DELETE FROM forward.tests",
        "INSERT INTO forward.fund VALUES ('x', now(), 1)",
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as connection:
            connection.execute(command)
