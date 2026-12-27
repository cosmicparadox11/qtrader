"""Phase 5: the economy, the debate, tested rules, incidents, and what the desk learns from closed trades."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from fake_desk import work
from floor import IST
from test_cycle import BEFORE_OPEN, UP, Office, end

from qtrader import db
from qtrader.feeds import macro as feed
from qtrader.graph import memory
from qtrader.markets import load_market
from qtrader.tools import backtest, materials
from qtrader.tools.bars import DataProblem
from qtrader.tools.indicators import Bar
from qtrader.trading import person
from qtrader.trading.orders import money

FED = """{"refRates": [
 {"effectiveDate": "2026-12-23", "targetRateFrom": 4.00, "targetRateTo": 4.25},
 {"effectiveDate": "2026-12-01", "targetRateFrom": 3.75, "targetRateTo": 4.00}]}"""
TREASURY = 'Date,"1 Mo","2 Yr","10 Yr"\n12/23/2026,4.35,4.86,5.03\n12/22/2026,4.34,4.85,5.02\n'
ECB = """<Cube>
<Cube time="2026-12-23"><Cube currency="USD" rate="1.0678"/><Cube currency="INR" rate="99.145"/></Cube>
<Cube time='2026-12-22'><Cube currency='USD' rate='1.0700'/><Cube currency='INR' rate='99.1975'/></Cube>
</Cube>"""


def answers(url):
    return FED if "newyorkfed" in url else TREASURY if "treasury" in url else ECB


@pytest.fixture
def office(demo):
    return Office(demo)


def page_of(office, role):
    """The page the last agent of this role was shown."""
    tasks = [t for t in office.desk.tasks.values() if t.agent.role == role]
    return next(iter(tasks[-1].material.pages.values()))


# --- the economy -------------------------------------------------------------


def test_the_economy_is_judged_once_a_day_and_everyone_reads_it(office):
    assert feed.Economy(answers).refresh(office.now) == []
    report = office.cycle()
    assert office.asked[:2] == ["macro", "ceo"]
    assert report["economy"] == "Rates rose."
    assert page_of(office, "ceo")["economy"]["stance"] == "neutral"
    assert "macro" in page_of(office, "research-head")["reports"]
    items = {i["name"]: i["value"] for i in page_of(office, "macro")["items"]}
    assert items["Rupees per US dollar"] == "92.85"
    assert items["US policy rate, upper end, percent"] == "4.25"
    assert office.same() == []

    office.asked.clear()
    office.now += timedelta(minutes=5)
    office.watch.step()
    assert office.cycle()["economy"] == "Rates rose."
    assert "macro" not in office.asked
    assert office.same("C-2026-0002") == []


def test_without_the_economy_the_desk_goes_on_and_says_so(office):
    office.now = datetime(2027, 2, 8, 8, 45, tzinfo=IST)  # the facts in the file have run out
    with db.connect() as connection, pytest.raises(DataProblem, match="a newer figure is due"):
        materials.macro(connection, office.market, office.now, office.config)
    office.watch.study()
    office.watch.step()
    report = office.cycle()
    assert "macro" not in office.asked and "missing" in report["economy"]
    assert "macro" in page_of(office, "research-head")["missing"]
    assert office.same("C-2027-0001") == []


def test_one_silent_source_does_not_stop_the_others(office):
    def get(url):
        if "ecb" in url:
            raise feed.FeedError("www.ecb.europa.eu did not answer")
        return "<html>Sorry</html>" if "treasury" in url else answers(url)

    economy = feed.Economy(get)
    problems = economy.refresh(office.now)
    assert len(problems) == 2 and "ecb" in problems[1]
    assert {r["series"] for r in office.rows("SELECT series FROM market.macro")} == {"us_policy_rate"}
    assert economy.refresh(office.now) == []  # not again at once
    economy.get = answers
    assert economy.refresh(office.now + timedelta(hours=1)) == []
    assert len({r["series"] for r in office.rows("SELECT series FROM market.macro")}) == 4


# --- the debate ---------------------------------------------------------------


def test_no_debate_when_no_analyst_sees_a_reason(office):
    office.answers = {
        "technicals": {"trend": "sideways"},
        "fundamentals": {"stance": "neutral"},
        "news": {"stance": "negative"},
    }
    report = office.cycle()
    assert end(report) == {UP: ("no trade", "analysts")}
    assert "bull" not in office.asked and "research-head" not in office.asked
    assert office.same() == []


def test_the_research_head_may_ask_for_one_more_round(office):
    def undecided(office):
        if page_of(office, "research-head")["one_more_round_allowed"]:
            return {"decision": "again", "question": "Is the order already in the price?"}
        return {}

    office.answers["research-head"] = undecided
    assert end(office.cycle()) == {UP: ("order queued", "place")}
    assert office.asked.count("bull") == office.asked.count("bear") == 2
    page = page_of(office, "bear")
    assert page["question_from_the_research_head"] == "Is the order already in the price?"
    assert page["other_side"]["case"]
    assert office.same() == []


def test_a_third_round_is_refused(office):
    office.answers["research-head"] = {"decision": "again", "question": "And now?"}
    step = office.conductor.start("plan")
    while step["agents"][0]["agent"] != "research-head" or office.asked.count("bull") < 2:
        for order in step["agents"]:
            office.do(order)
        step = office.conductor.next()
    assert "no further round" in office.do(step["agents"][0])


# --- the quant ------------------------------------------------------------------


def bars(closes):
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(len(closes))]
    before = [closes[0], *closes]
    return [
        Bar(d, datetime(d.year, d.month, d.day, tzinfo=IST), a, max(a, b) * 1.002, min(a, b) * 0.998, b, 1000)
        for d, a, b in zip(days, before, closes, strict=False)
    ]


def test_a_rule_buys_the_next_morning_and_pays_its_costs():
    history = bars([100.0] * 210 + [101.0, 102.0, 103.0, 104.0, 105.0, 106.0, 107.0, 108.0])
    ranges = [1.0] * len(history)
    trades = backtest._trades(history, lambda i: i == 210, 5, ranges, 0.3, 0.001)
    paid, sold = 101.0 * 1.001, 106.0 * 0.999  # bought at the open of day 211, sold at the close of day 215
    assert trades == [(210, pytest.approx((sold / paid - 1) * 100 - 0.3))]


def test_a_fall_through_the_stop_sells_at_the_lower_open():
    history = bars([100.0] * 212 + [90.0, 80.0, 80.0, 80.0, 80.0, 80.0, 80.0])
    trades = backtest._trades(history, lambda i: i == 209, 5, [2.0] * len(history), 0.0, 0.0)
    assert trades[0][1] == pytest.approx(
        -4.0
    )  # bought at 100, and the stop at 96 was touched on the way to 90


def test_a_test_never_sees_the_future():
    """Cutting off the end changes no trade that had finished before it."""
    closes = [100 + 8 * ((i * 37 % 23) / 23) + i * 0.05 for i in range(500)]
    whole, cut = bars(closes), bars(closes)[:400]
    for name, (_, buy) in backtest.signals(whole).items():
        short = backtest.signals(cut)[name][1]
        assert [buy(i) for i in range(200, 400)] == [short(i) for i in range(200, 400)]


def test_the_quant_cannot_like_a_stock_without_a_test_that_says_so(office):
    office.answers["quant"] = {"stance": "positive"}
    step = office.cycle(stop_before="quant")
    order = next(o for o in step["agents"] if o["agent"] == "quant")
    assert "cannot be positive" in office.do(order)
    page = page_of(office, "quant")
    assert page["tests_run"] == len(page["tests"]) == 9


# --- the books differ -------------------------------------------------------------


def test_a_mismatch_is_explained_before_anything_else_and_stays_halted(office):
    office.cycle()
    office.step(now=datetime(2026, 12, 28, 9, 15, 5, tzinfo=IST))
    office.step()
    with money() as connection:  # a fill at the broker that we never heard of
        connection.execute(
            "INSERT INTO paper.fills (order_id, quantity, price, charges, rate, at) "
            "SELECT id, 7, 700, 1, 1, %s FROM paper.orders LIMIT 1",
            (office.now,),
        )
    with money() as connection:  # our side has taken in the order already, so asking again changes nothing
        connection.execute("UPDATE trade.orders SET status = 'filled'")
    assert office.watch.sentinel.reconcile()
    office.asked.clear()
    report = office.cycle()
    assert office.asked == ["trade-ops"]
    assert "not found" in report["reason"] and report["outcomes"] == {}
    page = page_of(office, "trade-ops")
    assert page["differences"][0].startswith("DEMOUP: our books hold 600, the broker holds 607")
    assert [len(page["orders"][0][k]) for k in ("our_fills", "broker_fills")] == [1, 2]
    assert office.same("C-2026-0002") == []

    office.asked.clear()
    office.now += timedelta(minutes=1)
    office.watch.step()
    assert "halted until you resume" in office.cycle()["reason"]
    assert office.asked == []
    assert office.same("C-2026-0003") == []

    with db.connect() as connection:
        seen = person.halted_because(connection, office.root, office.now)
    person.resume(office.root, seen, office.now)
    office.asked.clear()
    office.cycle()
    assert office.asked[0] == "ceo"


def test_no_agent_program_can_open_or_close_an_incident(office):
    for order in (
        "INSERT INTO ops.incidents (halt_id, opened_at, facts) VALUES (1, now(), '{}')",
        "DELETE FROM ops.incidents",
        "UPDATE ops.incidents SET facts = '{}'",
        "UPDATE market.macro SET value = 1",
        "DELETE FROM memory.evidence",
        "UPDATE memory.lessons SET text = 'x'",
    ):
        with db.connect() as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(order)


# --- learning ------------------------------------------------------------------------


def test_code_decides_when_a_lesson_counts():
    then, day = datetime(2026, 12, 1, tzinfo=IST), timedelta(days=1)
    assert memory.standing(4, 0, then, then) == "being tested"
    assert memory.standing(5, 0, then, then) == memory.standing(6, 3, then, then + 90 * day) == "active"
    assert memory.standing(5, 3, then, then) == "being tested"
    assert memory.standing(1, 2, then, then) == "doubted"
    assert memory.standing(9, 0, then, then + 91 * day) == "expired"


def lessons(office):
    with db.connect() as connection:
        return memory.lessons(connection, office.now)


def test_two_weeks_of_cycles_keep_the_books_right_and_teach_the_desk(demo):
    """Ten trading days, two cycles a day, trades that win and lose, and no difference in the books."""
    office = Office(demo, now=datetime(2026, 12, 28, 8, 40, tzinfo=IST))
    office.answers["ceo"] = lambda o: {
        "picks": [
            {"symbol": c["symbol"], "why": "x"} for c in page_of(o, "ceo")["candidates"] if c["symbol"] == UP
        ]
    }
    market, cycles, days, shown = office.market, 0, 0, False
    while days < 10:
        day = office.now.astimezone(IST)
        if not market.is_trading_day(day.date()):
            office.now = day.replace(hour=8, minute=40) + timedelta(days=1)
            continue
        days += 1
        office.shift = 1
        office.watch.study()
        assert feed.Economy(lambda url, d=day: fresh(url, d)).refresh(office.now) == []
        office.watch.step()
        office.cycle()
        shown = shown or "lessons_from_closed_trades" in page_of(office, "ceo")
        for hour, minute in ((9, 16), (9, 20), (10, 0), (11, 0)):
            office.step(now=day.replace(hour=hour, minute=minute))
        office.shift = 0.92 if days % 3 == 0 else 1.095  # later that day it reaches the stop or the target
        for minute in (0, 1, 2, 3):
            office.step(now=day.replace(hour=13, minute=minute))
        office.shift = 1
        office.step(now=day.replace(hour=14, minute=45))
        office.cycle()
        cycles += 2
        office.step(now=day.replace(hour=15, minute=29))
        assert office.watch.sentinel.reconcile() == []
        office.now = day.replace(hour=8, minute=40) + timedelta(days=1)

    closed = office.rows("SELECT id FROM trade.tickets WHERE status = 'closed'")
    assert len(closed) >= 6
    assert office.rows("SELECT * FROM ops.incidents") == office.rows("SELECT * FROM risk.halts") == []
    done = office.rows("SELECT id, status FROM desk.cycles ORDER BY id")
    assert len(done) == cycles and {c["status"] for c in done} == {"done"}
    assert [office.same(c["id"]) for c in done] == [[]] * cycles
    learned = lessons(office)
    assert [x["status"] for x in learned] == ["active"] and learned[0]["supports"] >= 5
    assert shown, "an active lesson reaches the agents it is for"
    reviewed = [r["ticket_id"] for r in office.rows("SELECT ticket_id FROM memory.reviews")]
    assert len(reviewed) == len(set(reviewed)) >= len(closed) - 1


def fresh(url, day):
    """The sources as they would look on another day."""
    return answers(url).replace("2026-12-23", f"{day:%Y-%m-%d}").replace("12/23/2026", f"{day:%m/%d/%Y}")


def test_the_coach_is_asked_once_about_each_trade(office):
    office.cycle()
    office.step(now=datetime(2026, 12, 28, 9, 15, 5, tzinfo=IST))
    office.step()
    office.shift = 0.93
    for _ in range(3):
        office.step()
    office.answers["ceo"] = {"picks": []}
    office.asked.clear()
    assert office.cycle()["trades_reviewed"] == [1]
    assert office.asked == ["ceo", "performance-coach"]
    trade = page_of(office, "performance-coach")["trades"][0]
    assert trade["sold_because"] == "stop" and Decimal(trade["result_after_charges"]) < 0
    assert trade["said_before"]["research-head"]["thesis"] == "It keeps rising."
    assert office.same("C-2026-0002") == []
    office.asked.clear()
    office.now += timedelta(minutes=1)
    office.watch.step()
    office.cycle()
    assert office.asked == ["ceo"]


def test_trades_are_looked_back_on_even_when_nothing_can_be_studied(office):
    office.cycle()
    office.step(now=datetime(2026, 12, 28, 9, 15, 5, tzinfo=IST))
    office.step()
    office.shift = 0.93
    for _ in range(3):
        office.step()
    with money() as connection:
        connection.execute("UPDATE market.research SET fetched_at = fetched_at - interval '9 days'")
    office.asked.clear()
    report = office.cycle()
    assert office.asked == ["performance-coach"]
    assert "nothing to study" in report["reason"] and report["trades_reviewed"] == [1]
    assert office.same("C-2026-0002") == []


def test_what_the_coach_may_hand_in(office):
    office.cycle()
    office.step(now=datetime(2026, 12, 28, 9, 15, 5, tzinfo=IST))
    office.step()
    office.shift = 0.93
    for _ in range(3):
        office.step()
    office.answers["ceo"] = {"picks": []}
    order = office.cycle(stop_before="performance-coach")["agents"][0]
    wrong = {"text": "Always trust the news desk.", "roles": ["sentinel"], "tickets": [99]}
    reply = work(office.desk, order, new_lessons=[wrong], reviews=[], evidence=[])
    for part in ("review each of these tickets", "a lesson is for", "needs at least one trade"):
        assert part in reply


def test_market_rules_apply_to_the_tests():
    market = load_market("IN_NSE")
    history = bars([100 + (i % 9) for i in range(400)])
    dear = {t["test"]: t for t in backtest.run_tests(history, market, Decimal("1"))}
    cheap = {t["test"]: t for t in backtest.run_tests(history, market, Decimal("0"))}
    key = "buying_on_any_day_average_net_pct"
    assert dear["trend_5"][key] < cheap["trend_5"][key]
    assert BEFORE_OPEN.tzinfo
