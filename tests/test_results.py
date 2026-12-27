# ruff: noqa: F811
"""The daily collection of company results: what was known when, against a stand-in for the feed."""

import urllib.error
from datetime import date, timedelta
from decimal import Decimal

import psycopg
import pytest
from conftest import NOW
from floor import Floor
from test_feeds import exchange  # noqa: F401, the stand-in for the feed

from qtrader import db
from qtrader.feeds.upstox import FeedError
from qtrader.research import results
from qtrader.research.results import Collector, quarter_end
from qtrader.trading.orders import money

GOOD, BAD = "INE000A01011", "INE000A01029"


def income(**quarters):
    history = [{"period": p.replace("_", " "), "value": v} for p, v in quarters.items()]
    return lambda q: {"units_in": "crore", "income_statement": [{"category": "revenue", "history": history}]}


@pytest.fixture
def listed(url):
    with money() as c:
        for symbol, isin in (("EXAMPLE", GOOD), ("OTHER", BAD)):
            c.execute(
                "INSERT INTO research.stocks VALUES (%s, %s, 'Examples', %s, %s)",
                (symbol, symbol, f"NSE_EQ|{isin}", NOW),
            )


def rows(isin=GOOD):
    with money() as c:
        return c.execute("SELECT * FROM research.results WHERE isin = %s ORDER BY id", (isin,)).fetchall()


def day(n):
    return NOW + timedelta(days=n)


def test_a_result_is_dated_by_the_first_look_that_had_it(listed, exchange):
    collector = Collector(exchange, pause=0)
    exchange.answers["/income-statement"] = income(Sep_2026=412.5, Jun_2026=400)
    assert collector.step(NOW) == (False, [])
    first = rows()
    assert [(r["what"], r["not_seen_at"]) for r in first] == [("there", None)] * 2
    assert all(r["seen_at"] >= NOW for r in first)

    exchange.asked.clear()
    collector.step(NOW + timedelta(hours=3))
    assert exchange.asked == []  # once a day is enough
    collector.step(day(1))
    assert len(rows()) == 2  # nothing new, nothing added

    exchange.answers["/income-statement"] = income(Dec_2026=450, Sep_2026=410, Jun_2026=400, Mar_2026=390)
    collector.step(day(2))
    added = rows()[2:]
    assert [(r["period_end"], r["what"], r["crore"]) for r in added] == [
        (date(2026, 3, 31), "filled", 390),
        (date(2026, 9, 30), "corrected", 410),
        (date(2026, 12, 31), "new", 450),
    ]
    for r in added:
        assert day(1) <= r["not_seen_at"] < day(2) <= r["seen_at"]
    assert rows()[:2] == first  # what was known before stays as it was


def test_a_figure_that_goes_back_is_a_correction_again(listed, exchange):
    collector = Collector(exchange, pause=0)
    for n, value in enumerate((400, 410, 400)):
        exchange.answers["/income-statement"] = income(Sep_2026=value)
        collector.step(day(n))
    assert [r["crore"] for r in rows()] == [400, 410, 400]


def test_a_company_without_a_group_is_read_on_its_own(listed, exchange):
    alone = income(Sep_2026=5)
    exchange.answers["/income-statement"] = lambda q: alone(q) if q["type"] == "standalone" else 404
    Collector(exchange, pause=0).step(NOW)
    assert [r["basis"] for r in rows()] == ["standalone"]


def test_one_unknown_company_does_not_stop_the_others(listed, exchange, monkeypatch):
    real = exchange.quarters

    def quarters(isin, basis):
        if isin == GOOD:
            raise FeedError("no") from urllib.error.HTTPError("x", 404, "", {}, None)
        return real(isin, basis)

    monkeypatch.setattr(exchange, "quarters", quarters)
    assert Collector(exchange, pause=0).step(NOW) == (False, [])
    assert (rows(GOOD), len(rows(BAD))) == ([], 1)
    with db.connect() as c:
        found = results.progress(c)
    assert (found["listed"], found["answered"], found["refused"], found["companies"]) == (2, 1, 1, 1)


@pytest.mark.parametrize("answer", [401, 429, 500])
def test_trouble_at_the_feed_stops_the_round_and_records_nothing(listed, exchange, answer):
    collector = Collector(exchange, pause=0)
    good, exchange.answers["/income-statement"] = exchange.answers["/income-statement"], lambda q: answer
    busy, notes = collector.step(NOW)
    assert not busy and "company results could not be collected" in notes[0]
    assert len(exchange.asked) == 1  # it does not go on asking
    assert collector.step(NOW + timedelta(minutes=5)) == (False, notes)
    with db.connect() as c:
        assert results.progress(c)["answered"] == 0
    exchange.answers["/income-statement"] = good
    assert collector.step(NOW + timedelta(hours=1)) == (False, [])
    assert len(rows()) == 1


def one(unit="crore", **row):
    return {"units_in": unit, "income_statement": [{"category": "revenue", "history": [row]}]}


@pytest.mark.parametrize(
    "answer",
    [
        one("lakh", period="Sep 2026", value=1),
        one(period="Q2", value=1),
        one(value=1),
        one(period="Sep 2026", value="?"),
        one(period="Sep 2026", value=float("nan")),
        [],
    ],
)
def test_an_unknown_form_is_never_stored(listed, exchange, answer):
    exchange.answers["/income-statement"] = lambda q: answer
    _, notes = Collector(exchange, pause=0).step(NOW)
    assert "unknown form" in notes[0]
    assert rows() == []


def test_a_long_list_is_done_in_pieces(listed, exchange):
    collector = Collector(exchange, pause=0)
    assert collector.step(NOW, seconds=-1)[0]
    assert rows() == []
    assert not collector.step(NOW)[0]


def test_pages_and_agents_cannot_read_a_figure_and_nobody_can_change_one(listed, exchange):
    Collector(exchange, pause=0).step(NOW)
    with db.connect() as c:
        assert c.execute("SELECT count(*) AS n FROM research.results").fetchone()["n"] == 2
    for query in ("SELECT crore FROM research.results", "SELECT * FROM research.results"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.connect() as c:
            c.execute(query)
    for query in ("UPDATE research.results SET crore = 1", "DELETE FROM research.results"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), money() as c:
            c.execute(query)


def test_the_last_day_of_a_quarter():
    assert quarter_end("Feb 2028") == date(2028, 2, 29)
    assert quarter_end("Dec 2026") == date(2026, 12, 31)


def test_figures_keep_their_exact_value(listed, exchange):
    exchange.answers["/income-statement"] = income(Sep_2026=-1234.56)
    Collector(exchange, pause=0).step(NOW)
    assert rows()[0]["crore"] == Decimal("-1234.5600")


def test_the_watch_collects_after_the_scan(demo):
    class Fake:
        def __init__(self, busy):
            self.busy, self.asked = busy, 0

        def step(self, now):
            self.asked += 1
            return self.busy, []

    watch = Floor(demo).watch
    watch.scanner, watch.collector = Fake(True), Fake(False)
    assert watch.look_around()
    assert watch.collector.asked == 0
    watch.scanner.busy = False
    assert not watch.look_around()
    assert watch.collector.asked == 1
