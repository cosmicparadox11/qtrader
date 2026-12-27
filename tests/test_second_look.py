"""What code notices about a trade the desk holds, and the agent that says keep or sell. It never sells."""

from datetime import datetime, timedelta

import psycopg
import pytest
from fake_desk import work
from starlette.testclient import TestClient
from test_cycle import UP, Office
from test_indicators import INDIA

from qtrader import db
from qtrader.dashboard.server import build
from qtrader.harness.desk import Refused
from qtrader.office.reports import Facts
from qtrader.paths import ROOT
from qtrader.tools.bars import Bar
from qtrader.trading import held, person, second_look
from qtrader.trading.second_look import SecondLook


@pytest.fixture
def office(demo):
    """The desk has bought DEMOUP a minute after the market opened."""
    office = Office(demo)
    office.cycle()
    office.step(now=office.now.replace(hour=9, minute=15, second=5))
    office.step()
    assert office.held()
    return office


def looked(office):
    with db.connect() as connection:
        return held.look_over(connection, office.now, office.desk.settings)


def near_the_stop(office):
    """The live price goes most of the way from the price paid to the stop."""
    [trade] = looked(office)
    paid, stop = float(trade["paid"]), float(trade["stop"])
    office.shift = (paid - 0.7 * (paid - stop)) / float(trade["price"])
    office.step()
    assert office.held()  # the stop was not reached
    return trade


def run(office, **changes):
    look = SecondLook(office.desk)
    [order] = look.start("plan")["agents"]
    assert order["agent"] == "trade-reviewer"
    said = work(office.desk, order, **changes)
    assert "Accepted" in said, said
    return look.next()["report"]


def review(**changes):
    given = dict(symbol=UP, decision="sell", rests_on=["c1"], why="The reason for buying it is gone.",
                 wrong_if="It rises above the price paid.")  # fmt: skip
    return given | changes


# --- what code notices ------------------------------------------------------


def test_a_trade_on_which_nothing_changed_needs_no_agent(office):
    [trade] = looked(office)
    assert (trade["symbol"], trade["changed"], trade["problem"]) == (UP, [], None)
    assert trade["said_before"]["research-head"]["thesis"]
    with pytest.raises(Refused, match=f"nothing has changed on {UP}"):
        SecondLook(office.desk).start("plan")
    assert office.rows("SELECT 1 FROM desk.second_looks") == []


def test_without_a_trade_there_is_nothing_to_look_at(demo):
    office = Office(demo)
    with pytest.raises(Refused, match="holds no shares"):
        SecondLook(office.desk).start("plan")


def test_a_price_on_its_way_to_the_stop_is_noticed(office):
    near_the_stop(office)
    [trade] = looked(office)
    assert 60 < trade["way_to_the_stop_pct"] < 80 and trade["way_to_the_target_pct"] == 0
    assert "down to the stop" in trade["changed"][0]["what"]


def test_a_trade_that_is_being_sold_is_left_out(office):
    near_the_stop(office)
    assert person.close(UP)
    assert looked(office) == []


DAY = datetime(2026, 12, 1, 15, 30, tzinfo=INDIA.tz)


def bars(closes):
    days = [DAY - timedelta(days=len(closes) - 1 - i) for i in range(len(closes))]
    return [Bar(d.date(), d, c, c, c, c, 1000) for d, c in zip(days, closes, strict=True)]


def quiet(**changes):
    return dict(way_to_the_stop_pct=0, way_to_the_target_pct=60, sessions_held=2, most_sessions=10, news=[],
                changed=[]) | changes  # fmt: skip


def noticed(trade, closes, bought_days_ago=2, **now):
    given = {"close": closes[-1], "sma_50": 100.0, "change_1d_pct": 0.0, "atr_14_pct": 2.0} | now
    found = held._changes(trade, bars(closes), DAY - timedelta(days=bought_days_ago, hours=1), given)
    return [key for key, _, _ in found]


@pytest.mark.parametrize(
    ("changes", "closes", "now", "found"),
    [
        ({}, [100.0] * 59 + [101.0], {}, []),
        ({"way_to_the_stop_pct": 49.9}, [100.0] * 60, {}, []),
        ({"way_to_the_stop_pct": 50.0}, [100.0] * 60, {}, ["stop"]),
        ({}, [100.0] * 59 + [99.0], {}, ["average"]),
        ({}, [100.0] * 60, {"change_1d_pct": -2.99}, []),
        ({}, [100.0] * 60, {"change_1d_pct": -3.0}, ["fall"]),
        ({"sessions_held": 7, "way_to_the_target_pct": 49.0}, [100.0] * 60, {}, ["time"]),
        ({"sessions_held": 7, "way_to_the_target_pct": 50.0}, [100.0] * 60, {}, []),
        ({"news": [{"published_at": "2026-12-01"}]}, [100.0] * 60, {}, ["news"]),
    ],
)
def test_each_change_has_its_own_mark(changes, closes, now, found):
    assert noticed(quiet(**changes), closes, **now) == found


def test_what_was_so_before_the_purchase_is_no_change():
    assert noticed(quiet(), [100.0] * 59 + [99.0], bought_days_ago=-1, change_1d_pct=-9.0) == []
    below = [100.0] * 50 + [98.0] * 10
    assert noticed(quiet(), below) == []  # it was under its average when it was bought


def test_news_counts_only_if_it_came_after_the_purchase(office):
    assert looked(office)[0]["news"] == []
    with psycopg.connect(db.database_url()) as connection:  # one of the two headlines comes out now
        connection.execute(
            "UPDATE market.research SET content = "
            "jsonb_set(content, '{items,0,published_at}', to_jsonb(%s::text)) "
            "WHERE kind = 'news' AND content->'items' <> '[]'",
            (office.now.isoformat(),),
        )
    [trade] = looked(office)
    assert [n["id"] for n in trade["news"]] == ["n1"]
    assert "news item" in trade["changed"][-1]["what"]
    assert trade["news"][0]["title"] not in trade["changed"][-1]["what"]  # never a stranger's words


def test_news_that_cannot_be_read_is_said_to_be_missing(office):
    with psycopg.connect(db.database_url()) as connection:
        connection.execute("UPDATE market.research SET fetched_at = fetched_at - interval '9 days'")
    [trade] = looked(office)
    assert trade["news"] == [] and trade["news_missing"]


def test_a_price_that_comes_much_closer_to_the_stop_is_new_again():
    def at(percent):
        found = held._changes(quiet(way_to_the_stop_pct=percent), bars([100.0] * 60), DAY, {
            "close": 100.0, "sma_50": 100.0, "change_1d_pct": 0.0})  # fmt: skip
        return {"ticket": 1, "changed": [{"key": k, "mark": m, "what": w} for k, m, w in found]}

    def new(now, before):
        return bool(held.not_seen(at(now), held.seen_in({"trades": [at(before)]})))

    assert (new(60, 55), new(80, 55), new(80, 76), new(60, 80)) == (False, True, False, False)


# --- the second look --------------------------------------------------------


def test_it_advises_and_sells_nothing(office):
    near_the_stop(office)
    before = office.orders()
    report = run(office, reviews=[review()])
    [trade] = report["trades"]
    assert (trade["symbol"], trade["decision"]) == (UP, "sell")
    assert f"qtrader close {UP}" in report["next"] and "Nothing was sold" in report["next"]
    for _ in range(3):
        office.step()
    assert office.orders() == before and office.held()
    assert not office.rows("SELECT 1 FROM trade.tickets WHERE close_requested")


def test_keeping_asks_nothing_of_the_person(office):
    near_the_stop(office)
    report = run(office)
    assert report["trades"][0]["decision"] == "keep" and "Nothing to do" in report["next"]


def test_a_sale_that_rests_on_nothing_is_sent_back(office):
    near_the_stop(office)
    [order] = SecondLook(office.desk).start("plan")["agents"]
    said = work(office.desk, order, reviews=[review(rests_on=[])])
    assert said.startswith("Rejected") and "must rest on something that changed" in said


def test_a_look_that_was_cut_off_goes_on_the_same_day_and_not_later(office):
    near_the_stop(office)
    first = SecondLook(office.desk)
    [order] = first.start("plan")["agents"]
    first._let_go()  # the window was closed
    again = SecondLook(office.desk)
    assert again.start("plan")["agents"][0]["task_id"] == order["task_id"]
    again._let_go()
    office.now += timedelta(days=1)
    office.watch.study()
    office.step()
    near_the_stop(office)
    later = SecondLook(office.desk).start("plan")
    assert later["agents"][0]["task_id"] != order["task_id"]
    [old] = office.rows("SELECT problem FROM desk.second_looks WHERE status = 'stopped'")
    assert old["problem"] == "it was cut off"


# --- where the person sees it -----------------------------------------------


def standing(office):
    with db.connect() as connection:
        [found] = second_look.standing(connection, office.now, office.desk.settings).values()
    return found


def told(office):
    with db.connect() as connection:
        return Facts(connection, office.root, office.config, office.now).of("trade-reviewer")["concerns"]


def test_the_page_and_the_report_say_when_a_second_look_is_worth_it(office):
    assert told(office) == []
    near_the_stop(office)
    assert standing(office)["not_looked_at"] and standing(office)["advice"] is None
    [asks] = told(office)
    assert asks["level"] == "warning" and "/review" in asks["text"]

    run(office, reviews=[review()])
    now = standing(office)
    assert now["changed"] and not now["not_looked_at"] and now["advice"]["decision"] == "sell"
    [asks] = told(office)
    assert asks["level"] == "you" and "Only you" in asks["text"]

    site, _ = build(8700, office.root, office.config, ROOT, lambda: office.now)
    web = TestClient(site.app(), base_url="http://127.0.0.1:8700")
    web.get(f"/enter?key={site.door.key}")
    [shown] = web.get("/api/trades").json()["page"]["positions"]
    assert shown["second_look"]["advice"]["why"] == "The reason for buying it is gone."


def test_the_agent_cannot_reach_anything_that_sells():
    tools = (ROOT / "desk/.claude/agents/trade-reviewer.md").read_text("utf-8").split("tools: ")[1]
    assert tools.splitlines()[0] == "mcp__desk__get_open_trades, mcp__desk__submit_trade_reviewer"
    code = (ROOT / "qtrader/trading/second_look.py").read_text("utf-8")
    assert "qtrader_money" not in code and "person.close" not in code
