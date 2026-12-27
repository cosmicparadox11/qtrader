"""The daily check of our market rules against the broker's, and what it holds back."""

from datetime import date, time, timedelta
from decimal import Decimal

import psycopg
import pytest
from floor import MONDAY, Floor

from qtrader import db
from qtrader.feeds.upstox import FeedError, ListedDay
from qtrader.markets import load_market
from qtrader.markets.rulebook import Hours
from qtrader.trading import ready, rulecheck
from qtrader.trading.rulecheck import RuleCheck, compare_days, compare_stocks

KEY = "NSE_EQ|INE000A01011"
NSE = load_market("IN_NSE")
USUAL = Hours(start=time(9, 15), end=time(15, 30))
TODAY = MONDAY.astimezone(NSE.tz).date()
CHRISTMAS = ListedDay(date(2026, 12, 25), "Christmas", True, None)


class Feed:
    """What the broker publishes. A test changes it."""

    source = "stand-in"

    def __init__(self):
        self.days, self.hours, self.asked, self.down = [CHRISTMAS], USUAL, 0, False
        self.listed = {"instrument_key": KEY, "instrument_type": "EQ", "tick_size": Decimal(10)}

    def listed_days(self):
        self.asked += 1
        if self.down:
            raise FeedError("no answer")
        return self.days

    def hours_on(self, day):
        return self.hours

    def shares(self):
        return [self.listed]


@pytest.fixture
def floor(demo):
    """The floor, with DEMO as if it were a real stock."""
    floor = Floor(demo)
    with psycopg.connect(db.database_url()) as owner:
        owner.execute(
            "UPDATE market.instruments SET is_synthetic = false, feed_key = %s WHERE symbol = 'DEMO'", (KEY,)
        )
    with db.connect() as connection:
        step = connection.execute("SELECT tick_size FROM market.instruments WHERE symbol = 'DEMO'").fetchone()
    floor.feed = Feed()
    floor.feed.listed["tick_size"] = step["tick_size"] * 100
    floor.watch.rules = RuleCheck(floor.feed)
    return floor


def test_a_day_like_any_other_has_nothing_to_say():
    assert compare_days(NSE, [CHRISTMAS], USUAL, TODAY) == (None, [])


@pytest.mark.parametrize(
    ("listed", "hours", "words"),
    [
        ([CHRISTMAS], None, "closed today"),
        ([CHRISTMAS, ListedDay(TODAY, "Elections", True, None)], USUAL, "closed today (Elections)"),
        ([CHRISTMAS], Hours(start=time(9, 15), end=time(13)), "to 13:00 today"),
    ],
)
def test_a_day_that_is_not_as_we_think_stops_buying(listed, hours, words):
    assert words in compare_days(NSE, listed, hours, TODAY)[0]


def test_later_days_are_told_and_an_open_day_of_theirs_opens_nothing():
    evening = Hours(start=time(18), end=time(19))
    listed = [
        ListedDay(TODAY + timedelta(days=2), "Elections", True, None),
        ListedDay(date(2026, 12, 27), "Yesterday", True, None),
        ListedDay(date(2026, 12, 31), "Settlement holiday", False, USUAL),
    ]
    stop, notes = compare_days(NSE, listed, USUAL, TODAY)
    assert stop is None and len(notes) == 1 and "30 Dec 2026 is a holiday (Elections)" in notes[0]
    before_christmas = date(2026, 12, 24)
    listed = [ListedDay(date(2026, 12, 26), "Special", False, evening)]
    _, notes = compare_days(NSE, listed, USUAL, before_christmas)
    assert "25 Dec 2026 (Christmas)" in notes[0] and "stays closed" in notes[0]
    assert "special session on 26 Dec 2026" in notes[1]


def test_a_calendar_without_this_year_is_no_check():
    with pytest.raises(FeedError, match="2027"):
        compare_days(NSE, [CHRISTMAS], USUAL, date(2027, 1, 4))


def test_stocks_are_compared():
    ours = [{"symbol": "A", "feed_key": KEY, "series": "EQ", "tick_size": Decimal("0.10")}]
    listed = {"instrument_key": KEY, "instrument_type": "EQ", "tick_size": Decimal("10.0")}
    assert compare_stocks(ours, [listed]) == {"A": None}
    assert "not on Upstox's list" in compare_stocks(ours, [])["A"]
    assert "series BE" in compare_stocks(ours, [listed | {"instrument_type": "BE"}])["A"]
    assert "price step is 0.05" in compare_stocks(ours, [listed | {"tick_size": Decimal(5)}])["A"]


def test_no_real_stock_is_bought_before_the_check_and_then_it_is(floor):
    floor.buy()
    floor.step()
    floor.step()
    assert floor.held() == 0 and floor.orders()[0]["status"] == "ready"  # it waits
    assert floor.watch.rules.step(floor.now) == []
    floor.step()
    floor.step()
    assert floor.held() == 100


def test_yesterdays_check_and_one_before_eight_do_not_count(floor):
    floor.now -= timedelta(days=1)
    floor.rules_checked()
    floor.now += timedelta(days=1)
    floor.buy()
    floor.step()
    assert floor.orders()[0]["status"] == "ready"
    early = MONDAY.astimezone(NSE.tz).replace(hour=7, minute=59)
    assert floor.watch.rules.step(early) == [] and floor.feed.asked == 0


def test_an_unknown_holiday_refuses_the_order_and_still_lets_the_desk_sell(floor):
    floor.rules_checked()
    floor.buy()
    floor.step()
    floor.step()
    assert floor.held() == 100
    floor.rules_checked(today="NSE India is closed today (Elections)")
    floor.step(price="1359")  # through the stop
    floor.step()
    assert floor.held() == 0


def test_a_stock_that_changed_is_not_bought_or_studied(floor):
    floor.feed.listed["instrument_type"] = "BE"
    [note] = floor.watch.rules.step(floor.now)
    assert "DEMO is not bought" in note
    floor.buy()
    floor.step()
    [order] = floor.orders()
    assert order["status"] == "refused" and "series BE" in order["problem"]
    with db.connect() as connection:
        stock = {"market": "IN_NSE", "symbol": "DEMO", "is_synthetic": False}
        assert "series BE" in rulecheck.known_against(connection, stock)
        assert rulecheck.known_against(connection, stock | {"is_synthetic": True}) is None
    # Put right by the exchange: it is asked again after an hour, not at every round.
    floor.feed.listed["instrument_type"] = "EQ"
    assert floor.watch.rules.step(floor.now + timedelta(minutes=5)) == [note] and floor.feed.asked == 1
    assert floor.watch.rules.step(floor.now + timedelta(minutes=61)) == [] and floor.feed.asked == 2


def test_a_silent_broker_is_told_and_asked_again(floor):
    floor.feed.down = True
    assert "not checked" in floor.watch.rules.step(floor.now)[0]
    floor.watch.rules.step(floor.now + timedelta(minutes=5))
    assert floor.feed.asked == 1
    floor.feed.down = False
    assert floor.watch.rules.step(floor.now + timedelta(minutes=11)) == []


def test_agents_cannot_write_a_check(floor):
    with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as connection:
        connection.execute(
            "INSERT INTO market.rule_checks (market, checked_at, source) VALUES ('IN_NSE', now(), 'me')"
        )


def test_made_up_stocks_need_no_check(demo):
    floor = Floor(demo)
    floor.buy()
    floor.step()
    floor.step()
    assert floor.held() == 100


def test_the_list_before_real_money_counts_only_what_was_seen(floor):
    def standing():
        with db.connect() as connection:
            found = ready.standing(connection, floor.config, floor.now)
        return found, {p["what"]: p for p in found["parts"]}

    floor.step()
    found, parts = standing()
    rules = "Today's market rules agree with what the broker publishes"
    assert not parts[rules]["done"] and parts[rules]["seen"] == "not checked today"
    assert [p["what"] for p in found["parts"] if p["done"]] == ["The audit trail is unbroken"]
    assert len(found["yours"]) == 4
    floor.watch.rules.step(floor.now)
    assert standing()[1][rules]["done"]
    floor.rules_checked(today="closed")
    assert not standing()[1][rules]["done"]


def test_a_broken_list_is_no_check(floor):
    del floor.feed.listed["tick_size"]
    assert "not checked" in floor.watch.rules.step(floor.now)[0]
    assert floor.rows("SELECT * FROM market.rule_checks") == []
